# -*- coding: utf-8 -*-
"""Голос графа: гейт готовности и проверка цитат."""
import json

from pulsenet.triplex.voice import (build_prompt, gather_evidence, readiness, speak, template_narrative,
                                    to_speech_text, verify)


def _fact(fid, text, doc="d1", conf=0.9):
    item = {"fact_id": fid, "text": text, "relation": "работает в",
            "activation": 0.3, "confidence": conf}
    if doc:
        item["source"] = {"doc_id": doc, "span": [0, 10]}
    return item


def _thought(*facts, query="Алиса", goal="где работает"):
    return {
        "thought_id": "th1", "query": query, "goal": goal,
        "path": list(facts),
        "paths": [{"ids": [f["fact_id"] for f in facts]}],
        "facts": [], "open_questions": [], "conflicts": [],
    }


def test_evidence_drops_dead_unsourced_and_weak():
    th = _thought(_fact("f:live", "Алиса работает в Lab"),
                  _fact("f:dead", "Старый факт"),
                  _fact("f:src", "Без источника", doc=""),
                  _fact("f:weak", "Слабый факт", conf=0.2))
    ev, dropped = gather_evidence(th, is_live=lambda fid: fid != "f:dead")
    assert [e["fact_id"] for e in ev] == ["f:live"]
    assert dropped["dead"] == 1 and dropped["no_source"] == 1 and dropped["weak"] == 1


def test_readiness_needs_two_sourced_links():
    one = _thought(_fact("f:a", "Алиса работает в Lab"))
    ev, _ = gather_evidence(one)
    assert not readiness(one, ev)["ready"]
    two = _thought(_fact("f:a", "Алиса работает в Lab"),
                   _fact("f:b", "Lab в Москве", doc="d2"))
    ev, _ = gather_evidence(two)
    check = readiness(two, ev)
    assert check["ready"] and check["sources_count"] == 2
    assert readiness(two, ev, min_confirmed=1)["reason"]


def test_llm_citations_are_checked_and_scrubbed():
    th = _thought(_fact("f:a", "Алиса работает в Lab"),
                  _fact("f:b", "Lab в Москве", doc="d2"))
    ev, _ = gather_evidence(th)
    draft = json.dumps({
        "lead": "По данным памяти Алиса работает в Lab.",
        "claims": [
            {"text": "Алиса работает в Lab", "fact_ids": ["f:a"]},
            {"text": "Lab находится в Париже", "fact_ids": ["f:bogus"]},
            {"text": "Lab в Москве", "fact_ids": ["f:b"]},
            {"text": "Lab находится в Париже", "fact_ids": ["f:b"]},
        ],
        "caveats": [], "open_question": "", "confidence": 0.9,
    })
    out = verify(draft, ev)
    assert out is not None and out["mode"] == "llm"
    assert len(out["claims"]) == 2
    assert {c["fact_ids"][0] for c in out["claims"]} == {"f:a", "f:b"}
    assert "Париж" not in json.dumps(out, ensure_ascii=False)


def test_bad_llm_output_falls_back_to_template():
    th = _thought(_fact("f:a", "Алиса работает в Lab"),
                  _fact("f:b", "Lab в Москве", doc="d2"))
    out = speak(th, llm_call=lambda _p: "извините, не понял", query="Алиса")
    assert out["status"] == "template" and out["mode"] == "template"
    assert out["warning"] == "invalid_json_or_citations"
    assert out["text"] and out["fact_ids"] == ["f:a", "f:b"]


def test_speech_text_is_clean_and_conflict_is_hedged():
    th = _thought(_fact("f:a", "Алиса работает в Lab"),
                  _fact("f:b", "Lab в Москве", doc="d2"))
    th["conflicts"] = ["два активных объекта"]
    narrative = template_narrative(th, gather_evidence(th)[0])
    assert any("противореч" in c.lower() for c in narrative["caveats"])
    text = to_speech_text(narrative)
    assert "[f:" not in text and "`**" not in text


def test_insufficient_thought_is_not_spoken():
    out = speak(_thought(_fact("f:a", "Алиса работает в Lab")), query="Алиса")
    assert out["status"] == "insufficient" and out["text"] == ""


# ---------- аффект в голосе ----------

def test_prompt_carries_affect_warmth():
    th = _thought(_fact("f:a", "Алиса работает в Lab"), _fact("f:b", "Lab в Москве", doc="d2"))
    ev, _ = gather_evidence(th)
    warm = build_prompt("Алиса", "", th, ev, tone={"warmth": 0.9})
    cold = build_prompt("Алиса", "", th, ev, tone={"warmth": 0.1})
    assert "интонация дружелюбно" in warm
    assert "интонация суховато" in cold
    assert "факты не меняются" in warm


def test_template_reflects_limbic_tone():
    th = _thought(_fact("f:a", "Алиса работает в Lab"),
                  _fact("f:b", "Lab в Москве", doc="d2"),
                  _fact("f:c", "Lab в центре", doc="d3"))
    ev, _ = gather_evidence(th)
    warm = template_narrative(th, ev, tone={"warmth": 0.9})
    cold = template_narrative(th, ev, tone={"warmth": 0.1, "hedge": True, "brevity": "кратко"})
    assert "можно сказать" in warm["lead"]
    assert "зафиксировано" in cold["lead"]
    assert len(cold["claims"]) == 2 and len(warm["claims"]) == 3
    assert any("предварительный" in c.lower() for c in cold["caveats"])
    assert not any("предварительный" in c.lower() for c in warm["caveats"])


def test_speak_passes_tone_to_template():
    th = _thought(_fact("f:a", "Алиса работает в Lab"), _fact("f:b", "Lab в Москве", doc="d2"))
    out = speak(th, query="Алиса", tone={"warmth": 0.9, "style": "уверенно"})
    assert out["status"] == "template"
    assert "можно сказать" in out["text"]
    assert out["tone"]["style"] == "уверенно"
