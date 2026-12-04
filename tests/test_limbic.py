# -*- coding: utf-8 -*-
"""Лимбический слой: реакция, затухание, фокус, ассоциации, тон голоса."""
import pytest

from pulsenet.triplex import HashEncoder, TriplexMemory
from pulsenet.triplex import focus as F
from pulsenet.triplex.limbic import LimbicState, LimbicStore
from pulsenet.triplex.voice import build_prompt, gather_evidence, speak


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


# ---------- реакция и затухание ----------

def test_positive_user_message_raises_valence_and_question_raises_curiosity():
    st = LimbicState(clock=Clock())
    base = st.current()
    st.observe_user("спасибо, отлично!")
    assert st.current().valence > base.valence
    st.observe_user("почему это не работает? как исправить?")
    assert st.current().curiosity > base.curiosity


def test_exclamations_raise_arousal_and_bounds_hold():
    st = LimbicState(clock=Clock())
    for _ in range(50):
        st.observe_user("супер!!! отлично!!! круто!!!")
    a = st.current()
    assert -1.0 <= a.valence <= 1.0 and 0.0 <= a.arousal <= 1.0


def test_decay_returns_toward_baseline_with_half_life():
    clk = Clock()
    st = LimbicState(half_life_min=30, clock=clk)
    st.observe_user("спасибо спасибо спасибо")
    peak = st.current().valence
    clk.t += 30 * 60                       # ровно один полупериод
    later = st.current().valence
    base = 0.1
    assert abs((later - base) - (peak - base) / 2) < 1e-6


def test_outcomes_move_certainty_and_curiosity():
    st = LimbicState(clock=Clock())
    c0 = st.current().certainty
    st.observe_outcome("rejected")
    assert st.current().certainty < c0
    k0 = st.current().curiosity
    st.observe_outcome("gap")
    assert st.current().curiosity > k0


def test_tone_follows_state_without_touching_facts():
    st = LimbicState(clock=Clock())
    for _ in range(5):
        st.observe_outcome("rejected")
    t = st.tone()
    assert t["style"] == "осторожно" and t["hedge"] is True
    st2 = LimbicState(clock=Clock())
    for _ in range(5):
        st2.observe_outcome("gap")
    assert st2.tone()["ask_question"] is True


def test_store_roundtrip_and_uid_guard(tmp_path):
    store = LimbicStore(str(tmp_path), clock=Clock())
    store.for_uid("u1").observe_user("спасибо")
    store.save("u1")
    fresh = LimbicStore(str(tmp_path), clock=Clock())
    assert fresh.for_uid("u1").current().valence == pytest.approx(
        store.for_uid("u1").current().valence, abs=1e-6)
    with pytest.raises(ValueError):
        store.for_uid("../evil")


# ---------- фокус ----------

def test_focus_suppresses_overlapping_rival_and_keeps_disjoint_alternative():
    items = [
        {"id": "A", "kind": "thought", "ids": ["f1", "f2"], "score": 3.0, "confidence": 0.9, "freshness": 1.0},
        {"id": "A-copy", "kind": "impulse", "ids": ["f1", "f2"], "score": 2.9, "confidence": 0.9, "freshness": 1.0},
        {"id": "B", "kind": "impulse", "ids": ["f9"], "score": 1.0, "confidence": 0.9, "freshness": 1.0},
    ]
    narrow = F.select(items, breadth=0.0)
    assert narrow["winner"] == "A" and narrow["breadth"] == 1
    wide = F.select(items, breadth=1.0)
    ids = [row["id"] for row in wide["focus"]]
    assert ids[0] == "A"
    assert "B" in ids and "A-copy" not in ids           # дубль подавлен, альтернатива осталась
    assert any(r["id"] == "A-copy" for r in wide["rivals"])   # дубль отмечен как соперник


def test_focus_handles_empty_input():
    out = F.select([], breadth=0.5)
    assert out == {"winner": None, "focus": [], "rivals": [], "breadth": 0}


