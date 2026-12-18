# -*- coding: utf-8 -*-
"""Быстрые проверки улучшений качества памяти (без модели и сети)."""
from pulsenet.selfdev.episodes import Episode, EpisodeStore
from pulsenet.triplex.encoder import HashEncoder
from pulsenet.triplex.memory import TriplexMemory
from pulsenet.triplex.noise import relation_gate_reason


def test_relation_gate_rejects_clauses_and_allows_predicates():
    assert relation_gate_reason("использует") == ""
    assert relation_gate_reason("часть_от") == ""
    assert relation_gate_reason(
        "проверяет журнал мыслей пользователя только после каждого нового ответа модели"
    ) == "relation_too_long"
    assert relation_gate_reason("работает когда есть доступ") == "relation_clause"
    assert relation_gate_reason("") == "empty_relation"


def test_assert_triple_rejects_clause_relation(tmp_path):
    mem = TriplexMemory(str(tmp_path / "t"), encoder=HashEncoder(256))
    out = mem.assert_triple("Нел", "проверяет журнал когда приходит ответ", "журнал",
                            source={"doc_id": "d:test", "span": [0, 1]})
    assert out["status"] == "rejected_gate"
    assert out["reason"] in ("relation_too_long", "relation_clause")
    assert mem.list_facts() == []


def test_recall_filters_low_confidence_and_can_disable(tmp_path):
    mem = TriplexMemory(str(tmp_path / "t"), encoder=HashEncoder(256))
    out = mem.assert_triple("Нел", "использует", "Python",
                            source={"doc_id": "d:test", "span": [0, 1]}, confidence=0.9)
    fact = mem.journal.facts[out["fact_id"]]
    fact.confidence = 0.2
    assert not mem.recall("Нел Python")["facts"]
    assert mem.recall("Нел Python", min_fact_confidence=0)["facts"]


def test_health_reports_clause_relations_and_low_confidence(tmp_path):
    mem = TriplexMemory(str(tmp_path / "t"), encoder=HashEncoder(256))
    out = mem.assert_triple("Нел", "использует", "Python",
                            source={"doc_id": "d:test", "span": [0, 1]}, confidence=0.9)
    fact = mem.journal.facts[out["fact_id"]]
    fact.r = "использует когда пишет код"          # имитация старой фразы-отношения
    fact.confidence = 0.2
    h = mem.health()
    assert h["facts"]["low_confidence"] == 1
    assert h["relations"]["clause_like"] == 1
    assert h["suggestions"]


def test_episode_search_finds_similar_past_task(tmp_path):
    store = EpisodeStore(str(tmp_path), "u1")
    store.append(Episode(uid="u1", task="починить запуск MCP сервера", outcome="unknown"))
    store.append(Episode(uid="u1", task="написать стих про кота", outcome="unknown"))
    found = store.search("MCP сервер не запускается", limit=3)
    assert found
    assert "MCP" in found[0]["task"]
