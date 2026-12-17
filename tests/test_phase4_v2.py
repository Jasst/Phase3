# -*- coding: utf-8 -*-
"""Phase4+ (P0+P1): цель в seeds, многопутевая мысль, журнал мыслей, verdict'ы."""
import json

from pulsenet.triplex import HashEncoder, TriplexMemory, activation
from pulsenet.triplex.memory import THOUGHT_HALF_LIFE_SEC, _now
from pulsenet.triplex.thoughts import ThoughtLog, plan_budget, split_goal


def _memory(tmp_path):
    mem = TriplexMemory(str(tmp_path / "t"), encoder=HashEncoder(256))
    doc = mem.ingest("Алиса работает в Lab. Lab находится в Москве. "
                     "Алиса пьёт чай. Чай пьют утром.", session_id="s")
    src = {"doc_id": doc["doc_id"], "span": [0, 10]}
    ids = {}
    for s, r, o in [("Алиса", "работает в", "Lab"), ("Lab", "находится в", "Москва"),
                    ("Алиса", "пьёт", "чай"), ("чай", "пьют в", "утро")]:
        res = mem.assert_triple(s, r, o, source=src)
        ids[res["text"]] = res["fact_id"]
    return mem, ids, doc["doc_id"]


def test_goal_decomposition_and_budget_are_deterministic():
    assert split_goal("") == []
    assert split_goal("коврик") == ["коврик"]
    assert split_goal("чтобы понять X и проверить Y") == ["чтобы понять X", "проверить Y"]

    a = plan_budget(40, "чтобы понять X и проверить Y", 8, 3)
    b = plan_budget(40, "чтобы понять X и проверить Y", 8, 3)
    assert a == b
    assert a["steps"] == 4 and a["beam"] == 3 and len(a["subgoals"]) == 2
    small = plan_budget(4, "", 8, 3)
    assert small["fanout"] == 3 and small["beam"] == 1 and small["steps"] == 3
    assert plan_budget(1000, "и", 50, 8)["top_k"] <= 50


def test_goal_changes_which_fact_leads_the_thought(tmp_path):
    mem, ids, _ = _memory(tmp_path)
    work = mem.think("Алиса", goal="где работает Алиса", steps=2, scope="t:work")
    drink = mem.think("Алиса", goal="что пьёт Алиса", steps=2, scope="t:drink")

    assert work["status"] == drink["status"] == "ok"
    assert work["path"][-1]["fact_id"] == ids["Алиса работает в Lab"], work["path"]
    assert drink["path"][-1]["fact_id"] == ids["Алиса пьёт чай"], drink["path"]
    # разные цели дают разные альтернативные продолжения
    assert [p["ids"] for p in work["paths"]] != [p["ids"] for p in drink["paths"]]


def test_thought_has_multiple_paths_and_alternatives(tmp_path):
    mem, _, _ = _memory(tmp_path)
    th = mem.think("Алиса", goal="понять работу и проверить чай", steps=2, scope="t:multi")

    assert len(th["paths"]) >= 2
    assert len(th["alternatives"]) >= 1
    assert [p["fact_id"] for p in th["path"]] == th["paths"][0]["ids"]  # старый контракт не сломан
    unique = {tuple(p["ids"]) for p in th["paths"]}
    assert len(unique) == len(th["paths"])
    row = mem.thoughts.get(th["thought_id"])
    assert row["subgoals"] and row["paths"] and row["thought_id"] == th["thought_id"]


def test_graph_exposes_phase4_paths_without_breaking_legacy(tmp_path):
    mem, ids, _ = _memory(tmp_path)
    th = mem.think("Алиса", goal="понять работу и проверить чай", steps=2, scope="web:ui")
    g = mem.graph(max_edges=50, scope="web:ui")
    t = g["thought"]

    # Legacy-контракт графа: path — список id, как и до Phase4+.
    assert t["thought_id"] == th["thought_id"]
    assert t["path"] == [line["fact_id"] for line in th["path"]]
    assert t["paths"] and t["paths"][0]["ids"] == t["path"]
    assert t["subgoals"] == th["subgoals"]
    assert t["open_fact_ids"] == [] and t["conflicts"] == []

    # Текстовые open_questions проецируются в id только из показанных рёбер.
    stored = mem._thoughts["web:ui"]["thought"]
    stored["open_questions"] = ["Алиса работает в Lab"]
    stored["conflicts"] = [{"s": "Алиса", "r": "работает в",
                            "fact_ids": [ids["Алиса работает в Lab"]]}]
    g2 = mem.graph(max_edges=50, scope="web:ui")["thought"]
    assert g2["open_fact_ids"] == [ids["Алиса работает в Lab"]]
    assert g2["conflicts"][0]["fact_ids"] == [ids["Алиса работает в Lab"]]

    # Старый след без полей Phase4+ тоже читается.
    for key in ("paths", "subgoals", "alternatives", "open_questions", "conflicts"):
        stored.pop(key, None)
    legacy = mem.graph(max_edges=50, scope="web:ui")["thought"]
    assert legacy["path"] == t["path"]
    assert legacy["paths"][0]["ids"] == legacy["path"]
    assert legacy["subgoals"] == [] and legacy["conflicts"] == []
    assert legacy["open_fact_ids"] == [] and legacy["open_questions"] == []


