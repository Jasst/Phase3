# -*- coding: utf-8 -*-
"""Ворота вызова инструмента: проверка аргументов, подсказка по имени,
защита от выдуманных действий и голосовой набор инструментов."""
from __future__ import annotations

from pulsenet.app import App
from pulsenet.toolguard import (find_unbacked_action_claims, looks_like_action_request,
                                resolve_tool_name, tool_risk, validate_call)
from pulsenet.tools import SPECS, ChatTools, voice_tool_allowlist
from pulsenet.workspace import Workspace


def _tools(tmp_path):
    ws = Workspace(str(tmp_path / "ws"))
    return ChatTools(recall=lambda q, k: {"facts": [], "documents": [], "thought": None},
                     remember=lambda text: {"status": "ok"}, workspace=ws), ws


# ---------- проверка аргументов ----------

def test_validate_call_coerces_string_to_list_and_drops_unknown():
    args, errors, warnings = validate_call("web_search", {"queries": "python", "k": 3},
                                           SPECS["web_search"])
    assert errors == []
    assert args == {"queries": ["python"]}
    assert any("k" in w for w in warnings)


def test_validate_call_reports_missing_required():
    _, errors, _ = validate_call("skill_write", {"name": "x"}, SPECS["skill_write"])
    assert any("description" in e for e in errors)
    assert any("body" in e for e in errors)


def test_validate_call_checks_enum_and_bounds():
    _, errors, _ = validate_call("note_write",
                                 {"title": "t", "body": "b", "kind": "selfie"},
                                 SPECS["note_write"])
    assert any("kind" in e for e in errors)
    _, errors, _ = validate_call("memory_search", {"query": "q", "k": 99},
                                 SPECS["memory_search"])
    assert any("максимум" in e for e in errors)


def test_validate_call_reports_unavailable_tool_with_hint():
    _, errors, _ = validate_call("web_sarch", {"queries": ["x"]}, SPECS["web_search"],
                                 known={"web_search"})
    assert errors and "web_search" in errors[0]


def test_resolve_tool_name_handles_aliases_and_typos():
    known = {"web_search", "memory_search", "note_write"}
    assert resolve_tool_name("web_sarch", known) == "web_search"
    assert resolve_tool_name("memory_recall", known) == "memory_search"
    assert resolve_tool_name("совершенно_другое", known) == ""


def test_tool_risk_classifies_actions():
    assert tool_risk("web_search") == "external"
    assert tool_risk("note_write") == "write"
    assert tool_risk("memory_search") == "read"
    assert tool_risk("subagent") == "control"


# ---------- ChatTools.run: вызов доходит до исполнения только после проверки ----------

def test_run_rejects_typo_without_executing_anything(tmp_path):
    tools, ws = _tools(tmp_path)
    out = tools.run("web_sarch", {"queries": ["x"]})
    assert not out.ok
    assert "web_search" in out.text
    assert out.label == "Нет инструмента"


def test_run_blocks_write_with_missing_body(tmp_path):
    tools, ws = _tools(tmp_path)
    out = tools.run("note_write", {"title": "план"})
    assert not out.ok
    assert out.label == "Проверка аргументов"
    assert ws.note_list() == []


def test_run_executes_valid_write(tmp_path):
    tools, ws = _tools(tmp_path)
    out = tools.run("note_write", {"title": "план", "body": "текст"})
    assert out.ok
    assert [n["title"] for n in ws.note_list()] == ["план"]


# ---------- защита от выдуманных действий ----------

def test_claims_require_matching_successful_tool():
    assert find_unbacked_action_claims("Сохранил заметку.", set())
    assert find_unbacked_action_claims("Сохранил заметку.", {"note_write"}) == []
    assert find_unbacked_action_claims("Записал в память.", {"note_write"}) == []
    assert find_unbacked_action_claims("Записал в память.", {"memory_remember"}) == []


def test_generic_claims_are_backed_by_any_successful_call():
    text = "Выполнил поиск и нашёл ответ."
    assert find_unbacked_action_claims(text, set())
    assert find_unbacked_action_claims(text, {"web_search"}) == []


def test_claims_ignore_questions_and_past_references():
    assert find_unbacked_action_claims("Как ты сохранил файл?", set()) == []
    assert find_unbacked_action_claims("Ранее сохранил файл.", set()) == []


