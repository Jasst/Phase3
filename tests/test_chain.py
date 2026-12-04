# -*- coding: utf-8 -*-
"""Интерактивная цепочка мысли: шаг, уточнение, продолжение."""
import json
import os

import pytest

from pulsenet.app import App

from pulsenet.triplex.chain import (ChainState, ChainStore, advance, candidates,
                                     build_prompt, parse_decision)


def _fact(fid, text, conf=0.9, doc="d1"):
    return {"fact_id": fid, "text": text, "relation": "работает в",
            "confidence": conf, "activation": 0.4,
            "source": {"doc_id": doc, "span": [0, 10]}}


def _thought(*facts):
    return {"thought_id": "th1", "query": "где работает Алиса", "goal": "",
            "path": list(facts), "paths": [{"ids": [f["fact_id"] for f in facts]}],
            "facts": [], "open_questions": [], "conflicts": []}


def _state():
    return ChainState(query="где работает Алиса", uid="u1", updated=1.0)


def _decision(**kw):
    data = {"fact_id": "", "link": "", "step": "", "question": "", "done": False}
    data.update(kw)
    return json.dumps(data, ensure_ascii=False)


# ---------- кандидаты ----------

def test_candidates_are_sourced_and_unvisited():
    th = _thought(_fact("f:a", "Алиса работает в Lab"),
                  _fact("f:b", "Lab в Москве", doc="d2"),
                  _fact("f:weak", "Слабый факт", conf=0.2))
    rows = candidates(th, [])
    assert [r["fact_id"] for r in rows] == ["f:a", "f:b"]
    assert [r["fact_id"] for r in candidates(th, ["f:a"])] == ["f:b"]


# ---------- шаг ----------

def test_first_step_uses_template_without_llm():
    state = _state()
    out = advance(state, _thought(_fact("f:a", "Алиса работает в Lab"),
                                  _fact("f:b", "Lab в Москве", doc="d2")))
    assert out["status"] == "open" and out["turn"] == 1
    assert out["fact_ids"] == ["f:a"]
    assert "Алиса работает в Lab" in out["text"] and "[f:a]" in out["text"]
    speech = out["speech"]
    assert "[f:" not in speech


def test_llm_chooses_next_link_and_step_is_cited():
    state = _state()
    out = advance(state, _thought(_fact("f:a", "Алиса работает в Lab"),
                                  _fact("f:b", "Lab в Москве", doc="d2")),
                  llm_call=lambda _p: _decision(fact_id="f:b", link="из этого следует",
                                                step="Из этого следует: Lab в Москве"))
    assert out["fact_ids"] == ["f:b"]
    assert "из этого следует" in out["text"].lower()
    assert state.visited == ["f:b"] and state.steps[0]["fact_id"] == "f:b"


def test_question_makes_chain_wait_for_user():
    state = _state()
    out = advance(state, _thought(_fact("f:a", "Алиса работает в Lab"),
                                  _fact("f:b", "Lab в Москве", doc="d2")),
                  llm_call=lambda _p: _decision(fact_id="f:a", step="Алиса работает в Lab",
                                                question="А где именно в Москве?"))
    assert out["status"] == "awaiting" and out["question"] == "А где именно в Москве?"
    assert state.asked and state.steps[0]["question"]


def test_bad_llm_choice_falls_back_to_first_candidate():
    state = _state()
    out = advance(state, _thought(_fact("f:a", "Алиса работает в Lab"),
                                  _fact("f:b", "Lab в Москве", doc="d2")),
                  llm_call=lambda _p: _decision(fact_id="f:bogus", step="Всё выдумано"))
    assert out["fact_ids"] == ["f:a"]


def test_off_topic_step_is_replaced_by_template():
    state = _state()
    out = advance(state, _thought(_fact("f:a", "Алиса работает в Lab"),
                                  _fact("f:b", "Lab в Москве", doc="d2")),
                  llm_call=lambda _p: _decision(fact_id="f:a", step="Алиса живёт в Париже"))
    assert "Париж" not in out["text"] and "Алиса работает в Lab" in out["text"]


