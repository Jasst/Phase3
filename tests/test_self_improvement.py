# -*- coding: utf-8 -*-
"""Ворота фактов, актуальность импульсов, пересмотр навыков и виток самоулучшения."""
from datetime import datetime, timedelta, timezone

from pulsenet.selfdev.skills import SkillLedger
from pulsenet.triplex import HashEncoder, TriplexMemory
from pulsenet.triplex.noise import MAX_OBJECT_CHARS, fact_gate_reason
from pulsenet.triplex.thoughts import ThoughtLog, ThoughtState


# ---------- ворота фактов ----------

def test_gate_rejects_low_confidence_and_sentence_like_entities():
    assert fact_gate_reason("Маша", "любит", "кота", 0.2) == "low_confidence"
    assert fact_gate_reason("Маша", "любит", "кота", 0.35) == ""
    long_subject = "Предложение, которое модель приняла за имя сущности и записала как субъект факта"
    assert len(long_subject) > 60
    assert fact_gate_reason(long_subject, "является", "Истина", 0.8) == "overlong_subject"
    assert fact_gate_reason("Phase3", "хранит", "x" * (MAX_OBJECT_CHARS + 1), 0.9) == "overlong_object"
    assert fact_gate_reason("Нел", "нел", "нел", 0.9) == "self_loop"
    assert fact_gate_reason("Нел", "", "мир", 0.9) == "empty_relation"


def test_gate_passes_normal_facts():
    assert fact_gate_reason("Нел", "использует", "memory_think", 0.8) == ""


def test_ingest_drops_gated_facts_and_keeps_good_ones(tmp_path):
    mem = TriplexMemory(str(tmp_path / "t"), encoder=HashEncoder(256))
    text = "Маша любит кота. Кот лежит на коврике."

    def extractor(_t):
        return {"entities": [], "facts": [
            {"s": "Маша", "r": "любит", "o": "кота", "evidence": "Маша любит кота", "conf": 0.2},
            {"s": "кот", "r": "лежит_на", "o": "коврик", "evidence": "Кот лежит на коврике", "conf": 1.0},
        ]}

    out = mem.ingest(text, extractor=extractor)
    statuses = [f["status"] for f in out["facts"]]
    assert statuses == ["rejected_gate", "ok"]
    assert any(d["reason"] == "gate:low_confidence" for d in out["dropped"])


# ---------- актуальность и затухание импульсов ----------

def _thought(tid, path, goal="проверить связи", status="accepted", when=None):
    st = ThoughtState(thought_id=tid, goal=goal, query=goal, path=list(path), paths=[],
                      outcome={"status": status})
    if when is not None:
        st.updated_at = when.isoformat(timespec="microseconds")
        st.created_at = st.updated_at
    return st


def test_impulse_does_not_leak_retracted_paths(tmp_path):
    log = ThoughtLog(str(tmp_path / "thoughts.jsonl"))
    now = datetime.now(timezone.utc)
    for i in range(2):
        log.append(_thought(f"dead{i}", ["f:live", "f:gone"], when=now))
    log.append(_thought("ok1", ["f:live"], when=now))
    log.append(_thought("ok2", ["f:live"], when=now))
    live = {"f:live": True, "f:gone": False}

    cands = log.impulse_candidates(5, is_live=lambda fid: live[fid], now=now)
    assert len(cands) == 1
    assert cands[0]["path_ids"] == ["f:live"]
    assert cands[0]["count"] == 2
    assert cands[0]["freshness"] == 1.0
    assert cands[0]["kind"] == "skill_candidate"


def test_stale_path_blocks_skill_promotion_but_keeps_note(tmp_path):
    log = ThoughtLog(str(tmp_path / "thoughts.jsonl"))
    now = datetime.now(timezone.utc)
    log.append(_thought("a", ["f:live", "f:old"], when=now))
    log.append(_thought("b", ["f:live", "f:old"], when=now))
    log.append(_thought("c", ["f:live"], when=now))
    # f:old закрыт: две строки с ним выпадают, остаётся одна мысль на полностью живом пути
    cands = log.impulse_candidates(5, is_live=lambda fid: fid != "f:old", now=now)
    assert len(cands) == 1
    assert cands[0]["path_ids"] == ["f:live"]
    assert cands[0]["count"] == 1
    assert cands[0]["kind"] == "note"          # одного подтверждения мало для скилла


def test_old_confirmations_fade_with_half_life(tmp_path):
    log = ThoughtLog(str(tmp_path / "thoughts.jsonl"))
    now = datetime.now(timezone.utc)
    log.append(_thought("fresh", ["f:a"], when=now))
    log.append(_thought("old", ["f:b"], when=now - timedelta(days=60)))
    cands = {c["path_ids"][0]: c for c in log.impulse_candidates(5, now=now, half_life_days=7)}
    assert cands["f:a"]["score"] > 0.9
    assert cands["f:b"]["score"] < 0.01   # 60 дней при полупериоде 7 — почти ноль


def test_impulse_carries_current_fact_texts(tmp_path):
    log = ThoughtLog(str(tmp_path / "thoughts.jsonl"))
    log.append(_thought("t1", ["f:a"]))
    cands = log.impulse_candidates(5, describe=lambda fid: "Нел использует memory_think")
    assert cands[0]["path_texts"] == ["Нел использует memory_think"]
    assert "Текст: Нел использует memory_think" in cands[0]["body"]


