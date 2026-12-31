# -*- coding: utf-8 -*-
"""Ядро ТРИПЛЕКСИИ (M1–M4): документы, индексы, экстракция, A1–A5, retrieval, decay, перезапуск."""
import json
import urllib.error

import pytest

from pulsenet.triplex import (ExtractionError, HashEncoder, TriplexMemory,
                              make_extractor, parse_extraction)
from pulsenet.triplex.index import LSHIndex, VectorIndex, rrf

T0 = "2026-01-01T00:00:00+00:00"
T1 = "2026-02-01T00:00:00+00:00"
T2 = "2026-03-01T00:00:00+00:00"


def scripted(payload_by_text):
    """Экстрактор, который «отвечает» заранее заданным JSON для каждого текста (без модели)."""
    def llm(prompt):
        text = prompt.split("Текст:\n", 1)[1]
        return json.dumps(payload_by_text[text], ensure_ascii=False)
    return make_extractor(llm)


@pytest.fixture()
def mem(tmp_path):
    return TriplexMemory(str(tmp_path / "triplex"), encoder=HashEncoder(256))


# ---------- экстракция: валидация (M2) ----------

def test_evidence_must_be_literal_substring():
    text = "Кот лежит на коврике."
    good = json.dumps({"facts": [{"s": "кот", "r": "лежит_на", "o": "коврик",
                                  "evidence": "лежит на коврике", "conf": 0.9}]})
    bad = json.dumps({"facts": [{"s": "кот", "r": "любит", "o": "рыба",
                                 "evidence": "кот любит рыбу", "conf": 0.9}]})
    assert len(parse_extraction(good, text)["facts"]) == 1
    assert parse_extraction(bad, text)["facts"] == []        # выдумка отброшена (I1)


def test_fenced_json_and_clamped_confidence_are_accepted():
    text = "Маша любит кота."
    raw = '```json\n{"facts":[{"s":"Маша","r":"любит","o":"кота","evidence":"Маша любит кота","conf":7}]}\n```'
    f = parse_extraction(raw, text)["facts"][0]
    assert f["conf"] == 1.0


def test_relation_is_normalized_and_long_relation_dropped():
    """Отношение приводится к snake_case; целая фраза вместо связи не пишется в граф."""
    text = "Кот лежит на коврике."
    raw = json.dumps({"facts": [
        {"s": "кот", "r": " Лежит на ", "o": "коврике",
         "evidence": "Кот лежит на коврике", "conf": 0.9},
        {"s": "кот", "r": "a_b_c_d_e_f_g_h_i", "o": "коврике",
         "evidence": "Кот лежит на коврике", "conf": 0.9},
    ]}, ensure_ascii=False)
    out = parse_extraction(raw, text)
    assert out["facts"][0]["r"] == "лежит_на"
    assert [d["reason"] for d in out["dropped"]] == ["bad_relation"]


def test_garbage_raises_extraction_error_and_extractor_retries_once():
    calls = []

    def llm(prompt):
        calls.append(1)
        return "не json"
    with pytest.raises(ExtractionError):
        make_extractor(llm)("текст")
    assert len(calls) == 2


def test_empty_llm_answer_gives_actionable_extraction_error(monkeypatch):
    import pulsenet.triplex.extract as extract_mod

    class Resp:
        def read(self):
            return b'{"choices":[{"message":{"content":null}}]}'

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(extract_mod.urllib.request, "urlopen", lambda *a, **k: Resp())
    with pytest.raises(ExtractionError, match="TRIPLEX_LLM_MODEL"):
        extract_mod.openai_chat_caller("http://llm/v1", "vlm-model")("промпт")


def test_json_from_reasoning_content_is_recovered(monkeypatch):
    """Даже при выключенном thinking модель может положить JSON в reasoning_content."""
    import pulsenet.triplex.extract as extract_mod

    payload = json.dumps({"facts": [{"s": "кот", "r": "лежит_на", "o": "коврик",
                                     "evidence": "кот лежит на коврике", "conf": 0.9}]},
                         ensure_ascii=False)

    class Resp:
        def read(self):
            return json.dumps({"choices": [{"message": {
                "content": None, "reasoning_content": "размышляю... " + payload + " всё"}}]}).encode("utf-8")

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(extract_mod.urllib.request, "urlopen", lambda *a, **k: Resp())
    got = extract_mod.openai_chat_caller("http://llm/v1", "vlm-model")("промпт")
    assert json.loads(got)["facts"][0]["s"] == "кот"