def test_thought_log_survives_restart_and_filters_by_scope_and_goal(tmp_path):
    mem, _, _ = _memory(tmp_path)
    th = mem.think("Алиса", goal="где работает Алиса", scope="mcp:alice")
    tid = th["thought_id"]

    restored = TriplexMemory(str(tmp_path / "t"), encoder=HashEncoder(256))
    assert restored.thoughts.get(tid)["goal"] == "где работает Алиса"
    assert restored.thoughts.recent(5, scope="mcp:bob") == []
    mine = restored.thoughts.recent(5, scope="mcp:alice")
    assert [r["thought_id"] for r in mine] == [tid]
    assert restored.thoughts.recent(5, goal="работает", scope="mcp:alice")
    assert restored.stats()["thoughts_logged"] >= 1
    assert restored.journal.check_invariants() == []


def test_structured_feedback_uses_any_path_and_records_outcome(tmp_path):
    mem, ids, doc_id = _memory(tmp_path)
    th = mem.think("Алиса", goal="понять работу и проверить чай", steps=2, scope="mcp:alice")
    tid = th["thought_id"]
    # берём звено из альтернативного пути — раньше такие id отвергались
    alt_fid = next(fid for p in th["alternatives"] for fid in p["ids"]
                   if fid != th["paths"][0]["ids"][0])
    before = mem.journal.facts[alt_fid].access_count
    mem.feedback([alt_fid], 0.5, thought_id=tid, scope="mcp:alice")
    boosted = mem.journal.facts[alt_fid].boost
    assert boosted > 0

    out = mem.feedback(
        verdicts=[{"fact_id": alt_fid, "valence": -0.5, "reason": "wrong_relation"}],
        overall_valence=-0.5, outcome="partial", thought_id=tid, scope="mcp:alice")

    assert out["status"] == "ok" and out["verdicts"][0]["fact_id"] == alt_fid
    assert mem.journal.facts[alt_fid].access_count == before          # I10
    assert mem.journal.facts[alt_fid].boost < boosted   # журнал не уходит ниже нуля (I10 не тронут)
    assert any(r.get("penalty") for r in mem.relations.values())      # prior relations
    row = mem.thoughts.get(tid)
    assert row["outcome"]["status"] == "partial"
    assert row["events"][-1]["kind"] == "feedback"

    restored = TriplexMemory(str(tmp_path / "t"), encoder=HashEncoder(256))
    assert any(r.get("penalty") for r in restored.relations.values())
    assert restored.journal.check_invariants() == []


def test_verdicts_reject_foreign_fact_and_bad_reason(tmp_path):
    mem, _, _ = _memory(tmp_path)
    th = mem.think("Алиса", goal="коврик", scope="mcp:alice")
    foreign = mem.journal.assert_fact("ёж", "спит", "нора",
                                      source={"doc_id": "d:1", "span": [0, 1]}).fact_id

    bad = mem.feedback(verdicts=[{"fact_id": foreign, "valence": 1, "reason": "good"}],
                       thought_id=th["thought_id"], scope="mcp:alice")
    assert bad["status"] == "rejected"
    assert mem.journal.facts[foreign].boost == 0.0

    unknown = mem.feedback(verdicts=[{"fact_id": th["path"][0]["fact_id"],
                                      "valence": 1, "reason": "магия"}],
                           thought_id=th["thought_id"], scope="mcp:alice")
    assert unknown["status"] == "rejected"


def test_thought_log_compacts_without_losing_last_thought(tmp_path, monkeypatch):
    log = ThoughtLog(str(tmp_path / "thoughts.jsonl"))
    monkeypatch.setattr(ThoughtLog, "MAX_ROWS", 3)
    for i in range(6):
        log.append(type("S", (), {
            "thought_id": f"t{i}", "scope": "", "parent_thought_id": None, "query": "q",
            "goal": "g", "subgoals": [], "mode": "recall", "status": "ok",
            "activation": {}, "parents": {}, "path": [], "paths": [], "alternatives": [],
            "open_questions": [], "conflicts": [], "steps": [], "outcome": {},
            "created_at": "2026-01-01T00:00:00+00:00", "updated_at": "2026-01-01T00:00:00+00:00",
            "to_log_record": lambda self: {
                "thought_id": self.thought_id, "scope": self.scope, "query": self.query,
                "goal": self.goal, "subgoals": [], "paths": [], "path_ids": [],
                "outcome": {}, "created_at": self.created_at, "updated_at": self.updated_at,
            },
        })())
    assert len(log) <= 3
    assert log.get("t5") is not None
    reopened = ThoughtLog(str(tmp_path / "thoughts.jsonl"))
    assert reopened.get("t5") is not None
    assert json.loads((tmp_path / "thoughts.jsonl").read_text(encoding="utf-8").splitlines()[-1])["thought_id"] == "t5"


