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
    yield {"url": f"http://127.0.0.1:{port}/mcp", "alice": alice, "bob": bob,
           "tokens": app.state.tokens}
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
    assert annotations["triplex_evidence"].readOnlyHint is True
    assert annotations["triplex_read_document"].readOnlyHint is True
    assert annotations["triplex_evidence"].openWorldHint is False
    assert annotations["triplex_read_document"].openWorldHint is False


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


def test_assert_source_checks_and_query_resolves_labels(server):
    text = "Мария Соколова тестирует сервис через FastAPI."
    doc = _call(server["url"], server["alice"], "triplex_ingest", {"text": text})
    doc_id = doc["doc_id"]

    bad_doc = _call(server["url"], server["alice"], "triplex_assert", {
        "s": "Мария Соколова", "r": "тестирует_через", "o": "FastAPI",
        "doc_id": "d:missing", "span": [0, 4]})
    assert bad_doc["status"] == "error"
    bad_span = _call(server["url"], server["alice"], "triplex_assert", {
        "s": "Мария Соколова", "r": "тестирует_через", "o": "FastAPI",
        "doc_id": doc_id, "span": [0, 9999]})
    assert bad_span["status"] == "error"

    ok = _call(server["url"], server["alice"], "triplex_assert", {
        "s": "Мария Соколова", "r": "тестирует_через", "o": "FastAPI",
        "doc_id": doc_id, "quote": text})
    assert ok["status"] == "ok"

    q = _call(server["url"], server["alice"], "triplex_query", {
        "s": "Мария Соколова", "o": "FastAPI"})
    assert q["count"] == 1 and q["returned"] == 1 and q["truncated"] is False
    f = q["facts"][0]
    assert f["s"] == "Мария Соколова" and f["o"] == "FastAPI"
    assert f["s_id"].startswith("e:") and f["o_id"].startswith("e:")
    assert "Мария Соколова" in f["text"] and "FastAPI" in f["text"]
    assert f["fact_id"] == ok["fact_id"]

    by_id = _call(server["url"], server["alice"], "triplex_query", {
        "s": f["s_id"], "r": "тестирует_через"})
    assert by_id["count"] == 1 and by_id["facts"][0]["fact_id"] == f["fact_id"]

    defined = _call(server["url"], server["alice"], "triplex_define_relation", {
        "canonical": "тестирует_через", "aliases": ["проверяет_через"]})
    assert defined.get("status", "ok") != "error"
    by_alias = _call(server["url"], server["alice"], "triplex_query", {
        "r": "проверяет_через", "o": "FastAPI"})
    assert by_alias["count"] == 1 and by_alias["facts"][0]["fact_id"] == f["fact_id"]

    d1 = _call(server["url"], server["alice"], "triplex_ingest",
               {"text": "Олег Смирнов работает в Северном офисе.",
                "recorded_at": "2026-01-01T00:00:00+00:00"})
    old = _call(server["url"], server["alice"], "triplex_assert", {
        "s": "Олег Смирнов", "r": "работает_в", "o": "Северный офис",
        "doc_id": d1["doc_id"], "quote": "Олег Смирнов работает в Северном офисе"})
    assert old["status"] == "ok"
    d2 = _call(server["url"], server["alice"], "triplex_ingest",
               {"text": "Олег Смирнов перешёл в Южный офис.",
                "recorded_at": "2026-01-02T00:00:00+00:00"})
    sup = _call(server["url"], server["alice"], "triplex_supersede", {
        "old_fact_id": old["fact_id"], "s": "Олег Смирнов", "r": "работает_в",
        "o": "Южный офис", "valid_from": "2026-01-03T00:00:00+00:00",
        "doc_id": d2["doc_id"], "quote": "Олег Смирнов перешёл в Южный офис"})
    assert sup["status"] == "ok" and sup["supersedes"] == old["fact_id"]
    current = _call(server["url"], server["alice"], "triplex_query", {
        "s": "Олег Смирнов", "r": "работает_в"})
    assert current["count"] == 1 and current["facts"][0]["o"] == "Южный офис"
    gone = _call(server["url"], server["alice"], "triplex_query", {
        "s": "Олег Смирнов", "o": "Северный офис"})
    assert gone["count"] == 0


def test_instructions_resources_and_prompts(server):
    """Клиент получает контракт в initialize, состояние — через resources, шаблоны — через prompts."""
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    token = server["tokens"].issue("erin")

    async def collect():
        async with streamablehttp_client(server["url"],
                                         headers={"Authorization": f"Bearer {token}"}) as (r, w, _):
            async with ClientSession(r, w) as sess:
                init = await sess.initialize()
                resources = await sess.list_resources()
                prompts = await sess.list_prompts()
                profile = await sess.read_resource("pulsenet://profile")
                identity = await sess.read_resource("pulsenet://identity")
                skills = await sess.read_resource("pulsenet://skills")
                state = await sess.read_resource("pulsenet://state")
                prompt = await sess.get_prompt("pulsenet_start_task",
                                               {"task": "Проверить X", "goal": "Критерий Y"})
                return init, resources, prompts, profile, identity, skills, state, prompt

    init, resources, prompts, profile, identity, skills, state, prompt = asyncio.run(collect())
    assert init.instructions and "triplex_brief" in init.instructions
    assert "triplex_evidence" in init.instructions and "triplex_read_document" in init.instructions

    uris = {str(r.uri) for r in resources.resources}
    assert {"pulsenet://profile", "pulsenet://identity",
            "pulsenet://skills", "pulsenet://state"} <= uris
    names = {p.name for p in prompts.prompts}
    assert {"pulsenet_start_task", "pulsenet_verify_claim",
            "pulsenet_save_decision"} <= names

    prof = json.loads(profile.contents[0].text)
    assert prof["status"] == "ok" and prof["user"] == "erin"
    assert prof["tools_count"] == 59 and "agent" in prof["profiles"]
    ident = json.loads(identity.contents[0].text)
    assert ident["status"] == "ok" and ident["user"] == "erin"
    sk = json.loads(skills.contents[0].text)
    assert sk["status"] == "ok" and isinstance(sk["skills"], list)
    st = json.loads(state.contents[0].text)
    assert st["status"] == "ok" and st["user"] == "erin" and "state" in st

    assert prompt.messages
    text = prompt.messages[0].content.text
    assert "Проверить X" in text and "Критерий Y" in text and "triplex_task_end" in text