def test_empty_reasoning_is_mentioned_in_error(monkeypatch):
    import pulsenet.triplex.extract as extract_mod

    class Resp:
        def read(self):
            return b'{"choices":[{"message":{"content":null,"reasoning_content":"' + b"x" * 30 + b'"}}]}'

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(extract_mod.urllib.request, "urlopen", lambda *a, **k: Resp())
    with pytest.raises(ExtractionError, match=r"reasoning_content: 30 симв\."):
        extract_mod.openai_chat_caller("http://llm/v1", "vlm-model")("промпт")


def test_extra_body_400_fallback_is_logged(caplog, monkeypatch):
    """Откат без extra_body включает reasoning — это должно быть видно в логах."""
    import pulsenet.triplex.extract as extract_mod

    class Resp:
        def read(self):
            return b'{"choices":[{"message":{"content":"{}"}}]}'

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    seen = []

    def urlopen(req, **kwargs):
        body = json.loads(req.data.decode("utf-8"))
        seen.append(body)
        if "think" not in body:
            return Resp()
        raise urllib.error.HTTPError(req.full_url, 400, "bad field", {}, None)

    monkeypatch.setattr(extract_mod.urllib.request, "urlopen", urlopen)
    with caplog.at_level("WARNING", logger="pulsenet.extract"):
        assert extract_mod.openai_chat_caller("http://llm/v1", "m",
                                              extra_body={"think": False})("промпт") == "{}"
    assert len(seen) == 2 and "think" not in seen[1]
    assert any("повторяем без подавления reasoning" in r.message for r in caplog.records)


def test_response_format_400_falls_back_without_dropping_think(caplog, monkeypatch):
    """Если сервер не знает response_format, снимаем только его, а не всё extra_body."""
    import pulsenet.triplex.extract as extract_mod

    class Resp:
        def read(self):
            return b'{"choices":[{"message":{"content":"{}"}}]}'

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    seen = []

    def urlopen(req, **kwargs):
        body = json.loads(req.data.decode("utf-8"))
        seen.append(body)
        if "response_format" in body:
            raise urllib.error.HTTPError(req.full_url, 400, "bad field", {}, None)
        return Resp()

    monkeypatch.setattr(extract_mod.urllib.request, "urlopen", urlopen)
    with caplog.at_level("WARNING", logger="pulsenet.extract"):
        out = extract_mod.openai_chat_caller(
            "http://llm/v1", "m", extra_body={"think": False},
            response_format={"type": "json_object"})("промпт")
    assert out == "{}"
    assert "response_format" not in seen[-1] and seen[-1]["think"] is False
    assert any("response_format" in r.message for r in caplog.records)


def test_retry_prompt_explicitly_bans_reasoning():
    prompts = []

    def llm(prompt):
        prompts.append(prompt)
        if len(prompts) == 1:
            return "не json"
        return json.dumps({"facts": []})

    make_extractor(llm)("текст")
    assert len(prompts) == 2
    assert "thinking/reasoning" in prompts[1] and "в content" in prompts[1]


# ---------- write path ----------

def test_ingest_stores_fact_with_valid_provenance(mem):
    text = "Кот лежит на коврике. Погода хорошая."
    mem.extractor = scripted({text: {
        "entities": [{"name": "кот", "type": "animal"}, {"name": "коврик", "type": "object"}],
        "facts": [{"s": "кот", "r": "лежит_на", "o": "коврик",
                   "evidence": "Кот лежит на коврике", "conf": 0.9}]}})
    out = mem.ingest(text, recorded_at=T0)
    assert out["status"] == "ok"
    f = out["facts"][0]
    assert f["status"] == "ok" and f["confidence"] == pytest.approx(0.9 * 0.8)
    fact = mem.journal.facts[f["fact_id"]]
    assert text[fact.source["span"][0]:fact.source["span"][1]] == "Кот лежит на коврике"   # I1
    assert mem.journal.check_invariants() == []