def test_feedback_after_trace_decay_uses_journal_snapshot(tmp_path, monkeypatch):
    """Явный thought_id после угасания следа раньше ошибочно отвергался."""
    mem, ids, _ = _memory(tmp_path)
    clock = [1000.0]
    monkeypatch.setattr("pulsenet.triplex.memory.time.monotonic", lambda: clock[0])
    th = mem.think("Алиса", goal="где работает Алиса", steps=2, scope="mcp:alice")
    fid = ids["Алиса работает в Lab"]
    tid = th["thought_id"]

    clock[0] += THOUGHT_HALF_LIFE_SEC * 4          # живой след гарантированно угас
    assert mem.graph(20, scope="mcp:alice")["thought"] is None
    out = mem.feedback([fid], 0.5, thought_id=tid, scope="mcp:alice")

    assert out["status"] == "ok", out
    assert mem.journal.facts[fid].boost > 0
    assert mem.thoughts.get(tid)["outcome"]["status"] == "ok"
    # Явный id после угасания работает и из другого scope — как и живой след.
    assert mem.feedback([fid], -0.2, thought_id=tid, scope="mcp:other")["status"] == "ok"
    # Журнал мыслей — долгоживущий артефакт, в отличие от активационного следа.
    restored = TriplexMemory(str(tmp_path / "t"), encoder=HashEncoder(256))
    assert restored.thoughts.get(tid)["thought_id"] == tid


def test_verify_stream_survives_multiple_subgoals_and_is_reported(tmp_path):
    mem, _, _ = _memory(tmp_path)
    th = mem.think("Алиса", goal="понять работу и проверить чай", steps=2, scope="mcp:multi")

    kinds = [s["kind"] for s in th["streams"]]
    assert "verify" in kinds                       # раньше при двух подцелях его не было
    assert len(kinds) >= 3 and all(s["seed_count"] > 0 for s in th["streams"])
    assert [s["id"] for s in th["stream_steps"]] == [s["id"] for s in th["streams"]]
    assert any(s["steps"] for s in th["stream_steps"])
    assert mem.thoughts.get(th["thought_id"])["streams"]  # след доступен в triplex_reflect


def test_budget_pruned_facts_become_open_questions(tmp_path):
    mem, ids, _ = _memory(tmp_path)
    live = mem.journal.query()
    by_id = {f.fact_id: f for f in live}
    qv = mem.encoder.embed_query(["Алиса"])[0]
    th = activation.run(mem, list(by_id), live, by_id, qv, [qv], _now(), "Алиса",
                        steps=1, top_k=1, fanout=1, beam=1)

    assert th.activation and len(th.activation) == 1
    assert th.open_questions                       # отсечённое бюджетом звено не потерялось
    assert any(mem._fact_text(by_id[fid]) in th.open_questions for fid in ids.values())


def test_open_question_fact_requires_source_and_confidence(tmp_path):
    """Шум из шареной памяти не становится открытым вопросом."""
    from dataclasses import replace
    from pulsenet.triplex.activation import _open_question_fact

    mem, ids, _ = _memory(tmp_path)
    fact = mem.journal.facts[ids["Алиса работает в Lab"]]
    assert _open_question_fact(fact, 0.7) is fact
    assert _open_question_fact(replace(fact, source={}), 0.7) is None
    assert _open_question_fact(replace(fact, source={"doc_id": ""}), 0.7) is None
    assert _open_question_fact(replace(fact, confidence=0.69), 0.7) is None
    assert _open_question_fact(replace(fact, retracted=True), 0.7) is None


def test_recall_filters_unrelated_open_questions_and_respects_limit(tmp_path):
    mem, _, doc_id = _memory(tmp_path)
    src = {"doc_id": doc_id, "span": [0, 10]}
    mem.assert_triple("Алиса", "знает", "секрет", source=src, confidence=0.5)
    mem.assert_triple("Оральный Секс", "способ_увидеть", "мужчина беззащитным", source=src)

    out = mem.recall("Алиса", activate=True, goal="работа",
                     open_questions_limit=5, min_confidence=0.7)
    questions = out["thought"]["open_questions"]
    assert len(questions) <= 5
    assert len(questions) == len({q.lower() for q in questions})
    assert all("Оральный" not in q and "секрет" not in q for q in questions)

    zero = mem.recall("Алиса", activate=True, goal="работа", open_questions_limit=0)
    assert zero["thought"]["open_questions"] == []
    assert mem.thoughts.get(zero["thought"]["thought_id"])["open_questions"] == []


