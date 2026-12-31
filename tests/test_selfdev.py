# -*- coding: utf-8 -*-
"""S-слой (навыки), эпизоды и M3-консенсус: ворота, откат и защита от самоподкрепления."""
from __future__ import annotations

import os

import pytest

from pulsenet.app import App
from pulsenet.selfdev import (Episode, EpisodeStore, SkillLedger, decide, diversity,
                              run_debate, slugify)
from pulsenet.selfdev.consensus import Sample, as_system_block
from pulsenet.workspace import Workspace


# ---------- эпизоды ----------

def test_episodes_append_signal_and_stats(tmp_path):
    store = EpisodeStore(str(tmp_path), "u1")
    eid = store.append(Episode(task="проверь деплой", confidence=0.8, outcome="accepted"))
    assert eid.startswith("e-")
    assert store.stats()["episodes"] == 1

    store.add_signal(eid, "user", 1.0, "принято")
    ep = EpisodeStore(str(tmp_path), "u1").get(eid)
    assert ep is not None and len(ep.signals) == 1
    stats = store.stats()
    assert stats["external_signals"] == 1
    assert stats["self_signals"] == 0
    assert stats["self_reinforcement_ratio"] == 0.0
    assert stats["brier"] == pytest.approx(0.04, abs=1e-6)

    store.add_signal(eid, "model", 1.0, "мне кажется, хорошо")
    stats = store.stats()
    assert stats["self_signals"] == 1
    assert stats["self_reinforcement_ratio"] == 0.5


def test_episode_store_rejects_bad_uid(tmp_path):
    with pytest.raises(ValueError):
        EpisodeStore(str(tmp_path), "../escape")
    with pytest.raises(ValueError):
        EpisodeStore(str(tmp_path), "u 1")


def test_episode_stats_speed_and_effective_success(tmp_path):
    store = EpisodeStore(str(tmp_path), "u1")
    store.append(Episode(task="a", confidence=0.8, outcome="accepted", elapsed_ms=100,
                         tokens_out=20, tools=["code_audit"], skills_used=["s1"]))
    eid = store.append(Episode(task="b", confidence=0.6, outcome="unknown", elapsed_ms=300,
                               tokens_out=60, tools=["code_audit", "x"], failures=1))
    store.add_signal(eid, "eval", 1.0, "ok")
    stats = store.stats()
    assert stats["outcomes"] == {"accepted": 1, "unknown": 1}
    assert stats["effective_outcomes"] == {"accepted": 2}
    assert stats["rated"] == 2 and stats["task_success"] == 1.0
    assert stats["skill_reuse_rate"] == 0.5
    assert stats["tool_error_rate"] == round(1 / 3, 4)
    assert stats["time_to_answer_ms"] == 200.0
    assert stats["latency_ms"] == {"avg_ms": 200.0, "p50_ms": 100.0, "p95_ms": 300.0,
                                   "max_ms": 300.0, "n": 2}
    assert stats["tokens_out"] == 80
    assert stats["tokens_per_sec"] == 200.0
    assert stats["brier"] == pytest.approx(0.10, abs=1e-6)

    bare = EpisodeStore(str(tmp_path / "bare"), "u1")
    empty = bare.stats()
    assert empty["task_success"] is None and empty["time_to_answer_ms"] is None
    assert empty["latency_ms"]["p50_ms"] is None and empty["tokens_per_sec"] is None
    bare.append(Episode(task="c", outcome="accepted"))
    only = bare.stats()
    assert only["task_success"] == 1.0 and only["skill_reuse_rate"] == 0.0
    assert only["tool_error_rate"] is None and only["time_to_answer_ms"] is None


def test_episode_index_is_per_uid(tmp_path):
    EpisodeStore(str(tmp_path), "u1").append(Episode(task="a"))
    EpisodeStore(str(tmp_path), "u2").append(Episode(task="b"))
    assert EpisodeStore(str(tmp_path), "u1").stats()["episodes"] == 1
    assert EpisodeStore(str(tmp_path), "u2").stats()["episodes"] == 1


# ---------- навыки: ворота ----------

def _impulse(title="Импульс: проверка деплоя", trigger="проверка деплоя"):
    return {"title": title, "trigger": trigger,
            "body": "Цель: проверка деплоя\n1. Проверь контейнеры.\n2. Сверь порт и логи.",
            "thought_ids": ["t-1"], "open_questions": ["какой порт?"]}


def test_self_signal_cannot_promote_skill(tmp_path):
    ws = Workspace(str(tmp_path))
    ledger = SkillLedger(str(tmp_path), "u1", ws, {"min_runs": 3, "min_rate": 0.8})
    name = ledger.observe(_impulse())["name"]
    for _ in range(5):
        out = ledger.signal(name, True, "model")
        assert out["status"] == "ignored_self_signal"
    assert ledger.promote(name)["status"] == "blocked"
    assert ledger.summary()["states"]["active"] == 0


