# -*- coding: utf-8 -*-
"""Для других агентов: карта нейронов, журнал действий и описание сервера — по настоящему
MCP-клиенту по HTTP, с проверкой изоляции между пользователями."""
import asyncio
import json
import socket
import tempfile
import threading
import time

import pytest

pytest.importorskip("mcp.server.fastmcp")

from pulsenet.unified_mcp.server import Settings, create_app  # noqa: E402


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def server():
    uvicorn = pytest.importorskip("uvicorn")
    cfg = Settings(data_dir=tempfile.mkdtemp(), owner_token="OWNERTOKEN", owner_id="owner")
    app = create_app(cfg)
    alice = app.state.tokens.issue("alice")
    bob = app.state.tokens.issue("bob")
    port = _free_port()
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    threading.Thread(target=srv.run, daemon=True).start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)
    yield {"url": f"http://127.0.0.1:{port}/mcp", "alice": alice, "bob": bob}
    srv.should_exit = True


def _call(url, token, name, args=None):
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    async def run():
        async with streamablehttp_client(url, headers={"Authorization": f"Bearer {token}"}) as (r, w, _):
            async with ClientSession(r, w) as sess:
                await sess.initialize()
                res = await sess.call_tool(name, args or {})
                return json.loads(res.content[0].text)

    return asyncio.run(run())


def test_new_tools_are_registered(server):
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    async def names():
        async with streamablehttp_client(server["url"], headers={"Authorization": f"Bearer {server['alice']}"}) as (r, w, _):
            async with ClientSession(r, w) as sess:
                await sess.initialize()
                return {t.name for t in (await sess.list_tools()).tools}

    got = asyncio.run(names())
    assert {"triplex_graph", "activity_recent", "pulsenet_guide", "web_search", "web_fetch",
            "triplex_thoughts", "triplex_reflect"} <= got


def test_tools_have_safety_annotations(server):
    """Клиенты (opencode/Claude) видят, что читает, что пишет и что выходит во внешний мир."""
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    async def ann():
        async with streamablehttp_client(server["url"], headers={"Authorization": f"Bearer {server['alice']}"}) as (r, w, _):
            async with ClientSession(r, w) as sess:
                await sess.initialize()
                return {t.name: t.annotations for t in (await sess.list_tools()).tools}

    annotations = asyncio.run(ann())
    assert all(v is not None for v in annotations.values())
    assert annotations["triplex_search"].readOnlyHint is True
    assert annotations["triplex_assert"].readOnlyHint is False
    assert annotations["triplex_assert"].destructiveHint is False
    assert annotations["triplex_retract"].destructiveHint is True
    assert annotations["triplex_supersede"].destructiveHint is True
    assert annotations["web_search"].openWorldHint is True
    assert annotations["web_fetch"].openWorldHint is True
    assert annotations["image_generate"].openWorldHint is True
    assert annotations["image_generate"].readOnlyHint is False


def test_guide_describes_server_and_state(server):
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    g = _call(server["url"], server["alice"], "pulsenet_guide")
    assert g["user"] == "alice"
    assert "triplex_search" in g["tools"] and "web_search" in g["tools"]
    assert "state" in g and g["state"]["docs"] == 0

    async def registered():
        async with streamablehttp_client(server["url"],
                                         headers={"Authorization": f"Bearer {server['alice']}"}) as (r, w, _):
            async with ClientSession(r, w) as sess:
                await sess.initialize()
                return {t.name for t in (await sess.list_tools()).tools}

    names = asyncio.run(registered())
    described = json.dumps(g["tools"], ensure_ascii=False)
    for name in sorted(names):
        assert name in described, f"pulsenet_guide не описывает инструмент {name}"
    assert g["tools_count"] == len(names)
    assert len(names) >= 48
    assert "triplex_associations" in names
    assert {"skill_list", "skill_read", "skill_write", "skill_signal", "selfdev_episodes", "selfdev_cycle"} <= names

    workflow = "\n".join(g["workflow"])
    assert "triplex_feedback(fact_ids" in workflow
    assert "triplex_feedback(path" not in workflow
    assert "thought_id" in workflow


