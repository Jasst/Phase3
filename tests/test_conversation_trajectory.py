# -*- coding: utf-8 -*-
"""Phase6: явная траектория беседы, поворот в моменте и смена маршрута."""
from pulsenet.app import App
from pulsenet.task_store import TaskStore
from pulsenet.triplex.trajectory import ConversationTrajectory, advance, memory_query, system_block


def test_continue_preserves_goal_and_route():
    first = advance(None, "написать документацию и проверить примеры")
    second = advance(first, "продолжай", [{"role": "user", "content": "написать документацию"}])

    assert second.transition == "continue"
    assert second.goal == first.goal
    assert second.route == first.route
    assert second.version == first.version + 1
    assert second.focus == first.focus


def test_ordinary_clarification_updates_focus_without_erasing_goal():
    first = advance(None, "подготовить релиз")
    second = advance(first, "сначала посмотри тесты", [{"role": "user", "content": first.goal}])

    assert second.transition == "revise"
    assert second.goal == first.goal
    assert second.focus == "сначала посмотри тесты"
    assert second.version == first.version + 1


def test_explicit_pivot_in_middle_replaces_old_route_and_drops_stale_context():
    first = advance(None, "написать документацию")
    stale_turns = [
        {"role": "user", "content": "написать документацию"},
        {"role": "assistant", "content": "продолжаю документацию"},
    ]
    message = "Нет, не о том. Переключись на исправление падающих тестов"
    second = advance(first, message, stale_turns)

    assert second.transition == "pivot"
    assert second.goal == "исправление падающих тестов"
    assert second.focus == "исправление падающих тестов"
    assert first.goal in second.abandoned
    assert first.goal not in second.route
    assert all("документ" not in item for item in second.route)
    assert second.alternatives == []

    query = memory_query(message, stale_turns, second)
    assert "исправление падающих тестов" in query
    assert "продолжаю документацию" not in query
    assert "Текущая цель: написать документацию" not in query


def test_pivot_without_new_target_clears_old_course_and_requests_clarification():
    first = advance(None, "реализовать старую фичу")
    second = advance(first, "нет, не то", [{"role": "user", "content": first.goal}])

    assert second.transition == "pivot"
    assert second.goal == ""
    assert second.focus == ""
    assert second.route == []
    assert second.alternatives == []
    assert second.mode == "clarify"
    assert first.goal in second.abandoned
    query = memory_query("нет, не то", [{"role": "user", "content": first.goal}], second)
    assert first.goal not in query


def test_correction_revises_detail_not_protect_old_assumption():
    first = advance(None, "обновить документацию")
    second = advance(first, "Я имел в виду README, а не CHANGELOG")

    assert second.transition == "revise"
    assert second.goal == first.goal
    assert second.focus == "README"
    assert "CHANGELOG" not in second.focus
    assert any("исправил" in event["reason"] for event in second.history[-1:])


def test_not_x_but_y_correction():
    first = advance(None, "выбрать формат")
    second = advance(first, "not X but Y")
    assert second.transition == "revise"
    assert second.focus == "Y"


def test_reset_starts_new_task_and_keeps_audit_history():
    first = advance(None, "старая задача")
    first = advance(first, "переключись на другое")
    second = advance(first, "забудь всё. Новая задача: проверить тесты")

    assert second.transition == "reset"
    assert second.goal == "проверить тесты"
    assert second.focus == "проверить тесты"
    assert second.alternatives == []
    assert second.history                       # журнал переходов не стирается
    assert first.goal in second.abandoned
    assert first.goal not in second.route


def test_reset_without_new_target_clears_goal_route_and_requests_clarification():
    first = advance(None, "старая задача")
    second = advance(first, "забудь всё")

    assert second.transition == "reset"
    assert second.goal == ""
    assert second.focus == ""
    assert second.route == []
    assert second.alternatives == []
    assert second.mode == "clarify"
    assert first.goal in second.abandoned


def test_stop_pauses_route_without_requiring_new_goal():
    first = advance(None, "сделать что-то")
    second = advance(first, "стоп")

    assert second.transition == "stop"
    assert second.mode == "paused"
    assert second.goal == first.goal
    assert second.route == []
    assert second.alternatives == []


