# -*- coding: utf-8 -*-
"""Учёт применения навыков: read/applied, partial, идемпотентность сигналов."""
from pulsenet.selfdev import SkillLedger
from pulsenet.workspace import Workspace


def _impulse(title="Проверка деплоя", trigger="проверка деплоя"):
    return {
        "title": title,
        "trigger": trigger,
        "body": "Цель: проверка деплоя\n1. Проверь контейнеры.\n2. Сверь порт и логи.",
        "thought_ids": ["t-1"],
    }


def _ledger(tmp_path, cfg=None):
    ws = Workspace(str(tmp_path))
    led = SkillLedger(str(tmp_path), "u1", ws, cfg or {"min_runs": 3, "min_rate": 0.8})
    return ws, led, led.observe(_impulse())["name"]


def test_uses_and_applies_are_counted_separately(tmp_path):
    _, led, name = _ledger(tmp_path)
    assert led.record_use(name)["uses"] == 1
    assert led.record_use(name)["uses"] == 2
    # явное применение без повторного подсчёта чтения
    out = led.record_use(name, applied=True, count_use=False)
    assert out["uses"] == 2 and out["applies"] == 1
    rec = led.detail(name)
    assert rec["uses"] == 2 and rec["applies"] == 1


def test_partial_signal_half_weight_and_not_strong(tmp_path):
    _, led, name = _ledger(tmp_path)
    res = led.signal(name, True, "user", "частично", episode_id="ep-1", partial=True)
    assert res["status"] == "recorded" and res["partial"] is True
    rec = led.detail(name)
    assert rec["runs"] == 1
    assert rec["success"] == 0.5
    assert rec["strong_success"] == 0.0


def test_signal_is_idempotent_per_episode_and_source(tmp_path):
    _, led, name = _ledger(tmp_path)
    first = led.signal(name, True, "tests", "ок", episode_id="ep-2")
    dup = led.signal(name, True, "tests", "ок", episode_id="ep-2")
    other = led.signal(name, True, "user", "принято", episode_id="ep-2")
    assert first["status"] == "recorded"
    assert dup["status"] == "duplicate_signal"
    assert other["status"] == "recorded"
    rec = led.detail(name)
    assert rec["runs"] == 2
    assert rec["strong_success"] == 2.0
    assert len(rec["signal_log"]) == 2


def test_detail_and_summary_expose_gates_and_signals(tmp_path):
    _, led, name = _ledger(tmp_path)
    led.signal(name, False, "user", "сломан порт", episode_id="ep-3")
    detail = led.detail(name)
    assert detail["status"] == "ok"
    assert detail["gates"]["strong_success"]["ok"] is False
    assert detail["signal_log"][-1]["note"] == "сломан порт"
    assert detail["lessons"] == ["сломан порт"]
    summary = led.summary()
    cand = next(row for row in summary["candidates"] if row["name"] == name)
    assert "applies" in cand and "last_signal" in cand
    assert cand["last_source"] == "user"