def test_extraction_failure_keeps_document_and_falls_back_to_rag(mem):
    def boom(text):
        raise ExtractionError("модель вернула мусор")
    mem.extractor = boom
    out = mem.ingest("Кот лежит на коврике.", recorded_at=T0)
    assert out["status"] == "extraction_failed" and out["facts"] == []   # I8
    assert out["retryable"] is True and "triplex_assert" in out["hint"]
    assert out["doc_id"] in mem.docs.docs
    assert len(mem.docs.docs) == 1
    r = mem.recall("где кот")
    assert r["status"] == "rag_fallback" and r["facts"] == []
    assert r["chunks"] and "коврик" in r["chunks"][0]["text"]            # RAG отвечает непустым


def test_no_extractor_still_keeps_document(mem):
    out = mem.ingest("Просто текст.", recorded_at=T0)
    assert out["status"] == "no_extractor" and len(mem.docs.docs) == 1


def test_ingest_extract_false_skips_llm_but_keeps_document(mem):
    called = []

    def boom(text):
        called.append(text)
        raise AssertionError("экстрактор не должен вызываться при extract=False")

    mem.extractor = boom
    out = mem.ingest("Текст для ручного triplex_assert.", extract=False, recorded_at=T0)
    assert out["status"] == "ok" and out["extraction_skipped"] is True
    assert out["facts"] == [] and out["doc_id"] in mem.docs.docs and called == []


def test_functional_relation_supersedes_across_documents(mem):
    mem.define_relation("лежит_на", functional=True)
    d1, d2 = "Кот лежит на коврике.", "Кот лежит на диване."
    mem.extractor = scripted({
        d1: {"facts": [{"s": "кот", "r": "лежит_на", "o": "коврик", "evidence": "лежит на коврике", "conf": 1}]},
        d2: {"facts": [{"s": "кот", "r": "лежит_на", "o": "диван", "evidence": "лежит на диване", "conf": 1}]},
    })
    mem.ingest(d1, recorded_at=T0)
    mem.ingest(d2, recorded_at=T1)
    now_objs = [f.o for f in mem.journal.query(r="лежит_на", as_of=T2)]
    assert len(now_objs) == 1
    assert mem.entities[now_objs[0]]["canonical"] == "диван"
    assert mem.journal.check_invariants() == []


def test_retroactive_functional_fact_is_conflict_not_silent_overwrite(mem):
    mem.define_relation("лежит_на", functional=True)
    d_late, d_early = "Кот лежит на диване.", "Кот лежит на коврике."
    mem.extractor = scripted({
        d_late: {"facts": [{"s": "кот", "r": "лежит_на", "o": "диван", "evidence": "лежит на диване", "conf": 1}]},
        d_early: {"facts": [{"s": "кот", "r": "лежит_на", "o": "коврик", "evidence": "лежит на коврике", "conf": 1}]},
    })
    mem.ingest(d_late, recorded_at=T1)
    out = mem.ingest(d_early, recorded_at=T0)
    assert out["facts"][0]["status"] == "conflict"
    assert mem.journal.check_invariants() == []


# ---------- A2: entity linking ----------

def test_entities_of_different_types_are_not_merged(mem):
    mem._create_entity("кот", "animal")
    action, eid, _, _ = mem.link_entity("кот", "object")
    assert action == "create"                      # TBD #2 из брифа: animal ≠ object


def test_exact_alias_links_same_type(mem):
    eid = mem._create_entity("кот", "animal")
    action, got, cf, _ = mem.link_entity("Кот", "animal")
    assert action == "link" and got == eid and cf == 1.0


def test_two_strong_candidates_ask_user(mem):
    a = mem._create_entity("кот рыжий", "animal")
    b = mem._create_entity("кот рыжий ", "animal")
    # подмена векторов: оба кандидата сильно близки к запросу
    v = HashEncoder(256).embed(["кот рыжий"])[0]
    mem.entity_index.add(a, v)
    mem.entity_index.add(b, v)
    action, _, _, cands = mem.link_entity("рыжий кот", "animal")
    assert action == "ask" and len(cands) == 2


def test_unrelated_short_name_not_linked_by_strong_cosine(mem, monkeypatch):
    """Боевой прогон: bge-m3 даёт cos 0.86 между «Ёлка» и «2026» — не должен линковать."""
    eid = mem._create_entity("2026", "other")
    monkeypatch.setattr(mem.entity_index, "topk", lambda v, k: [(eid, 0.93)])
    action, got, _, _ = mem.link_entity("Ёлка", "other")
    assert action == "create" and got is None


