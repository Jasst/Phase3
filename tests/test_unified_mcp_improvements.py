# -*- coding: utf-8 -*-
"""Новые возможности unified MCP: web-извлечение, профили, code_tree/references, batch-факты."""
import asyncio
import json
import os
import socket
import tempfile
import threading
import time

import pytest

pytest.importorskip("mcp.server.fastmcp")

from pulsenet.unified_mcp import web  # noqa: E402
from pulsenet.unified_mcp.code import CodeAccess, parse_roots  # noqa: E402
from pulsenet.unified_mcp.server import Settings, create_app  # noqa: E402


def test_web_extract_main_markdown_and_charset():
    page = ("<html><head><title>Заголовок</title></head><body>"
            "<nav>menu</nav><main><h1>Тема</h1><p>Основной текст</p>"
            "<a href='/a'>ссылка</a></main><footer>подвал</footer></body></html>")
    ex = web.extract_html(page, "https://example.org/dir/")
    assert ex["title"] == "Заголовок"
    assert "Основной текст" in ex["text"] and "menu" not in ex["text"] and "подвал" not in ex["text"]
    assert ex["links"] == [{"url": "https://example.org/a", "text": "ссылка"}]
    md = web.html_to_markdown(page, "https://example.org/dir/")
    assert "# Тема" in md and "](https://example.org/a)" in md and "Заголовок" not in md
    body = "<meta charset='windows-1251'><p>Привет</p>".encode("cp1251")
    assert "Привет" in web._decode_body(body, "text/html")


def test_web_search_passes_options_and_groups(monkeypatch):
    calls = []

    async def backend(q, n, options=None):
        calls.append((q, n, options))
        return [{"title": "t", "url": f"https://example.org/{q}", "snippet": "s"}]

    monkeypatch.setenv("SEARCH_BACKENDS_ORDER", "ddg")
    monkeypatch.setitem(web._ONE, "ddg", backend)
    web.clear_cache()
    out = asyncio.run(web.search(["a", "b"], max_results=2, options={
        "freshness": "week", "language": "en", "site": ["example.org"], "safesearch": False,
    }))
    assert out["status"] == "ok" and len(out["sources"]) == 2 and len(out["results"]) == 2
    assert calls and calls[0][2]["freshness"] == "week" and calls[0][2]["language"] == "en"
    assert calls[0][2]["site"] == ["example.org"] and calls[0][2]["safesearch"] is False


def test_web_read_combines_search_and_fetch(monkeypatch):
    async def fake_search(queries, max_results=5, options=None):
        return {"status": "ok", "sources": [
            {"title": "A", "url": "https://example.org/a", "snippet": "a"},
            {"title": "B", "url": "https://example.org/b", "snippet": "b"},
        ], "errors": []}

    async def fake_fetch(url, max_chars=8000, start=0, fmt="text", include_links=False):
        return {"status": "ok" if url.endswith("a") else "error",
                "text": "hello" if url.endswith("a") else "", "truncated": False,
                "message": "fail"}

    monkeypatch.setattr(web, "search", fake_search)
    monkeypatch.setattr(web, "fetch", fake_fetch)
    out = asyncio.run(web.read_pages("q", max_sources=2, max_chars=1000))
    assert out["status"] == "ok" and len(out["pages"]) == 2
    assert out["pages"][0]["text"] == "hello" and out["pages"][1]["error"] == "fail"