def test_impulses_distill_only_confirmed_paths_and_respect_scope(tmp_path):
    """Автономные мысли: повтор принятого пути становится кандидатом в скилл."""
    mem, ids, _ = _memory(tmp_path)
    fid = ids["Алиса работает в Lab"]
    for _ in range(2):
        th = mem.think("Алиса", goal="где работает Алиса", steps=2, scope="mcp:alice")
        mem.feedback([fid], 0.6, thought_id=th["thought_id"], scope="mcp:alice", outcome="accepted")
    bad = mem.think("Алиса", goal="где работает Алиса", steps=2, scope="mcp:alice")
    mem.feedback([fid], -0.6, thought_id=bad["thought_id"], scope="mcp:alice", outcome="rejected")

    rows = mem.thoughts.impulse_candidates(scope="mcp:alice")
    assert rows and rows[0]["kind"] == "skill_candidate"
    assert rows[0]["count"] == 2 and rows[0]["score"] >= 1.4
    assert fid in rows[0]["path_ids"] and len(rows[0]["thought_ids"]) == 2
    assert bad["thought_id"] not in rows[0]["thought_ids"]
    assert "Цель:" in rows[0]["body"] and "Источник:" in rows[0]["body"]
    assert mem.thoughts.impulse_candidates(scope="mcp:bob") == []
    # Одиночный неподтверждённый импульс — заметка, не правило.
    single = mem.think("Алиса", goal="что пьёт Алиса", steps=2, scope="mcp:alice")
    note = next(r for r in mem.thoughts.impulse_candidates(scope="mcp:alice")
                if r["trigger"] == "что пьёт Алиса")
    assert note["kind"] == "note" and note["count"] == 1

    # Тот же дистиллят доступен чатовому агенту локальным инструментом.
    from pulsenet.tools import ChatTools
    ct = ChatTools(lambda q, k: {}, lambda text: {}, web=False, memory=mem)
    assert "memory_impulses" in ct.available(web=False, memory=True)
    out = ct.run("memory_impulses", {"limit": 5})
    assert out.ok and "skill_candidate" in out.text and "источник:" in out.text


def test_memory_impulses_reads_remote_journal_in_mcp_mode():
    """Боевой конфиг PULSENET_MEMORY=mcp: RemoteMemory не имеет .thoughts."""
    from pulsenet.mcp_client import RemoteMemory
    from pulsenet.tools import ChatTools

    calls = []

    class FakeClient:
        def call(self, name, args):
            calls.append((name, dict(args)))
            return {"user": "owner", "count": 1, "candidates": [{
                "kind": "skill_candidate", "title": "Импульс: проверить сервер", "count": 2,
                "open_questions": ["где источник?"], "thought_ids": ["t1", "t2"]}]}

    ct = ChatTools(lambda q, k: {}, lambda text: {}, web=False, memory=RemoteMemory(FakeClient()))
    assert "memory_impulses" in ct.available(web=False, memory=True)
    out = ct.run("memory_impulses", {"limit": 3, "min_count": 2})
    assert out.ok and "skill_candidate" in out.text and "источник: t1, t2" in out.text
    assert calls == [("triplex_impulses", {"limit": 3, "min_count": 2})]


def test_single_fact_orchestrated_thought_is_not_empty(tmp_path):
    """Regression: one evidence fact should still produce a usable thought path."""
    mem = TriplexMemory(str(tmp_path / "t"), encoder=HashEncoder(256))
    doc = mem.ingest("Alice works at Lab.", session_id="s")
    src = {"doc_id": doc["doc_id"], "span": [0, 5]}
    res = mem.assert_triple("Alice", "works at", "Lab", source=src)
    fid = res["fact_id"]

    th = mem.think("Alice", goal="where does Alice work", steps=2, scope="mcp:one")
    assert th["status"] == "ok"
    assert th["path_length"] == 1
    assert [p["fact_id"] for p in th["path"]] == [fid]
    assert th["paths"] and th["paths"][0]["ids"] == [fid]
    assert th["facts"] and th["facts"][0]["fact_id"] == fid
    assert th["activation"].get(fid, 0) > 0
    # feedback contract should still work for a one-fact path
    out = mem.feedback([fid], 0.5, thought_id=th["thought_id"], scope="mcp:one")
    assert out["status"] == "ok"
