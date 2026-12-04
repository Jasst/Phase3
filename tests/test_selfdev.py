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