def test_skill_needs_strong_signal_and_gates(tmp_path):
    ws = Workspace(str(tmp_path))
    ledger = SkillLedger(str(tmp_path), "u1", ws, {"min_runs": 3, "min_rate": 0.8,
                                                   "min_strong": 1.0})
    name = ledger.observe(_impulse())["name"]
    for _ in range(2):
        ledger.signal(name, True, "tools")
    blocked = ledger.promote(name)
    assert blocked["status"] == "blocked"
    assert "strong_success" in blocked["failed"]

    ledger.signal(name, True, "user", "пользователь принял")
    promoted = ledger.promote(name)
    assert promoted["status"] == "promoted"
    assert promoted["version"] == 1
    assert ws.skill_read(name)["status"] == "active"
    assert [s["name"] for s in ws.skill_list()] == [name]
    assert name in ws.skill_catalog()


def test_skill_eval_regression_blocks_promotion(tmp_path):
    ledger = SkillLedger(str(tmp_path), "u1", Workspace(str(tmp_path)),
                         {"min_runs": 1, "min_rate": 0.5, "min_strong": 1.0})
    name = ledger.observe(_impulse())["name"]
    ledger.signal(name, True, "tests")
    blocked = ledger.promote(name, lambda _r: {"margin": -0.1, "regressions": 0,
                                                "source": "eval"})
    assert blocked["status"] == "blocked"
    assert "eval" in blocked["reason"]
    assert ledger.summary()["states"]["active"] == 0


def test_failed_skill_is_demoted_after_two_streaks(tmp_path):
    ws = Workspace(str(tmp_path))
    ledger = SkillLedger(str(tmp_path), "u1", ws, {"min_runs": 1, "min_rate": 0.5})
    name = ledger.observe(_impulse())["name"]
    ledger.signal(name, True, "user")
    assert ledger.promote(name)["status"] == "promoted"

    ledger.signal(name, False, "user", "сломалось")
    ledger.signal(name, False, "user", "снова сломалось")
    out = ledger.auto_review()
    assert out and out[0]["status"] == "deprecated"
    assert ws.skill_list() == []
    assert ws.skill_read(name)["status"] == "deprecated"


def test_deprecated_skill_is_not_resurrected_by_write(tmp_path):
    ws = Workspace(str(tmp_path))
    ws.skill_write("deploy-check", "проверка деплоя перед релизом", "1. docker ps")
    ws.set_skill_status("deploy-check", "deprecated")
    ws.skill_write("deploy-check", "проверка деплоя перед релизом", "2. обновлено")
    assert ws.skill_read("deploy-check")["status"] == "deprecated"
    assert ws.skill_list() == []
    assert ws.skill_match("проверка деплоя") == []


def test_slugify_is_path_safe():
    assert slugify("Импульс: проверка деплоя") == "impuls-proverka-deploya"
    assert slugify("!!!").startswith("skill-")
    assert slugify("a").startswith(("skill-", "sk-"))


# ---------- M3: консенсус ----------

def test_verifier_chooses_answer_not_self_opinion():
    samples = [Sample("a", "порт 8443, конфиг проверен", 0),
               Sample("b", "порт 443, сертификат истёк", 1),
               Sample("c", "порт 8443, но конфиг не проверен", 2)]
    out = decide("какой порт?", samples, scores=[0.4, 0.9, 0.2], self_opinion=1.0)
    assert out.chosen_index == 1
    assert out.selected_by == "verifier"
    assert out.confidence == 0.9
    assert out.self_opinion == 0.1          # кап, а не влияние на выбор


def test_correlated_streams_are_reported():
    text = "порт 8443, проверить конфиг и перезапустить"
    out = decide("какой порт?", [Sample("a", text, 0), Sample("b", text, 1), Sample("c", text, 2)])
    assert out.diversity == 0.0
    assert out.effective_streams == 1.0
    assert any("коррелированы" in w for w in out.warnings)
    assert any("без внешнего верификатора" in w for w in out.warnings)


def test_debate_order_and_arbiter_selection():
    calls = []

    def advocate(q):
        calls.append("a")
        return "Тезис: порт 8443."

    def critic(q, positive):
        calls.append("c")
        assert "8443" in positive
        return "Критика: конфиг не проверен."

    def arbiter(q, positive, negative):
        calls.append("r")
        assert "8443" in positive and "конфиг" in negative
        return "Вывод: сначала проверить конфиг nginx, потом называть порт."

    out = run_debate("какой порт?", advocate, critic, arbiter)
    assert calls == ["a", "c", "r"]
    assert out.chosen_index == 2
    assert out.selected_by == "arbiter"
    assert "конфиг nginx" in out.chosen
    assert "Предварительный вывод" in as_system_block(out)


