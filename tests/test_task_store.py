# -*- coding: utf-8 -*-
"""Durable-план агента: TaskStore, сохранение todo_write и возобновление после рестарта."""
import os

from pulsenet.app import App
from pulsenet.chat_store import ChatStore
from pulsenet.task_store import TaskStore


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


def _app(tmp_path, scripts):
    app = App({"LLM_BACKEND": "lmstudio", "TRIPLEX_EXTRACT": "0",
               "TRIPLEX_MEMORY": "1"}, data_dir=str(tmp_path))
    app.backend = ScriptedBackend(scripts)
    return app


def test_task_store_roundtrip_version_and_close(tmp_path):
    store = TaskStore(str(tmp_path / "tasks.db"))
    first = store.save("u1", "c1", goal="собрать отчёт",
                       plan=[{"text": "шаг 1", "status": "pending"}])
    assert first["task_id"].startswith("t:") and first["version"] == 1
    assert first["status"] == "active" and first["goal"] == "собрать отчёт"

    second = store.save("u1", "c1", plan=[{"text": "шаг 1", "status": "done"}],
                        status="done")
    assert second["task_id"] == first["task_id"]     # одна задача на чат
    assert second["version"] == 2 and second["status"] == "done"
    assert second["goal"] == "собрать отчёт"

    store.add_step("u1", "c1", {"stop": "model_done"})
    got = store.get("u1", "c1")
    assert got["steps"] == [{"stop": "model_done"}]
    assert store.active("u1") == []                  # завершённая не всплывает

    third = store.save("u1", "c1", goal="новая", plan=[{"text": "a", "status": "pending"}])
    assert third["version"] == 4 and third["status"] == "active"
    assert [t["task_id"] for t in store.active("u1")] == [third["task_id"]]


def test_chat_plan_survives_restart(tmp_path):
    plan_call = ('<tool_call>{"name": "todo_write", "arguments": {"items": '
                 '[{"text": "шаг 1", "status": "pending"}]}}</tool_call>')
    app = _app(tmp_path, [[plan_call], ["Начал выполнение."]])
    events = []
    answer = app.chat("сделай две вещи", "c1", lambda k, p: events.append((k, p)), uid="u1")
    assert answer == "Начал выполнение."
    assert any(k == "todo" for k, _ in events)

    rec = app.tasks.get("u1", "c1")
    assert rec is not None and rec["status"] == "active"
    assert rec["goal"] == "сделай две вещи"
    assert rec["plan"] == [{"text": "шаг 1", "status": "pending"}]
    assert rec["steps"] and rec["steps"][-1]["stop"] == "model_done"

    # Новый процесс с той же базой: план поднимается в системный контекст.
    app2 = _app(tmp_path, [["Продолжаю с первого шага."]])
    app2.chat("продолжай", "c1", lambda k, p: None, uid="u1")
    system = app2.backend.seen[0][0]
    assert system["role"] == "system"
    assert "Незавершённый план" in system["content"]
    assert "шаг 1" in system["content"]
    assert app2.tasks.get("u1", "c1")["status"] == "active"


def test_history_hydrates_from_chat_store_after_restart(tmp_path):
    store = ChatStore(str(tmp_path / "chats.sqlite"))
    store.append("u1", "c1", [
        {"id": "m1", "role": "user", "text": "старый вопрос", "time": 1.0},
        {"id": "m2", "role": "assistant", "text": "старый ответ", "time": 2.0},
    ])
    app = _app(tmp_path, [["новый ответ"]])
    app.chat_store = store
    app.chat("новый вопрос", "u1:c1", lambda k, p: None, uid="u1")

    messages = app.backend.seen[0]
    pairs = [(m["role"], m["content"]) for m in messages if m["role"] != "system"]
    assert ("user", "старый вопрос") in pairs
    assert ("assistant", "старый ответ") in pairs
    assert pairs[-1] == ("user", "новый вопрос")


def test_list_tasks_returns_active_and_specific(tmp_path):
    app = _app(tmp_path, [["ok"]])
    app.tasks.save("u1", "u1:c1", goal="цель", plan=[{"text": "шаг", "status": "pending"}])
    app.tasks.save("u1", "u1:c2", goal="другое", plan=[{"text": "x", "status": "done"}], status="done")

    active = app.list_tasks("u1")
    assert [t["chat_id"] for t in active] == ["u1:c1"]       # свежие сверху, только active

    specific = app.list_tasks("u1", chat_id="u1:c1")
    assert len(specific) == 1 and specific[0]["goal"] == "цель"
    assert app.list_tasks("u1", chat_id="u1:none") == []
    assert app.list_tasks("u-other") == []