def test_unrelated_phrase_not_linked_by_mid_cosine(mem, monkeypatch):
    eid = mem._create_entity("pulsenet-unified", "other")
    monkeypatch.setattr(mem.entity_index, "topk", lambda v, k: [(eid, 0.72)])
    action, got, _, _ = mem.link_entity("факт только с источником doc_id и span")
    assert action == "create" and got is None


def test_mid_cosine_needs_more_than_one_shared_token(mem, monkeypatch):
    eid = mem._create_entity("экстракция фактов Phase3", "other")
    monkeypatch.setattr(mem.entity_index, "topk", lambda v, k: [(eid, 0.72)])
    action, got, _, _ = mem.link_entity("Проект Phase3")
    assert action == "create" and got is None


def test_different_model_version_not_linked_even_at_strong_cosine(mem, monkeypatch):
    eid = mem._create_entity("google/gemma-4-26b-a4b-qat возвращает пустой content", "other")
    monkeypatch.setattr(mem.entity_index, "topk", lambda v, k: [(eid, 0.93)])
    action, got, _, _ = mem.link_entity("google/gemma-4-e4b")
    assert action == "create" and got is None


def test_phrase_with_short_entity_not_linked_by_mid_cosine(mem, monkeypatch):
    """Фраза упоминает triplex_check, но не является этой сущностью (conf не должен падать)."""
    eid = mem._create_entity("triplex_check", "other")
    monkeypatch.setattr(mem.entity_index, "topk", lambda v, k: [(eid, 0.72)])
    phrase = "работу whoami, triplex_search, triplex_think, triplex_feedback и triplex_check"
    action, got, cf, _ = mem.link_entity(phrase)
    assert action == "create" and got is None and cf == 1.0


def test_new_entity_not_linked_when_heads_and_qualifiers_differ(mem, monkeypatch):
    """Боевой случай: «Экран Creality K1 SE» ≠ «камера Creality K1 (пайплайн)»."""
    eid = mem._create_entity("камера Creality K1 (пайплайн)", "other")
    monkeypatch.setattr(mem.entity_index, "topk", lambda v, k: [(eid, 0.78)])
    action, got, cf, _ = mem.link_entity("Экран Creality K1 SE")
    assert action == "create" and got is None and cf == 1.0


def test_shared_head_subset_still_links_at_mid_cosine(mem, monkeypatch):
    eid = mem._create_entity("Алиса Селезнёва", "other")
    monkeypatch.setattr(mem.entity_index, "topk", lambda v, k: [(eid, 0.78)])
    action, got, cf, _ = mem.link_entity("Алиса")
    assert action == "link" and got == eid and cf == 0.7


def test_overlong_object_reports_field_limit_and_length(mem):
    out = mem.assert_triple("Проект", "включает", "о" * 150,
                            source={"doc_id": "d:test", "span": [0, 1]}, confidence=0.9)
    assert out["status"] == "rejected_gate" and out["reason"] == "overlong_object"
    assert out["field"] == "o" and out["limit"] == 100 and out["got"] == 150
    assert "100" in out["message"]


def test_assert_triple_keeps_confidence_for_phrase_not_linked_to_substring(mem, monkeypatch):
    eid = mem._create_entity("triplex_check", "other")
    phrase = "работу whoami, triplex_search, triplex_think, triplex_feedback и triplex_check"
    phrase_vec = mem.encoder.embed([phrase])[0].tolist()

    def fake_topk(vec, k):
        return [(eid, 0.72)] if vec.tolist() == phrase_vec else []

    monkeypatch.setattr(mem.entity_index, "topk", fake_topk)
    out = mem.assert_triple("Боевая проверка", "подтвердила", phrase,
                            source={"doc_id": "d:test", "span": [0, 10]}, confidence=0.9)
    assert out["status"] == "ok"
    assert out["confidence"] == pytest.approx(0.9)
    fact = mem.journal.facts[out["fact_id"]]
    assert mem.entities[fact.o]["canonical"] == phrase
    assert mem.journal.check_invariants() == []


# ---------- A3: relations ----------