def test_diversity_metric():
    assert diversity(["альфа бета гамма", "альфа бета гамма"]) == 0.0
    assert diversity(["альфа бета гамма", "дельта эпсилон дзета"]) == 1.0


# ---------- интеграция с App ----------

class _Mem:
    def __init__(self):
        self.calls = []

    def feedback(self, **kw):
        self.calls.append(kw)
        return {"status": "ok"}


class _Tools:
    def __init__(self):
        self.thought_id = "t-1"
        self.thought_path = ["f-1", "f-2"]
        self.gaps = []
        self.skills_used = []
        self.feedback_sent = False


def _app(tmp_path):
    env = {"LLM_BACKEND": "lmstudio", "TRIPLEX_EXTRACT": "0", "TRIPLEX_MEMORY": "1",
           "PULSENET_SELFDEV_IMPULSES": "0",
           "AGENT_WORKSPACE_DIR": str(tmp_path / "ws")}
    return App(env, data_dir=str(tmp_path / "data"))


def test_auto_feedback_has_no_positive_self_signal(tmp_path):
    app = _app(tmp_path)
    mem = _Mem()
    app.memory = mem
    app.memory_enabled = True
    tools = _Tools()

    app._auto_memory_feedback(tools, "model_done", True, 0, [])
    assert mem.calls == []                  # успех модели не подкрепляет сам себя

    app._auto_memory_feedback(tools, "model_done", True, 2, [])
    assert len(mem.calls) == 1
    assert mem.calls[0]["valence"] == -0.25
    assert mem.calls[0]["outcome"] == "rejected"


def test_record_episode_writes_external_signal(tmp_path):
    app = _app(tmp_path)
    tools = _Tools()
    tools.skills_used = ["deploy-check"]
    eid = app._record_episode(uid="u1", chat_id="u1:chat", message="проверь деплой",
                              answer="готово", stop_reason="model_done", failures=1,
                              trace=["memory_search(query)→ok", "code_audit(path)→✕"],
                              tools=tools)
    assert eid
    store = EpisodeStore(str(tmp_path / "ws"), "u1")
    ep = store.get(eid)
    assert ep is not None
    assert ep.outcome == "error"
    assert ep.signals[0]["source"] == "tools"
    assert ep.skills_used == ["deploy-check"]
    assert store.stats()["self_reinforcement_ratio"] == 0.0


def test_debate_uses_three_roles_and_records_episode(tmp_path):
    app = _app(tmp_path)

    class _Backend:
        name = "fake"

        def stream(self, model, messages, on_delta, cancelled, temperature=0.7,
                   max_tokens=512, tools=None):
            prompt = messages[-1]["content"]
            if "Ты — адвокат" in prompt:
                text = "Тезис: порт 8443."
            elif "Ты — критик" in prompt:
                text = "Критика: конфиг не проверен."
            else:
                text = "Вывод: проверить nginx.conf, потом называть порт."
            on_delta("token", text)

    app.backend = _Backend()
    out = app.debate("какой порт у nginx?", uid="u1")
    assert [s["role"] for s in out["samples"]] == ["advocate", "critic", "arbiter"]
    assert out["chosen_index"] == 2
    assert out["system_block"]
    assert EpisodeStore(str(tmp_path / "ws"), "u1").stats()["episodes"] == 1


def test_raw_impulse_request_is_not_saved_as_skill(tmp_path):
    from pulsenet.selfdev.skills import skill_quality_reason
    raw = {"title": "Ты осознаёшь себя через инструменты?",
           "trigger": "вызови memory_impulses и кратко перечисли выводы о себе",
           "body": "Вызови memory_impulses и кратко перечисли, какие выводы о себе ты видишь?"}
    assert skill_quality_reason(raw["title"], raw["trigger"], raw["body"]) == "no_procedure"
    ledger = SkillLedger(str(tmp_path), "u1", Workspace(str(tmp_path)))
    out = ledger.observe(raw)
    assert out["status"] == "skipped" and out["reason"].startswith("low_quality:")
    assert ledger._load() == {}

    good = {"title": "Проверка деплоя", "trigger": "проверить деплой после выката",
            "body": "## Шаги\n1. Проверь контейнеры.\n2. Сверь порт и логи."}
    assert ledger.observe(good)["status"] == "candidate"
    assert "procedure" in ledger.gates(ledger._load()[next(iter(ledger._load()))])


# ---------- петли обратной связи ----------

def test_brier_uses_external_signal_when_outcome_unknown(tmp_path):
    store = EpisodeStore(str(tmp_path), "u1")
    eid = store.append(Episode(task="t", confidence=0.5, outcome="unknown"))
    assert store.stats()["brier"] is None          # без внешнего сигнала калибровки нет
    store.add_signal(eid, "user", 1.0, "принято")
    assert store.stats()["brier"] == pytest.approx(0.25, abs=1e-6)