def test_thoughts_and_reflect_tools(server):
    """Phase4+: мысль переживает вызов и видна в истории/разборе, verdict'ы принимаются."""
    doc = _call(server["url"], server["alice"], "triplex_ingest",
                {"text": "Алиса работает в Lab. Алиса любит кота."})
    src = {"doc_id": doc["doc_id"], "span": [0, 10]}
    for s, r, o in [("Алиса", "работает в", "Lab"), ("Алиса", "любит", "кот")]:
        _call(server["url"], server["alice"], "triplex_assert", {**src, "s": s, "r": r, "o": o})

    th = _call(server["url"], server["alice"], "triplex_think",
               {"query": "Алиса", "goal": "где работает Алиса", "steps": 2})
    assert th["status"] == "ok" and th["thought_id"]
    assert th["paths"] and [p["fact_id"] for p in th["path"]] == th["paths"][0]["ids"]
    tid = th["thought_id"]

    # Карта нейронов видит ту же мысль со всеми путями Phase4+.
    gt = _call(server["url"], server["alice"], "triplex_graph", {"max_edges": 50})["thought"]
    assert gt and gt["thought_id"] == tid
    assert gt["paths"] and gt["paths"][0]["ids"] == gt["path"]
    assert isinstance(gt["open_fact_ids"], list) and isinstance(gt["conflicts"], list)

    history = _call(server["url"], server["alice"], "triplex_thoughts", {"limit": 5})
    assert any(t["thought_id"] == tid for t in history["thoughts"])
    assert _call(server["url"], server["bob"], "triplex_thoughts", {"limit": 5})["count"] == 0

    reflected = _call(server["url"], server["alice"], "triplex_reflect", {"thought_id": tid})
    assert reflected["thought_id"] == tid
    assert _call(server["url"], server["bob"], "triplex_reflect", {"thought_id": tid})["status"] == "error"

    fid = th["path"][-1]["fact_id"]
    fb = _call(server["url"], server["alice"], "triplex_feedback", {
        "thought_id": tid, "verdicts": [{"fact_id": fid, "valence": 1, "reason": "good"}],
        "outcome": "accepted"})
    assert fb["status"] == "ok" and fb["outcome"] == "accepted"
    assert _call(server["url"], server["alice"], "triplex_reflect",
                 {"thought_id": tid})["outcome"]["status"] == "accepted"


def test_activity_records_operations_per_user(server):
    _call(server["url"], server["bob"], "triplex_ingest", {"text": "Боб любит чай"})
    _call(server["url"], server["bob"], "triplex_search", {"query": "чай"})
    log = _call(server["url"], server["bob"], "activity_recent", {"limit": 10})
    tools = [i["tool"] for i in log["items"]]
    assert "triplex_ingest" in tools and "triplex_search" in tools
    assert all(i["ok"] in (True, False) for i in log["items"])
    # журнал Алисы не содержит действий Боба
    alice_log = _call(server["url"], server["alice"], "activity_recent", {"limit": 10})
    assert all("чай" not in i["summary"] for i in alice_log["items"])


def test_graph_is_private_and_global_distillation_is_explicit(server):
    """Личная память изолирована; в общую попадает только явная дистилляция."""
    doc = _call(server["url"], server["alice"], "triplex_ingest",
                {"text": "Алиса работает в Lab. Lab находится в Москве."})
    assert doc.get("doc_id")
    _call(server["url"], server["alice"], "triplex_assert",
          {"s": "Алиса", "r": "работает в", "o": "Lab", "doc_id": doc["doc_id"], "span": [0, 20]})
    def has_alice(graph):
        return any(n.get("id") == "Алиса" or n.get("label") == "Алиса" for n in graph["nodes"])

    g = _call(server["url"], server["alice"], "triplex_graph", {"max_edges": 50})
    assert has_alice(g)
    assert g["edges"] and g["growth"]
    other = _call(server["url"], server["bob"], "triplex_graph", {"max_edges": 50})
    assert not has_alice(other)
    assert _call(server["url"], server["bob"], "triplex_facts", {"limit": 50})["facts"] == []

    mine = _call(server["url"], server["alice"], "triplex_facts", {"limit": 50})["facts"]
    fact_id = next(f["fact_id"] for f in mine if f["text"].startswith("Алиса"))
    preview = _call(server["url"], server["alice"], "triplex_distill", {"fact_ids": [fact_id]})
    assert preview["dry_run"] and preview["count"] == 1
    assert _call(server["url"], server["bob"], "triplex_facts",
                 {"memory": "global", "limit": 50})["facts"] == []
    published = _call(server["url"], server["alice"], "triplex_distill",
                      {"fact_ids": [fact_id], "dry_run": False, "reason": "общий факт"})
    assert published["status"] == "ok"
    global_facts = _call(server["url"], server["bob"], "triplex_facts",
                         {"memory": "global", "limit": 50})["facts"]
    shared = next(f for f in global_facts if f["text"].startswith("Алиса"))
    assert shared["agent"] == "alice"
    assert shared["source"]["original_fact_id"] == fact_id


def test_link_and_facts_tools(server):
    _call(server["url"], server["alice"], "triplex_ingest", {"text": "Lab is a lab. Nel likes tea."})
    res = _call(server["url"], server["alice"], "triplex_link",
                {"entity_id": "несуществующая", "alias": "X"})
    assert res["status"] == "error"