def test_relation_alias_and_proposal(mem):
    mem.define_relation("лежит_на", aliases=["лежит на"], functional=True)
    assert mem.normalize_relation("лежит на") == ("лежит_на", "known")
    canon, how = mem.normalize_relation("ужасно любит")
    assert how == "proposed" and canon == "ужасно любит"
    assert mem.relations[canon]["proposed"] is True


def test_negated_relation_is_not_mapped_by_cosine(mem, monkeypatch):
    mem.define_relation("загружает", aliases=["загружает"])
    monkeypatch.setattr(mem.rel_index, "topk", lambda v, k: [("загружает", 0.95)])
    canon, how = mem.normalize_relation("не умеет")
    assert (canon, how) == ("не умеет", "proposed")


def test_positive_relation_not_mapped_to_negation(mem, monkeypatch):
    """Боевой прогон: работает_в превращалось в не_является по косинусу."""
    mem.define_relation("не_является")
    monkeypatch.setattr(mem.rel_index, "topk", lambda v, k: [("не_является", 0.95)])
    assert mem.normalize_relation("работает_в") == ("работает_в", "proposed")


def test_relation_mapping_needs_token_overlap(mem, monkeypatch):
    """сидит_на не должно становиться проведена_на из-за общего «на»."""
    mem.define_relation("проведена_на")
    monkeypatch.setattr(mem.rel_index, "topk", lambda v, k: [("проведена_на", 0.95)])
    assert mem.normalize_relation("сидит_на") == ("сидит_на", "proposed")


# ---------- A5: decay / archive ----------

def test_old_fact_with_finite_tau_is_archived_and_hidden(mem):
    mem.define_relation("видит", tau_days=30)
    text = "Кот видит мышь."
    mem.extractor = scripted({text: {"facts": [{"s": "кот", "r": "видит", "o": "мышь",
                                                "evidence": "видит мышь", "conf": 1}]}})
    mem.ingest(text, recorded_at=T0)
    far = "2026-12-31T00:00:00+00:00"                   # ~360 дней спустя
    assert mem.recall("кот видит мышь", as_of=far)["facts"] == []
    assert len(mem.recall("кот видит мышь", as_of=far, include_archived=True)["facts"]) == 1
    # архив не удаляет запись (≠ delete)
    assert len(mem.journal.facts) == 1


def test_semantic_relation_never_decays(mem):
    mem.define_relation("родился_в", tau_days=None)
    text = "Анна родилась в Казани."
    mem.extractor = scripted({text: {"facts": [{"s": "Анна", "r": "родился_в", "o": "Казани",
                                                "evidence": "родилась в Казани", "conf": 1}]}})
    mem.ingest(text, recorded_at=T0)
    assert mem.recall("Анна", as_of="2030-01-01T00:00:00+00:00")["facts"]


# ---------- read path ----------

def test_multi_hop_reaches_fact_through_shared_entity(mem):
    doc_a = "Маша любит кота."
    doc_b = "Кот лежит на коврике."
    mem.extractor = scripted({
        doc_a: {"facts": [{"s": "Маша", "r": "любит", "o": "кот", "evidence": "Маша любит кота", "conf": 1}]},
        doc_b: {"facts": [{"s": "кот", "r": "лежит_на", "o": "коврик", "evidence": "Кот лежит на коврике", "conf": 1}]},
    })
    mem.ingest(doc_a, recorded_at=T0)
    mem.ingest(doc_b, recorded_at=T0)
    r = mem.recall("Маша", as_of=T1, depth=2)
    texts = [f["text"] for f in r["facts"]]
    assert any("Маша любит" in t for t in texts)
    assert any("лежит_на" in t for t in texts)      # факт про кота достигнут через сущность «кот»


def test_access_counter_updates_only_returned_facts(mem):
    text = "Кот лежит на коврике."
    mem.extractor = scripted({text: {"facts": [{"s": "кот", "r": "лежит_на", "o": "коврик",
                                                "evidence": "лежит на коврике", "conf": 1}]}})
    mem.ingest(text, recorded_at=T0)
    mem.recall("кот коврик", as_of=T1)
    fid = next(iter(mem.journal.facts))
    assert mem.journal.facts[fid].access_count == 1
    assert mem.journal.facts[fid].last_accessed is not None
    assert mem.journal.check_invariants() == []