def test_evidence_and_document_reading(server):
    """triplex_evidence показывает цитату, span и trust; read_document читает первоисточник по частям."""
    token = server["tokens"].issue("frank")
    unit = "Проект использует Python 3.12 для сервисов. "
    text = unit * 4
    doc = _call(server["url"], token, "triplex_ingest", {"text": text})
    ok = _call(server["url"], token, "triplex_assert", {
        "s": "Проект", "r": "использует", "o": "Python 3.12",
        "doc_id": doc["doc_id"], "quote": "Python 3.12"})
    assert ok["status"] == "ok"
    fid = ok["fact_id"]

    ev = _call(server["url"], token, "triplex_evidence",
               {"fact_id": fid, "context_chars": 20})
    assert ev["status"] == "ok" and ev["fact_id"] == fid
    assert ev["fact"]["active"] is True and ev["fact"]["text"].startswith("Проект")
    assert ev["evidence"]["verified"] is True and ev["evidence"]["span_valid"] is True
    assert ev["evidence"]["quote"] == "Python 3.12"
    assert ev["document"]["doc_id"] == doc["doc_id"]
    assert ev["trust"]["tier"] == "user_reported"
    assert ev["trust"]["role"] == "user" and ev["trust"]["note"]

    first = _call(server["url"], token, "triplex_read_document",
                  {"doc_id": doc["doc_id"], "start": 0, "max_chars": 100})
    assert first["status"] == "ok" and first["chars_total"] == len(text)
    assert first["truncated"] is True and first["next_offset"] == 100
    assert first["text"] == text[:100] and first["trust"]["tier"] == "user_reported"
    rest = _call(server["url"], token, "triplex_read_document",
                 {"doc_id": doc["doc_id"], "start": first["next_offset"], "max_chars": 4000})
    assert rest["truncated"] is False and rest["next_offset"] is None
    assert first["text"] + rest["text"] == text

    missing = _call(server["url"], token, "triplex_evidence", {"fact_id": "f:missing"})
    assert missing["status"] == "error" and missing["code"] == "fact_not_found"
    # чужая память не видна
    other_token = server["tokens"].issue("gina")
    other = _call(server["url"], other_token, "triplex_evidence", {"fact_id": fid})
    assert other["status"] == "error"
    no_doc = _call(server["url"], token, "triplex_read_document", {"doc_id": "d:missing"})
    assert no_doc["status"] == "error" and no_doc["code"] == "doc_not_found"


def test_brief_budget_and_compact_task_begin(server):
    """brief упаковывает секции целыми строками; task_begin по умолчанию не дублирует recall."""
    token = server["tokens"].issue("dana")
    sentences = [f"Компонент C{i} использует модуль M{i}." for i in range(12)]
    text = " ".join(sentences)
    facts = [{"s": f"Компонент C{i}", "r": "использует", "o": f"модуль M{i}",
              "quote": f"Компонент C{i} использует модуль M{i}"} for i in range(12)]
    rem = _call(server["url"], token, "triplex_remember",
                {"text": text, "facts": facts, "role": "user"})
    assert rem["status"] == "ok" and rem["asserted_ok"] == 12

    brief = _call(server["url"], token, "triplex_brief",
                  {"task": "какие компоненты используют модули", "goal": "собрать карту",
                   "budget_chars": 800})
    assert brief["status"] == "ok" and brief["fact_ids"]
    assert len(brief["brief"]) <= 800
    assert brief["budget"]["used"] <= 800 and brief["budget"]["truncated"] is True
    assert brief["budget"]["omitted"] and brief["budget"]["sections"]
    # строки фактов в brief не обрезаны посередине: каждая начинается с факта и закрыта целиком
    fact_lines = [ln for ln in brief["brief"].splitlines() if ln.startswith("- [")]
    assert fact_lines and all(ln.endswith((")", "»")) for ln in fact_lines)
    assert "triplex_evidence" in " ".join(brief["next_steps"])

    begun = _call(server["url"], token, "triplex_task_begin",
                  {"query": "какие компоненты используют модули", "goal": "карта"})
    assert begun["status"] == "ok" and begun["recall_summary"]["compact"] is True
    assert "recall" not in begun and "context" in begun
    assert "context_sections" not in begun
    full = _call(server["url"], token, "triplex_task_begin",
                 {"query": "какие компоненты используют модули", "compact": False})
    assert "recall" in full and "context_sections" in full["recall"]
    assert set(full["recall"]["context_sections"]) == {"facts", "chunks"}
    search = _call(server["url"], token, "triplex_search",
                   {"query": "какие компоненты используют модули"})
    assert "context" in search and "context_sections" not in search

    guide = _call(server["url"], token, "pulsenet_guide", {"topic": "context"})
    assert guide["resources"] and guide["prompts"]
    assert "triplex_brief" in guide["instructions"]