def test_done_and_step_limit_close_chain():
    th = _thought(_fact("f:a", "Алиса работает в Lab"), _fact("f:b", "Lab в Москве", doc="d2"))
    state = _state()
    advance(state, th, llm_call=lambda _p: _decision(fact_id="f:a", done=True))
    assert state.status == "done"
    assert advance(state, th)["status"] == "done"

    state2 = _state()
    advance(state2, th, max_steps=2)
    advance(state2, th, max_steps=2)
    assert state2.status == "done"


def test_no_candidates_stops_chain():
    state = _state()
    out = advance(state, _thought())
    assert out["status"] == "stuck" and not out["speech"]


def test_prompt_shows_history_and_candidates():
    state = _state()
    state.steps = [{"no": 1, "text": "Алиса работает в Lab [f:a]"}]
    prompt = build_prompt(state, candidates(_thought(_fact("f:b", "Lab в Москве")), []),
                          tone={"style": "осторожно", "hedge": True})
    assert "Алиса работает в Lab" in prompt and "[f:b]" in prompt
    assert "осторожно" in prompt and "Оговаривай" in prompt


def test_parse_decision_rejects_unknown_fact():
    rows = candidates(_thought(_fact("f:a", "Алиса работает в Lab")), [])
    parsed = parse_decision(_decision(fact_id="f:evil", step="Что угодно"), rows)
    assert parsed["fact_id"] == ""


# ---------- хранение ----------

def test_store_roundtrip_and_uid_guard(tmp_path):
    store = ChainStore(str(tmp_path), clock=lambda: 1.0)
    state = _state()
    state.steps = [{"no": 1, "text": "Шаг"}]
    store.put(state)
    store.save("u1")
    fresh = ChainStore(str(tmp_path), clock=lambda: 1.0)
    loaded = fresh.for_uid("u1")
    assert loaded.query == state.query and loaded.steps == state.steps
    with pytest.raises(ValueError):
        fresh.for_uid("../evil")


# ---------- сквозной путь через приложение ----------

def _app(tmp_path):
    env = {"LLM_BACKEND": "lmstudio", "TRIPLEX_EXTRACT": "0", "TRIPLEX_MEMORY": "1",
           "PULSENET_VOICE_LLM": "0", "PULSENET_LIMBIC": "1"}
    return App(env, data_dir=str(tmp_path))


def _seed(app):
    def extractor(_t):
        return {"entities": [], "facts": [
            {"s": "Алиса", "r": "работает в", "o": "Lab", "evidence": "Алиса работает в Lab", "conf": 1.0},
            {"s": "Lab", "r": "находится в", "o": "Москве", "evidence": "Lab находится в Москве", "conf": 1.0},
        ]}
    app.memory.ingest("Алиса работает в Lab. Lab находится в Москве.", extractor=extractor)


def test_app_starts_and_continues_chain(tmp_path):
    app = _app(tmp_path)
    _seed(app)
    out = app.chain_start("Алиса", goal="где работает", uid="u1")
    assert out["status"] in {"open", "awaiting", "done"}
    assert out["steps"] and out["fact_ids"]
    assert out["segments"] and out["tone"]["style"]
    assert os.path.isfile(os.path.join(app.workspace.root, "chains", "u1.json"))
    nxt = app.chain_next("u1", reply="а где именно в Москве?")
    assert nxt["turn"] == 2 and nxt["steps"]
    assert app.chain_status("u1")["steps"]


def test_chain_llm_passes_extra_body_to_disable_reasoning(tmp_path, monkeypatch):
    import pulsenet.app as app_module

    app = _app(tmp_path)
    app.env["LMSTUDIO_MODEL"] = "local"
    captured = {}

    def fake_caller(_url, _model, **kwargs):
        captured.update(kwargs)
        return lambda _prompt: "{}"

    monkeypatch.setattr(app_module, "openai_chat_caller", fake_caller)
    app.env["PULSENET_CHAIN_LLM"] = "1"
    assert callable(app._chain_llm(""))
    assert captured.get("extra_body")
    assert captured.get("timeout") == 120.0


def test_app_chain_can_be_disabled(tmp_path):
    app = _app(tmp_path)
    app.env["PULSENET_CHAIN"] = "0"
    out = app.chain_start("Алиса", uid="u2")
    assert out["status"] == "disabled" and out["text"] == ""