def test_context_respects_character_budget(mem):
    body = "Кот лежит на коврике. " * 40
    mem.extractor = scripted({body: {"facts": []}})
    mem.ingest(body, recorded_at=T0)
    r = mem.recall("кот", budget_chunks_chars=120)
    assert len(r["context"]) <= 120


def test_restart_rebuilds_indexes_and_gives_same_result(tmp_path):
    root = str(tmp_path / "t")
    text = "Кот лежит на коврике."
    m1 = TriplexMemory(root, encoder=HashEncoder(256), extractor=scripted({text: {"facts": [
        {"s": "кот", "r": "лежит_на", "o": "коврик", "evidence": "лежит на коврике", "conf": 1}]}}))
    m1.ingest(text, recorded_at=T0)
    m2 = TriplexMemory(root, encoder=HashEncoder(256))
    # replay даёт тот же состояние-хеш (I6); чтение меняет состояние по дизайну (I10), поэтому сравниваем до него
    assert m2.journal.state_hash() == m1.journal.state_hash()
    before = [f["text"] for f in m1.recall("кот", as_of=T1)["facts"]]
    after = [f["text"] for f in m2.recall("кот", as_of=T1)["facts"]]
    assert before == after and before


def test_ingest_and_search_end_to_end(tmp_path):
    mem = TriplexMemory(str(tmp_path / "t"), encoder=HashEncoder(256))
    text = "Кот лежит на коврике."
    mem.extractor = scripted({text: {"facts": [{"s": "кот", "r": "лежит_на", "o": "коврик",
                                                "evidence": "лежит на коврике", "conf": 1}]}})
    ing = mem.ingest(text, session_id="s", role="user", recorded_at=T0)
    assert ing["status"] == "ok"
    s = mem.recall("кот", as_of=T1)
    assert s["status"] == "ok" and s["facts"]
    assert mem.stats()["facts_active"] == 1


def test_fact_to_dict_has_stable_keys(tmp_path):
    from pulsenet.triplex import FactJournal
    from pulsenet.triplex.journal import fact_to_dict
    j = FactJournal(str(tmp_path / "j.jsonl"))
    f = j.assert_fact("кот", "любит", "рыба", source={"doc_id": "d:1", "span": [0, 5]},
                      valid_from=T0)
    d = fact_to_dict(f)
    assert {"fact_id", "s", "r", "o", "valid_from", "valid_to", "source", "retracted"} <= set(d)
    assert d["fact_id"] == f.fact_id


# ---------- индексы ----------

def test_lsh_codes_are_deterministic_and_near_vectors_are_close():
    enc = HashEncoder(128)
    a, b, c = enc.embed(["кот лежит на коврике", "кот лежит на коврике.", "квантовая хромодинамика"])
    l1, l2 = LSHIndex(128, bits=512, seed=7), LSHIndex(128, bits=512, seed=7)
    l1.add("a", a)
    l2.add("a", a)
    assert (l1.codes["a"] == l2.codes["a"]).all()              # фикс. seed → воспроизводимо (I6)
    l1.add("b", b)
    l1.add("c", c)
    assert l1.topk(a, 2)[0] == "a" and l1.topk(a, 2)[1] == "b"


def test_vector_index_exact_topk_and_rrf_order():
    vi = VectorIndex(2)
    vi.add("x", __import__("numpy").array([1.0, 0.0]))
    vi.add("y", __import__("numpy").array([0.0, 1.0]))
    assert vi.topk(__import__("numpy").array([1.0, 0.1]), 1)[0][0] == "x"
    assert [k for k, _ in rrf([["a", "b"], ["b", "a"]])] == ["a", "b"]   # равный score → порядок первого появления
    assert rrf([["c"], ["d"]], k=60)[0][0] == "c"


def test_vector_index_allowed_prefilter_preserves_ids_scores_and_order():
    np = __import__("numpy")
    vi = VectorIndex(2)
    for key, vec in {
        "blocked-best": [1.0, 0.0],
        "allowed-high": [0.8, 0.2],
        "allowed-mid": [0.6, 0.4],
        "allowed-low": [0.0, 1.0],
        "blocked-mid": [0.7, 0.3],
    }.items():
        vi.add(key, np.array(vec))

    query = np.array([1.0, 0.0])
    allowed = {"allowed-high", "allowed-mid", "allowed-low"}
    got = vi.topk(query, 3, allowed)

    positions = {key: i for i, key in enumerate(vi.keys)}
    expected_scores = {
        key: float(vi.mat[positions[key]] @ query.astype(np.float32))
        for key in allowed
    }
    assert [key for key, _ in got] == sorted(allowed, key=expected_scores.get, reverse=True)
    for key, score in got:
        assert score == pytest.approx(expected_scores[key])
    assert all(key in allowed for key, _ in got)
    assert vi.topk(query, 3, set()) == []
    assert vi.topk(query, 3, None)[0][0] == "blocked-best"