def test_system_block_explains_revision_pivot_reset_self_organization_and_no_agi_overclaim():
    trajectory = advance(None, "проверить тесты")
    trajectory = advance(trajectory, "переключись на документацию")
    text = system_block(trajectory)

    assert "[CONVERSATION_TRAJECTORY · Phase6]" in text
    assert "transition=pivot" in text
    assert "Новейшее сообщение пользователя" in text
    assert "`pivot`/`reset`" in text
    assert "`revise`" in text
    assert "Самоорганизация" in text
    assert "сильнее старой цели" in text
    assert "не утверждать" in text and "AGI" in text


def test_memory_query_uses_conversation_focus_and_one_recent_turn_without_stale_reset():
    trajectory = advance(None, "исправить тесты")
    query = memory_query(
        "а почему?",
        [
            {"role": "user", "content": "старая нерелевантная задача"},
            {"role": "assistant", "content": "проверил test_chain"},
        ],
        trajectory,
    )
    assert "исправить тесты" in query
    assert "проверил test_chain" in query
    assert "а почему?" in query


def test_serialization_roundtrip_and_bad_data():
    trajectory = advance(None, "новая задача")
    restored = ConversationTrajectory.from_dict(trajectory.to_dict())
    assert restored == trajectory
    assert ConversationTrajectory.from_dict(None, conversation_id="c").conversation_id == "c"


class _ScriptedBackend:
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


class _RecordingMemory:
    def __init__(self):
        self.queries = []

    def recall(self, query, **kwargs):
        self.queries.append(query)
        return {"context": ""}


def _app(tmp_path, scripts):
    app = App({"LLM_BACKEND": "lmstudio", "TRIPLEX_EXTRACT": "0", "TRIPLEX_MEMORY": "1"},
              data_dir=str(tmp_path))
    app.backend = _ScriptedBackend(scripts)
    app.memory = _RecordingMemory()
    return app


def test_app_mid_conversation_pivot_changes_memory_tool_context_and_system_route(tmp_path):
    app = _app(tmp_path, [["первый ответ"], ["второй ответ"], ["третий ответ"]])
    uid, chat_id = "u1", "c1"

    app.chat("написать документацию", chat_id, lambda k, p: None, uid=uid)
    app.chat("переключись на исправление падающих тестов", chat_id, lambda k, p: None, uid=uid)

    trajectory = app.get_trajectory(uid, chat_id)
    assert trajectory["transition"] == "pivot"
    assert trajectory["goal"] == "исправление падающих тестов"

    second_system = app.backend.seen[1][0]["content"]
    assert "[CONVERSATION_TRAJECTORY · Phase6]" in second_system
    assert "transition=pivot" in second_system
    route = second_system.split("route:\n", 1)[1].split("alternatives:", 1)[0]
    assert "документацию" not in route
    assert "исправление падающих тестов" in route

    memory_query = app.memory.queries[1]
    assert "исправление падающих тестов" in memory_query
    assert "написать документацию" not in memory_query

    # Простое «продолжай» после поворота не возвращает отменённую цель.
    app.chat("продолжай", chat_id, lambda k, p: None, uid=uid)
    third_system = app.backend.seen[2][0]["content"]
    assert "исправление падающих тестов" in third_system
    assert "goal: написать документацию" not in third_system


def test_pivot_clears_stale_durable_plan_but_not_artifacts(tmp_path):
    app = _app(tmp_path, [["ok"]])
    uid, chat_id = "u1", "c1"
    app.tasks.save(
        uid, chat_id, goal="старая задача",
        plan=[{"text": "старый шаг", "status": "pending"}],
        status="active", artifacts=[{"path": "already-made.txt"}],
    )

    app.chat("переключись на новую задачу", chat_id, lambda k, p: None, uid=uid)

    rec = app.tasks.get(uid, chat_id)
    assert rec is not None
    assert rec["goal"] == "новую задачу"
    assert rec["plan"] == []
    assert rec["artifacts"] == [{"path": "already-made.txt"}]
    assert rec["steps"]                         # аудит прошлых ходов не стирается


def test_task_store_reset_clears_plan_not_artifacts_or_steps(tmp_path):
    store = TaskStore(str(tmp_path / "tasks.db"))
    store.save("u", "c", goal="old", plan=[{"text": "x", "status": "pending"}],
               artifacts=[{"file": "x"}])
    store.add_step("u", "c", {"event": "old"})

    reset = store.reset("u", "c", goal="new")
    assert reset is not None
    assert reset["goal"] == "new"
    assert reset["plan"] == []
    assert reset["artifacts"] == [{"file": "x"}]
    assert reset["steps"] == [{"event": "old"}]
