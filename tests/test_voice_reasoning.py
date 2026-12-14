# -*- coding: utf-8 -*-
"""Голосовой режим отключает reasoning, не меняя выбранную модель."""
import json

import pulsenet.llm as llm
from pulsenet.app import VOICE_MODE_RULES
from pulsenet.tools import Outcome
from tests.test_model_stability import _app


def test_voice_disables_reasoning_and_keeps_selected_model(tmp_path):
    app = _app(tmp_path)
    seen = []

    def script(model, messages, on_delta, cancelled, **kwargs):
        seen.append((model, kwargs))
        on_delta("token", "ok")

    app.backend.stream = script

    app.chat("обычный чат", "regular", lambda kind, payload: None, model="user/choice")
    app.chat("голос", "voice", lambda kind, payload: None, model="user/choice", voice=True)

    assert seen[0][0] == "user/choice"
    assert "reasoning_effort" not in seen[0][1]

    assert seen[1][0] == "user/choice"
    assert seen[1][1]["reasoning_effort"] == "none"


def test_voice_mode_disables_reasoning_without_forcing_brief_answers(tmp_path):
    app = _app(tmp_path)
    seen = []

    def script(model, messages, on_delta, cancelled, **kwargs):
        seen.append((messages, kwargs))
        on_delta("token", "ok")

    app.backend.stream = script
    app.chat("голос", "voice", lambda kind, payload: None,
             model="user/choice", voice_mode=True)

    assert seen[0][1]["reasoning_effort"] == "none"
    system = next(m["content"] for m in seen[0][0] if m["role"] == "system")
    assert VOICE_MODE_RULES not in system


def test_voice_mode_does_not_remove_tool_catalog(tmp_path):
    app = _app(tmp_path)
    app.mcp_tools_enabled = False
    app.memory_enabled = False
    app.selfdev_enabled = False
    app.env["TOOL_NATIVE"] = "1"
    app.limits["native_max"] = 0
    sent_tools = []
    executed_tools = []

    def script(model, messages, on_delta, cancelled, **kwargs):
        sent_tools.append(kwargs.get("tools") or [])
        if len(sent_tools) == 1:
            on_delta("native_tool_calls", [{
                "id": "call1", "name": "web_search", "arguments": {"query": "проверка"},
            }])
        else:
            on_delta("token", "ok")

    def run_tool(tools, name, args, on_delta, step=0):
        executed_tools.append(name)
        return Outcome(True, "результат поиска", label="Поиск")

    app.backend.stream = script
    app._call_tool = run_tool
    app.chat("найди последние новости", "voice-tools", lambda kind, payload: None,
             web=True, voice=True, voice_mode=True)

    tool_names = {
        item.get("function", {}).get("name")
        for item in sent_tools[0]
    }
    assert "web_search" in tool_names
    assert executed_tools == ["web_search"]


def test_sampling_profiles_are_mode_specific(tmp_path):
    """Шаг с инструментами собраннее финального текста; голос — самый предсказуемый."""
    app = _app(tmp_path)
    seen = []

    def script(model, messages, on_delta, cancelled, **kwargs):
        seen.append(kwargs)
        on_delta("token", "ok")

    app.backend.stream = script
    app.chat("просто ответь", "sampling-tools", lambda kind, payload: None)
    assert seen[0]["temperature"] == 0.3 and seen[0]["top_p"] == 0.9

    seen.clear()
    app.chat("голос", "sampling-voice", lambda kind, payload: None, voice=True)
    assert seen[0]["temperature"] == 0.4 and seen[0]["top_p"] == 0.9


def test_time_budget_forces_final_answer_without_tools(tmp_path):
    """Истёкший бюджет не обрывает ход: модель получает просьбу ответить текстом."""
    app = _app(tmp_path)
    app.limits["time_budget"] = 0.0001
    seen = []

    def script(model, messages, on_delta, cancelled, **kwargs):
        seen.append((messages, kwargs))
        on_delta("token", "итог")

    app.backend.stream = script
    answer = app.chat("сложная задача", "time-budget", lambda kind, payload: None)
    assert answer == "итог"
    assert seen[0][1].get("tools") is None
    assert "Ответь ТОЛЬКО текстом" in seen[0][0][-1]["content"]


def test_stream_reasoning_effort_is_optional(monkeypatch):
    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def __iter__(self):
            return iter([b"data: [DONE]\n\n"])

    requests = []

    def fake_urlopen(req, timeout=600):
        requests.append(json.loads(req.data.decode("utf-8")))
        return FakeResponse()

    monkeypatch.setattr(llm.urllib.request, "urlopen", fake_urlopen)
    backend = llm.OpenAICompat()
    backend.base_url = "http://fake/v1"
    backend.name = "fake"
    messages = [{"role": "user", "content": "привет"}]

    backend.stream("chosen/model", messages, lambda kind, payload: None, lambda: False)
    backend.stream("chosen/model", messages, lambda kind, payload: None, lambda: False,
                   reasoning_effort="none")

    assert requests[0]["model"] == requests[1]["model"] == "chosen/model"
    assert "reasoning_effort" not in requests[0]
    assert requests[1]["reasoning_effort"] == "none"