def test_vector_index_allowed_prefilter_keeps_stable_order_on_ties():
    np = __import__("numpy")
    vi = VectorIndex(2)
    for key in ("a", "b", "c", "d"):
        vi.add(key, np.array([1.0, 0.0]))
    assert [key for key, _ in vi.topk(np.array([1.0, 0.0]), 3, {"d", "a", "c"})] == ["a", "c", "d"]


def test_vector_index_allowed_prefilter_computes_only_allowed_rows():
    np = __import__("numpy")
    vi = VectorIndex(2)
    for i, key in enumerate(("a", "b", "c", "d", "e")):
        vi.add(key, np.array([1.0, float(i)]))
    original = vi._buf[:len(vi.keys)].copy()
    matmul_rows = []

    class RecordingMatrix:
        def __init__(self, array):
            self.array = array

        def __getitem__(self, key):
            return RecordingMatrix(self.array[key])

        def __matmul__(self, other):
            matmul_rows.append(self.array.shape[0])
            return self.array @ other

    vi._buf = RecordingMatrix(original)
    vi.topk(np.array([1.0, 0.0]), 2, {"a", "d"})
    assert matmul_rows == [2]


def test_unrelated_query_gets_no_memory(mem):
    """Регресс: «привет как дела» и «погода» не должны подмешивать факт про адрес."""
    text = "Я живу в Амстердаме."
    mem.extractor = scripted({text: {"facts": [{"s": "Нел", "r": "живёт_в", "o": "Амстердам",
                                                "evidence": "живу в Амстердаме", "conf": 0.9}]}})
    mem.ingest(text, recorded_at=T0)
    for q in ["привет как дела", "погода сегодня"]:
        r = mem.recall(q, as_of=T1)
        assert r["facts"] == [] and r["context"] == ""


def test_speaker_name_is_passed_into_prompt():
    seen = []

    def llm(prompt):
        seen.append(prompt)
        return '{"facts": []}'
    make_extractor(llm, speaker="Нел")("Я устал.")
    assert "Говорящий в тексте — Нел" in seen[0] and "Я устал." in seen[0]


def test_memory_quality_empty_seeded_and_after_retract(tmp_path):
    empty = TriplexMemory(str(tmp_path / "empty"), encoder=HashEncoder(256))
    q0 = empty.quality()
    assert q0["score"] is None and q0["facts_active"] == 0 and q0["suggestions"]

    mem = TriplexMemory(str(tmp_path / "quality"), encoder=HashEncoder(256))
    text = "Алиса работает в Lab. Lab находится в Москве."
    doc = mem.ingest(text)
    doc_id = doc["doc_id"]
    mem.define_relation("работает_в")
    mem.define_relation("находится_в")
    a = mem.assert_triple("Алиса", "работает_в", "Lab",
                          source={"doc_id": doc_id, "span": [0, 20]}, confidence=0.85)
    b = mem.assert_triple("Lab", "находится_в", "Москва",
                          source={"doc_id": doc_id, "span": [21, 44]}, confidence=0.85)
    assert a["status"] == "ok" and b["status"] == "ok"

    q1 = mem.quality()
    assert q1["score"] == 1.0
    assert q1["facts_active"] == 2 and q1["facts_records"] == 2
    assert q1["components"] == {"active_ratio": 1.0, "confidence": 1.0,
                                "relations_clean": 1.0, "ontology": 1.0,
                                "uniqueness": 1.0}
    assert q1["counts"]["near_duplicate_pairs"] == 0

    mem.retract(b["fact_id"])
    q2 = mem.quality()
    assert q2["facts_active"] == 1 and q2["facts_records"] == 2
    assert q2["components"]["active_ratio"] == 0.5
    assert q2["score"] < q1["score"] and q2["score"] is not None