def test_image_claims_need_image_generate():
    assert find_unbacked_action_claims("Сгенерировал картинку кота.", set())
    assert find_unbacked_action_claims("Сгенерировал картинку кота.", {"image_generate"}) == []
    assert find_unbacked_action_claims("Создал картинку кота.", {"image_generate"}) == []


def test_looks_like_action_request_is_narrow():
    assert looks_like_action_request("сохрани это в память")
    assert looks_like_action_request("нарисуй кота")
    assert not looks_like_action_request("что такое git stash?")


# ---------- голосовой набор ----------

def test_voice_allowlist_defaults_and_override():
    default = voice_tool_allowlist({})
    assert "web_search" in default and "memory_search" in default
    assert "file_write" not in default and "skill_write" not in default
    assert voice_tool_allowlist({"VOICE_TOOL_ALLOW": "all"}) is None
    assert voice_tool_allowlist({"VOICE_TOOL_ALLOW": "web_search, memory_search"}) == {
        "web_search", "memory_search"}


# ---------- чат: корректирующий раунд вместо «тихой» галлюцинации ----------

class ScriptedBackend:
    name = "lmstudio"
    loaded = "fake"

    def __init__(self, scripts):
        self.scripts = list(scripts)
        self.base_url = "http://fake/v1"
        self.seen = []

    def ensure(self, model, params=None):
        return model or "fake"

    def stream(self, model, messages, on_delta, cancelled):
        self.seen.append([dict(m) for m in messages])
        for piece in self.scripts.pop(0):
            on_delta("token", piece)


def _app(tmp_path, scripts, env=None):
    base = {"LLM_BACKEND": "lmstudio", "TRIPLEX_EXTRACT": "0", "TRIPLEX_MEMORY": "1",
            "AGENT_WORKSPACE_DIR": str(tmp_path / "ws")}
    base.update(env or {})
    app = App(base, data_dir=str(tmp_path))
    app.backend = ScriptedBackend(scripts)
    return app


def test_chat_asks_model_to_redo_unbacked_action(tmp_path):
    app = _app(tmp_path, [["Сохранил заметку."], ["Не сохранил: инструмент не вызывался."]])
    events = []
    answer = app.chat("сохрани это как заметку", "claims", lambda k, p: events.append((k, p)))
    assert answer == "Не сохранил: инструмент не вызывался."
    assert len(app.backend.seen) == 2
    assert any(k == "step" and p.get("label") == "Проверка действий" for k, p in events)
    assert "инструмент не вызывался" in app.backend.seen[1][-1]["content"]


def test_chat_does_not_ask_again_after_backed_write(tmp_path):
    call = ('<tool_call>{"name": "note_write", "arguments": '
            '{"title": "план", "body": "шаг"}}</tool_call>')
    app = _app(tmp_path, [[call], ["Записал заметку."]])
    events = []
    answer = app.chat("запиши заметку", "backed", lambda k, p: events.append((k, p)))
    assert answer == "Записал заметку."
    assert not any(k == "step" and p.get("label") == "Проверка действий" for k, p in events)


def test_voice_turn_uses_short_budget_and_narrow_tools(tmp_path):
    app = _app(tmp_path, [["ок"]], env={"TOOL_NATIVE": "1"})
    app.mcp_tools_enabled = False
    app.selfdev_enabled = False
    app.limits["native_max"] = 0
    sent = []

    def script(model, messages, on_delta, cancelled, **kwargs):
        sent.append(kwargs.get("tools") or [])
        on_delta("token", "ок")

    app.backend.stream = script
    app.chat("найди новости", "voice-narrow", lambda k, p: None, web=True, voice=True)
    names = {i.get("function", {}).get("name") for i in sent[0]}
    assert "web_search" in names
    assert "file_write" not in names and "skill_write" not in names


def test_voice_turn_stops_at_voice_round_limit(tmp_path):
    scripts = [['<tool_call>{"name": "memory_search", "arguments": {"query": "q%d"}}</tool_call>'
                % i] for i in range(10)]
    app = _app(tmp_path, scripts, env={"VOICE_MAX_ROUNDS": "2", "VOICE_MAX_CALLS": "5"})
    app.limits["voice_max_rounds"] = 2
    app.limits["voice_max_calls"] = 5
    app._call_tool = lambda tools, name, args, on_delta, step=0: __import__(
        "pulsenet.tools", fromlist=["Outcome"]).Outcome(True, "факт", label="Память")
    app.chat("найди факт", "voice-budget", lambda k, p: None, voice=True)
    # 2 раунда с инструментами + финальный текстовый запрос.
    assert len(app.backend.seen) == 3
