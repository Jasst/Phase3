# -*- coding: utf-8 -*-
"""Голосовой режим отключает reasoning, не меняя выбранную модель."""
import json

import pulsenet.llm as llm
from pulsenet.app import VOICE_MODE_RULES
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