def test_memory_liveness_follows_retraction(tmp_path):
    mem = TriplexMemory(str(tmp_path / "t"), encoder=HashEncoder(256))
    text = "Кот лежит на коврике."

    def extractor(_t):
        return {"entities": [], "facts": [
            {"s": "кот", "r": "лежит_на", "o": "коврик", "evidence": "Кот лежит на коврике", "conf": 1.0}]}

    out = mem.ingest(text, extractor=extractor)
    fid = next(f["fact_id"] for f in out["facts"] if f["status"] == "ok")
    assert mem.fact_is_live(fid) is True
    mem.retract(fid)
    assert mem.fact_is_live(fid) is False
    assert "коврик" in mem.fact_text(fid) or mem.fact_text(fid) == fid


# ---------- навыки: уроки, пересмотр, виток ----------

_BODY_A = "# Проверка связей\n\n1. Найти факт по id.\n2. Сверить с журналом."
_BODY_B = "# Проверка связей v2\n\n1. Сначала убедиться, что факт жив.\n2. Затем сверить связь."


def _ledger(tmp_path):
    return SkillLedger(str(tmp_path), "u1", workspace=None,
                       cfg={"min_runs": 3, "min_rate": 0.8, "min_strong": 1.0})


def _impulse(body=_BODY_A):
    return {"title": "Проверка связей", "trigger": "проверить связи сущностей после диагностики",
            "kind": "skill_candidate", "body": body, "thought_ids": ["t1", "t2"],
            "open_questions": []}


def _activate(led, name):
    for _ in range(3):
        led.signal(name, True, "user")
    assert led.promote(name)["status"] == "promoted"


def test_failure_records_a_lesson(tmp_path):
    led = _ledger(tmp_path)
    name = led.observe(_impulse())["name"]
    led.signal(name, False, "user", "шаг 2 не проверяет жив ли факт")
    rec = led._load()[name]
    assert rec.lessons == ["шаг 2 не проверяет жив ли факт"]


def test_revision_is_gated_on_new_runs_only(tmp_path):
    led = _ledger(tmp_path)
    name = led.observe(_impulse())["name"]
    _activate(led, name)
    assert led.revise(name, _BODY_B, reason="добавить проверку жизни факта")["status"] == "revision_pending"
    # без новых применений новая версия не продвигается, активная не меняется
    assert led.promote_pending(name)["status"] == "waiting"
    assert led._load()[name].body == _BODY_A


def test_revision_promoted_after_successes_on_new_version(tmp_path):
    led = _ledger(tmp_path)
    name = led.observe(_impulse())["name"]
    _activate(led, name)
    led.revise(name, _BODY_B)
    for _ in range(3):
        led.signal(name, True, "user")
    res = led.promote_pending(name)
    assert res["status"] == "promoted_revision"
    rec = led._load()[name]
    assert rec.version == 2
    assert rec.body == _BODY_B
    assert rec.pending is None


def test_bad_revision_is_not_promoted(tmp_path):
    led = _ledger(tmp_path)
    name = led.observe(_impulse())["name"]
    _activate(led, name)
    led.revise(name, _BODY_B)
    for _ in range(3):
        led.signal(name, False, "user", "не работает")
    res = led.promote_pending(name)
    assert res["status"] == "waiting"
    rec = led._load()[name]
    assert rec.body == _BODY_A and rec.version == 1
    assert "не работает" in rec.lessons


def test_revision_rejects_too_short_body(tmp_path):
    led = _ledger(tmp_path)
    name = led.observe(_impulse())["name"]
    assert led.revise(name, "коротко")["status"] == "rejected"


def test_cycle_observes_only_skill_candidates_and_reports(tmp_path):
    led = _ledger(tmp_path)
    note = dict(_impulse(), kind="note", title="Заметка")
    report = led.cycle([_impulse(), note])
    assert len(report["observed"]) == 1
    assert set(report) >= {"observed", "promoted", "revisions", "waiting", "demoted"}


def test_cycle_promotes_candidate_that_passes_gates(tmp_path):
    led = _ledger(tmp_path)
    name = led.observe(_impulse())["name"]
    for _ in range(3):
        led.signal(name, True, "user")
    report = led.cycle([])
    assert name in report["promoted"]
    assert led._load()[name].state == "active"


def test_thought_log_stats_counts_feedback_and_retrieval(tmp_path):
    log = ThoughtLog(str(tmp_path / "thoughts.jsonl"))
    empty = log.stats()
    assert empty["total"] == 0 and empty["acceptance_rate"] is None
    assert empty["retrieval_success"] is None

    log.append(ThoughtState(thought_id="a", query="q", goal="g", path=["f1"],
                            paths=[{"ids": ["f1"], "score": 1.0}], status="ok"))
    # Старый формат feedback(fact_ids, valence) пишет outcome="ok" и общую валентность:
    # stats восстанавливает по ней accepted.
    log.event("a", "feedback", outcome="ok", overall_valence=1.0, verdicts=[])
    log.append(ThoughtState(thought_id="b", query="q", goal="g", path=[], paths=[],
                            status="empty"))
    log.event("b", "feedback", outcome="rejected", overall_valence=-1.0, verdicts=[])
    log.append(ThoughtState(thought_id="c", query="q", goal="g", path=["f2"], paths=[],
                            status="ok"))

    stats = log.stats()
    assert stats["total"] == 3
    assert stats["with_paths"] == 2
    assert stats["path_rate"] == 0.6667
    assert stats["retrieval_success"] == 0.6667
    assert stats["rated"] == 2 and stats["unrated"] == 1
    assert stats["accepted"] == 1 and stats["rejected"] == 1
    assert stats["acceptance_rate"] == 0.5
    assert stats["by_status"] == {"accepted": 1, "rejected": 1, "unrated": 1}
    assert stats["open_questions"] == 0 and stats["conflicts"] == 0
