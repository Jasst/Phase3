# -*- coding: utf-8 -*-
"""Текущее время передаётся модели свежим системным блоком."""
from datetime import datetime, timezone

from pulsenet.app import current_time_context, messages_with_current_time
from tests.test_model_stability import _app


def test_current_time_context_uses_server_timezone_and_utc():
    now = datetime(2026, 12, 9, 0, 30, tzinfo=timezone.utc)
    out = current_time_context({"PULSENET_TIMEZONE": "Europe/Moscow"}, now=now)

    assert "[CURRENT_TIME]" in out
    assert "Локальное время сервера: 2026-12-09T03:30:00+03:00" in out
    assert "UTC: 2026-12-09T00:30:00+00:00" in out
    assert "Локальная дата: 2026-12-09" in out
    assert "День недели: среда" in out
    assert "Часовой пояс: Europe/Moscow" in out


def test_messages_with_current_time_preserves_history_and_system_prompt():
    original = [
        {"role": "system", "content": "основные правила"},
        {"role": "user", "content": "какая дата?"},
    ]
    result = messages_with_current_time(original, {"PULSENET_TIMEZONE": "Europe/Moscow"})

    assert len(original) == 2                       # исходная история не мутируется
    assert len(result) == 2
    assert result[0]["role"] == "system"
    assert result[0]["content"].startswith(original[0]["content"])
    assert "В отдельном системном блоке `[CURRENT_TIME]`" in result[0]["content"]
    assert "[CURRENT_TIME]" in result[0]["content"]
    assert result[1] == original[1]


def test_chat_injects_current_time_in_regular_and_voice_modes(tmp_path):
    app = _app(tmp_path)
    requests = []

    def script(model, messages, on_delta, cancelled, **kwargs):
        requests.append(messages)
        on_delta("token", "ok")

    app.backend.stream = script
    app.chat("какая дата?", "regular", lambda kind, payload: None)
    app.chat("какая дата?", "voice", lambda kind, payload: None, voice_mode=True, voice=True)

    for request in requests:
        current_time_blocks = [
            m for m in request
            if m.get("role") == "system" and "[CURRENT_TIME]" in str(m.get("content"))
        ]
        assert len(current_time_blocks) == 1