def test_items_from_thought_and_impulses():
    thought = {"thought_id": "t1", "query": "где работает Алиса",
               "path": [{"fact_id": "f1"}, {"fact_id": "f2"}],
               "activation": {"f1": 0.4, "f2": 0.3}}
    impulses = [{"title": "связь", "path_ids": ["f1", "f2"], "score": 2.0, "freshness": 1.0}]
    items = F.items_from(thought, impulses)
    assert [i["kind"] for i in items] == ["thought", "impulse"]
    assert items[0]["ids"] == ["f1", "f2"]


# ---------- ассоциации в графе ----------

def test_associations_are_neighbours_of_focus_facts(tmp_path):
    mem = TriplexMemory(str(tmp_path / "t"), encoder=HashEncoder(256))
    text = "Алиса работает в Lab. Lab находится в Москве."

    def extractor(_t):
        return {"entities": [], "facts": [
            {"s": "Алиса", "r": "работает в", "o": "Lab", "evidence": "Алиса работает в Lab", "conf": 1.0},
            {"s": "Lab", "r": "находится в", "o": "Москве", "evidence": "Lab находится в Москве", "conf": 1.0},
        ]}

    out = mem.ingest(text, extractor=extractor)
    fids = [f["fact_id"] for f in out["facts"] if f["status"] == "ok"]
    assoc = mem.associations([fids[0]], limit=5)
    assert [a["fact_id"] for a in assoc] == [fids[1]]
    assert assoc[0]["weight"] > 0


# ---------- голос: тон и ассоциации не обходят доказательства ----------

def _fact(fid, text, doc="d1"):
    return {"fact_id": fid, "text": text, "relation": "работает в", "activation": 0.3,
            "confidence": 0.9, "source": {"doc_id": doc, "span": [0, 10]}}


def test_prompt_carries_tone_and_associations_as_context_only():
    thought = {"thought_id": "t", "query": "Алиса", "goal": "", "path": [], "paths": [{"ids": ["f:a"]}],
               "facts": [], "open_questions": [], "conflicts": []}
    ev = [{"fact_id": "f:a", "text": "Алиса работает в Lab", "relation": "", "activation": 0.3,
           "confidence": 0.9, "doc_id": "d1", "span": [0, 5], "in_path": True}]
    prompt = build_prompt("Алиса", "", thought, ev, [], tone={"style": "осторожно", "hedge": True,
                                                              "ask_question": True, "brevity": "обычно"},
                          associations=[{"fact_id": "f:b", "text": "Lab в Москве"}])
    assert "осторожно" in prompt and "f:b" in prompt
    assert "только с их fact_id" in prompt


def test_speak_still_rejects_citations_outside_evidence():
    thought = {"thought_id": "t", "query": "Алиса", "goal": "",
               "path": [_fact("f:a", "Алиса работает в Lab"), _fact("f:b", "Lab в Москве", doc="d2")],
               "paths": [{"ids": ["f:a", "f:b"]}], "facts": [], "open_questions": [], "conflicts": []}
    import json
    bad = json.dumps({
        "lead": "Алиса работает в Lab.",
        "claims": [{"text": "Алиса работает в Lab", "fact_ids": ["f:fake"]}],
        "caveats": [], "open_question": "", "confidence": 0.9}, ensure_ascii=False)
    out = speak(thought, llm_call=lambda _p: bad, query="Алиса",
                tone={"style": "уверенно"}, associations=[{"fact_id": "f:c", "text": "x"}])
    assert out["mode"] == "template"                     # LLM с выдуманной ссылкой отвергнут
    assert out["tone"]["style"] == "уверенно"
    assert out["associations"][0]["fact_id"] == "f:c"


def test_anchor_matches_inflected_forms_but_not_unrelated_words():
    from pulsenet.triplex.voice import _anchored
    ev = [{"text": "Алиса работает в Lab"}]
    assert _anchored("где работает Алисы", "", ev)            # падеж не ломает связь
    assert not _anchored("погода в Токио", "", ev)              # чужая тема — не говорим
    assert _anchored("", "", ev)                                # пустой вопрос не блокируем