def test_code_tree_references_and_new_audit_options():
    d = tempfile.mkdtemp()
    root = os.path.join(d, "proj")
    os.makedirs(os.path.join(root, "src"))
    with open(os.path.join(root, "src", "a.py"), "w", encoding="utf-8") as fh:
        fh.write("def foo():\n    return 1\nprint(foo())\nfoobar = 2\n")
    with open(os.path.join(root, "src", "b.py"), "w", encoding="utf-8") as fh:
        fh.write("FOO = 3\n")
    with open(os.path.join(root, ".env"), "w", encoding="utf-8") as fh:
        fh.write("SECRET=1")
    ca = CodeAccess(parse_roots(f"proj={root}"), {"owner"})
    tree = ca.tree("owner", path="proj", depth=1, limit=20)
    assert tree["status"] == "ok"
    paths = {e["path"] for e in tree["entries"]}
    assert "src" in paths and not any(p == ".env" or p.endswith("/.env") for p in paths)
    refs = ca.references("owner", "foo", glob="proj/**/*.py")
    hits = refs["hits"]
    assert refs["status"] == "ok" and len(hits) == 2  # def foo и вызов foo(), но не foobar
    assert all("foobar" not in h["match"] for h in hits if h["line"] == 3)
    count = ca.audit("owner", "foo", glob="proj/**/*.py", case_sensitive=True, count_only=True)
    assert count["status"] == "ok" and count["audit"]["hits"] == 3
    assert count["counts"][0]["path"] == "src/a.py"
    ww = ca.audit("owner", "foo", glob="proj/**/*.py", case_sensitive=True,
                  whole_word=True, count_only=True)
    assert ww["audit"]["hits"] == 2
    gl = ca.glob_read("owner", "proj/src/*.py", exclude=["**/b.py"], sort="path")
    assert [f["path"] for f in gl["files"]] == ["src/a.py"]


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_pack_brief_sections_keeps_lines_whole_and_respects_budget():
    from pulsenet.unified_mcp.server import _pack_brief_sections

    long_line = "- факт " + ("я" * 40)
    second = "- ещё " + ("x" * 40)
    sections = [
        {"title": "ФАКТЫ", "lines": [long_line, second], "priority": 1},
        {"title": "НАВЫКИ", "lines": ["- навык"], "priority": 5},
    ]
    packed = _pack_brief_sections(sections, budget_chars=800)
    assert packed["truncated"] is False
    assert long_line in packed["text"] and second in packed["text"]
    assert packed["included"] == ["ФАКТЫ", "НАВЫКИ"]

    # бюджет 55: первая строка влезает целиком, вторая и навык — нет; строки не режутся
    tight = _pack_brief_sections(sections, budget_chars=55)
    assert tight["used"] <= 55 and tight["truncated"] is True
    assert tight["text"].startswith("ФАКТЫ\n")
    assert long_line in tight["text"] and second not in tight["text"]
    assert "НАВЫКИ" not in tight["text"]
    assert tight["included"] == ["ФАКТЫ"]
    assert tight["omitted"] == [{"section": "ФАКТЫ", "dropped": 1},
                                {"section": "НАВЫКИ", "dropped": 1}]

    empty = _pack_brief_sections([], budget_chars=800)
    assert empty["text"] == "" and empty["truncated"] is False


def test_profiles_new_tools_and_guide_topics_over_http():
    uvicorn = pytest.importorskip("uvicorn")
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    cfg = Settings(data_dir=tempfile.mkdtemp(), owner_token="OWNERTOKEN", owner_id="owner",
                   tool_profile="core", user_tool_profiles={"owner": "all"},
                   env={"TRIPLEX_EXTRACT": "0"})
    app = create_app(cfg)
    alice = app.state.tokens.issue("alice")
    port = _free_port()
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    threading.Thread(target=srv.run, daemon=True).start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)
    url = f"http://127.0.0.1:{port}/mcp"

    async def one(token, name, args=None):
        async with streamablehttp_client(url, headers={"Authorization": f"Bearer {token}"}) as (r, w, _):
            async with ClientSession(r, w) as sess:
                await sess.initialize()
                if name == "__list__":
                    return {t.name for t in (await sess.list_tools()).tools}
                res = await sess.call_tool(name, args or {})
                return res.isError, res.content[0].text

    async def main():
        an = await one(alice, "__list__")
        on = await one("OWNERTOKEN", "__list__")
        assert "web_read" in an and "triplex_ingest" not in an
        assert len(an) < len(on) and {"triplex_remember", "code_git", "code_tree"} <= on
        err, text = await one(alice, "triplex_ingest", {"text": "x"})
        assert err and "профиле" in text
        rem = await one("OWNERTOKEN", "triplex_remember", {
            "text": "Проект использует Python 3.12.",
            "facts": [{"s": "Проект", "r": "использует", "o": "Python 3.12", "quote": "Python 3.12"}],
        })
        assert not rem[0] and json.loads(rem[1])["asserted_ok"] == 1
        g = await one("OWNERTOKEN", "pulsenet_guide", {"topic": "web"})
        assert set(json.loads(g[1])["tools"]) == {"web_search", "web_read", "web_fetch"}
        wh = await one("OWNERTOKEN", "whoami")
        assert json.loads(wh[1])["tool_profile"] == "all"

    try:
        asyncio.run(main())
    finally:
        srv.should_exit = True