def test_record_episode_sets_confidence(tmp_path):
    app = _app(tmp_path)
    tools = _Tools()
    eid = app._record_episode(uid="u1", chat_id="u1:chat", message="вопрос", answer="ответ",
                              stop_reason="model_done", failures=0, trace=[], tools=tools)
    ep = EpisodeStore(str(tmp_path / "ws"), "u1").get(eid)
    assert ep is not None and 0.0 < ep.confidence <= 1.0


def test_selfdev_signal_credits_skills_and_memory(tmp_path):
    app = _app(tmp_path)
    mem = _Mem()
    app.memory = mem
    app.memory_enabled = True
    store, ledger = app.selfdev_for("u1")
    name = ledger.observe(_impulse())["name"]
    eid = store.append(Episode(task="проверь деплой", thought_id="t-1", fact_ids=["f-1"],
                              skills_used=[name], confidence=0.6))
    out = app.selfdev_signal("u1", episode_id=eid, ok=True, source="user", note="помогло")
    assert out["episode"]["status"] == "recorded"
    assert out["skills"][0]["status"] == "recorded"
    assert out["memory"]["status"] == "ok"
    assert mem.calls and mem.calls[0]["fact_ids"] == ["f-1"]
    assert mem.calls[0]["valence"] == 1.0
    rec = ledger._load()[name]
    assert rec.runs == 1 and rec.success == 1.0


def test_selfdev_signal_does_not_feed_memory_from_model(tmp_path):
    app = _app(tmp_path)
    mem = _Mem()
    app.memory = mem
    app.memory_enabled = True
    store, ledger = app.selfdev_for("u1")
    name = ledger.observe(_impulse())["name"]
    eid = store.append(Episode(task="t", thought_id="t-1", fact_ids=["f-1"], skills_used=[name]))
    out = app.selfdev_signal("u1", episode_id=eid, ok=True, source="model")
    assert "memory" not in out
    assert mem.calls == []
    assert out["skills"][0]["status"] == "ignored_self_signal"


def test_index_dropbox_restores_overflow(tmp_path):
    import queue
    import threading
    app = App.__new__(App)                         # без воркера: проверяем сами методы
    app._index_q = queue.Queue(maxsize=2)
    app._index_dropbox = str(tmp_path / "index_dropbox.jsonl")
    app._index_dropbox_lock = threading.Lock()
    app.log_error = lambda *args: None
    app._index_dropbox_put(("текст", "chat", "user", "u1"))
    app._index_dropbox_put(("второй", "chat", "user", "u1"))
    assert app._index_dropbox_restore() == 2
    assert app._index_q.qsize() == 2
    assert not os.path.exists(app._index_dropbox)


# ---------- версии навыков ----------

def test_workspace_skill_rollback_restores_previous_version(tmp_path):
    ws = Workspace(str(tmp_path))
    ws.skill_write("deploy-check", "проверка деплоя после выката",
                   "1. Проверь контейнеры.\n2. Сверь логи.")
    ws.skill_write("deploy-check", "проверка деплоя после выката",
                   "1. Проверь контейнеры.\n2. Сверь порт.\n3. Сверь логи.")
    out = ws.skill_rollback("deploy-check")
    assert out["status"] == "rolled_back"
    assert "Сверь порт" not in ws.skill_read("deploy-check")["body"]


def test_ledger_refresh_from_workspace_after_rollback(tmp_path):
    ws = Workspace(str(tmp_path))
    ledger = SkillLedger(str(tmp_path), "u1", ws)
    ws.skill_write("deploy-check", "проверка деплоя после выката",
                   "## Шаги\n1. Проверь контейнеры.\n2. Сверь логи.")
    ledger.observe({"name": "deploy-check", "title": "Проверка деплоя",
                    "trigger": "проверить деплой", "body": ws.skill_read("deploy-check")["body"]})
    ws.skill_write("deploy-check", "проверка деплоя после выката",
                   "## Шаги\n1. Проверь контейнеры.\n2. Сверь порт.\n3. Сверь логи.")
    assert ledger.refresh_from_workspace("deploy-check")["status"] == "synced"
    assert "Сверь порт" in ledger._load()["deploy-check"].body


def test_ledger_revise_and_discard_pending(tmp_path):
    ws = Workspace(str(tmp_path))
    ledger = SkillLedger(str(tmp_path), "u1", ws)
    name = ledger.observe(_impulse())["name"]
    out = ledger.revise(name, "## Шаги\n1. Проверь контейнеры.\n2. Сверь порт и логи.",
                        reason="учтён урок")
    assert out["status"] == "revision_pending"
    assert ledger._load()[name].pending is not None
    assert ledger.discard_pending(name)["status"] == "discarded"
    assert ledger._load()[name].pending is None
