# -*- coding: utf-8 -*-
"""TriplexMemory — ядро памяти ТРИПЛЕКСИИ: скелет (журнал фактов) + плоть (документы) + индексы.

Write path (бриф §5):  store → chunks → extraction → entity_link (A2) → relation_normalize (A3)
                       → conflict_check (A1, внутри журнала) → assert с provenance;
                       сбой экстракции → только документ (I8).
Read path (бриф §6):   Stage 1 coarse (LSH ∪ float, RRF) → Stage 2 expand (BFS ≤ depth, пути с decay)
                       → Stage 3 rerank → бюджет контекста; пусто → RAG по чанкам (I8).
Decay/archive (§7):    salience(t), архив при salience < 0.1 для отношений с конечным τ.

Отклонения от брифа (явные):
  * индекс точный (flat), HNSW не реализован — эталон для измерения recall;
  * rerank — лексико-косинусная комбинация, не cross-encoder (нет модели);
  * consolidate (LoRA «Сон») здесь не реализован — нужен стек обучения и GGUF-конвертация.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import threading
import time
import uuid
from collections import Counter, deque
from datetime import datetime, timezone
from typing import Callable, Dict, List, Optional, Tuple

from . import activation as activation_layer
from .docstore import DocStore
from .encoder import HashEncoder
from .index import LSHIndex, VectorIndex, rrf
from .journal import ConflictError, Fact, FactJournal
from .noise import (MAX_OBJECT_CHARS, MAX_RELATION_CHARS, MAX_SUBJECT_CHARS,
                    fact_gate_reason, is_noise_entity, noise_reason,  # реэкспорт: совместимо с импортом из memory
                    relation_gate_reason)
from .thoughts import ThoughtLog, ThoughtState, plan_budget, split_goal

LINK_HI = 0.85       # A2: cos ≥ 0.85 → link
LINK_LO = 0.70       # A2: 0.70 ≤ cos < 0.85 → link с conf×0.7
LEX_LINK_MIN = 0.6   # A2: плюс словарное покрытие, иначе бге-подобные эмбеддинги склеивают мусор
REL_COS = 0.80       # A3: cos ≥ 0.80 → map
CONF_PRIOR = 0.8     # калибровка: conf = llm_report × 0.8
THOUGHT_HALF_LIFE_SEC = 15.0   # Phase4: полураспад следа мысли в графе
THOUGHT_CLEAR_BELOW = 0.02     # полная очистка, когда активация угасла
ARCHIVE_THETA = 0.1  # decay: архив при salience < 0.1
DAY = 86400.0
# До этого размера корпуса точный косинус дешевле LSH+RRF и не теряет кандидатов.
EXACT_SEARCH_MAX = 2048

_TOKEN = re.compile(r"\w+", re.UNICODE)
# Лёгкая морфология: срезаем частые русские окончания, не трогая корень.
_RU_ENDINGS = tuple(sorted((
    "ами", "ями", "ого", "его", "ому", "ему", "ыми", "ими", "ей", "ой", "ый", "ий",
    "ая", "яя", "ое", "ее", "ые", "ие", "ов", "ев", "ах", "ях", "ам", "ям", "ом",
    "ем", "ую", "юю", "а", "я", "ы", "и", "е", "у", "ю", "о", "ь",
), key=len, reverse=True))


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _dt(value: str) -> datetime:
    return datetime.fromisoformat(value)


def _tokens(text: str) -> List[str]:
    """Токены для лексического сравнения. Слова обрезаются до 5 символов (грубый стемминг:
    «проект» и «проекте» совпадают, «использует» и «использовать» тоже), короткие служебные
    слова (в, на, и) отбрасываются. Числа и версии (3.12 → 3, 12) не трогаются."""
    out: List[str] = []
    for tok in _TOKEN.findall(text.lower()):
        if tok.isalpha():
            if len(tok) <= 2:
                continue
            out.append(tok[:5])
        else:
            out.append(tok)
    return out


def _lemma(tok: str) -> str:
    """Срезать до двух русских окончаний; короткие и латинские слова не меняются."""
    if len(tok) <= 4 or not tok.isalpha():
        return tok
    for _ in range(2):
        for end in _RU_ENDINGS:
            if tok.endswith(end) and len(tok) - len(end) >= 4:
                tok = tok[:-len(end)]
                break
        else:
            break
    return tok


def _lemmas(text: str) -> set:
    """Нормализованные слова: «проекте» и «проекта» дают один корень."""
    return {_lemma(tok) for tok in _TOKEN.findall(text.lower())
            if not tok.isalpha() or len(tok) > 2}


def _overlap(query: set, text: set) -> float:
    return len(query & text) / max(1, len(query))


def _lex_overlap(a: str, b: str) -> float:
    """Покрытие токенами меньшего имени, но не путать фразу с её коротким токеном.

    Знаменатель `min` сам по себе опасен: «работу …, triplex_check» имеет покрытие 1.0
    относительно сущности «triplex_check» и линкуется к ней по mid-cosine, хотя это
    упоминание сущности внутри фразы, а не то же имя. Если меньший набор — строгое
    подмножество большего и больший более чем вдвое длиннее, считаем, что имён нет.
    Точные алиасы этот путь не трогает — они связываются через `triplex_link`.
    """
    ta, tb = set(_tokens(a)), set(_tokens(b))
    if not ta or not tb:
        return 0.0
    smaller, larger = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
    if len(larger) > 2 * len(smaller) and smaller < larger:
        return 0.0
    return len(ta & tb) / min(len(ta), len(tb))


def _lex_entity_match(name: str, canonical: str) -> bool:
    """Одно ли это имя для авто-связывания сущностей (без явного triplex_link).

    Косинус на коротких именах завышен, поэтому требуем совпадение токенов:
    тот же набор слов (порядок не важен) или строгое вложение с общим первым
    словом («Алиса» → «Алиса Селезнёва»). Разные головы и лишние уникальные
    слова («Экран Creality K1 SE» vs «камера Creality K1») — разные сущности;
    для синонимов есть явный triplex_link.
    """
    ta, tb = _tokens(name), _tokens(canonical)
    sa, sb = set(ta), set(tb)
    if not sa or not sb:
        return False
    if sa == sb:
        return True
    return (sa < sb or sb < sa) and ta[0] == tb[0]


def _gate_details(s_name: str, r_name: str, o_name: str, gate: str) -> dict:
    """Короткая диагностика ворот: какое поле, лимит и сколько символов пришло."""
    fields = {
        "overlong_subject": ("s", MAX_SUBJECT_CHARS, s_name),
        "overlong_object": ("o", MAX_OBJECT_CHARS, o_name),
        "relation_too_long": ("r", MAX_RELATION_CHARS, r_name),
    }
    if gate not in fields:
        return {}
    field, limit, value = fields[gate]
    got = len(" ".join(str(value or "").lower().split()))
    return {"field": field, "limit": limit, "got": got}


def _question_relevant(text: str, query: str, goal: str = "") -> bool:
    """Открытый вопрос обязан пересекаться с запросом или целью — иначе это шум."""
    qtok = set(_tokens(query))
    gtok = set(_tokens(goal))
    ttok = set(_tokens(text))
    if not ttok:
        return False
    if not qtok and not gtok:
        return True
    return bool(ttok & qtok) or bool(ttok & gtok)


def _same_version(a: str, b: str) -> bool:
    """Имена с разными версиями/моделями (gemma-4-e4b vs gemma-4-26b) не склеиваются."""
    va = {t for t in _tokens(a) if any(ch.isdigit() for ch in t)}
    vb = {t for t in _tokens(b) if any(ch.isdigit() for ch in t)}
    return not va or not vb or va == vb


def _entity_id(canonical: str, etype: str) -> str:
    return "e:" + hashlib.sha1(f"{canonical.lower()}|{etype}".encode("utf-8")).hexdigest()[:12]


class TriplexMemory:
    def __init__(self, root: str, encoder=None,
                 extractor: Optional[Callable[[str], Dict[str, List[dict]]]] = None,
                 chunk_chars: int = 400, lsh_bits: int = 512, min_cos: float = 0.35):
        self.root = root
        # Порог релевантности: без него в промпт попадает память на любой запрос («привет», «погода»).
        # Калибруется под эмбеддер: для хеш-эмбеддера ≈0.35, для bge-m3 подберите на своих данных.
        self.min_cos = min_cos
        os.makedirs(root, exist_ok=True)
        self.encoder = encoder or HashEncoder()
        self.extractor = extractor
        self.dim = self.encoder.dim
        self._lock = threading.RLock()

        self.docs = DocStore(os.path.join(root, "docs.jsonl"), chunk_chars=chunk_chars)
        self.journal = FactJournal(os.path.join(root, "journal.jsonl"))
        self._meta_path = os.path.join(root, "meta.jsonl")
        # Phase4+: журнал мыслей и оценочные штрафы от структурированной обратной связи.
        # Штрафы живут в meta.jsonl и поэтому переживают перезапуск вместе с boost.
        self.thoughts = ThoughtLog(os.path.join(root, "thoughts.jsonl"))
        self._source_penalty: Dict[str, float] = {}
        self._disputed: set = set()

        self.entities: Dict[str, dict] = {}       # entity_id -> {canonical, type, aliases}
        self._alias_to_entity: Dict[str, str] = {}
        self.relations: Dict[str, dict] = {}      # canonical -> {aliases, functional, tau_days, proposed}
        self._rel_alias: Dict[str, str] = {}

        self.chunk_index = VectorIndex(self.dim)
        self.chunk_lsh = LSHIndex(self.dim, bits=lsh_bits)
        self.fact_index = VectorIndex(self.dim)
        self.fact_lsh = LSHIndex(self.dim, bits=lsh_bits)
        self.entity_index = VectorIndex(self.dim)
        self.rel_index = VectorIndex(self.dim)

        self._load_meta()
        self._chunk_by_id: Dict[str, object] = {c.chunk_id: c for c in self.docs.all_chunks()}
        self._adj_cache: Optional[Tuple[frozenset, Dict[str, List[Fact]]]] = None
        # Phase4: след мысли хранится по ключу (агент/сессия), а не одной переменной на всю память.
        self._thoughts: Dict[str, dict] = {}
        self._rebuild_indexes()

    # ---------- метаданные: сущности и отношения ----------

    def _load_meta(self) -> None:
        if not os.path.exists(self._meta_path):
            return
        with open(self._meta_path, encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                rec = json.loads(line)
                self._apply_meta(rec)

    def _apply_meta(self, rec: dict) -> None:
        if rec["op"] == "entity":
            self.entities[rec["entity_id"]] = {"canonical": rec["canonical"], "type": rec["type"],
                                               "aliases": list(rec.get("aliases", []))}
            for a in [rec["canonical"]] + rec.get("aliases", []):
                self._alias_to_entity.setdefault(a.lower(), rec["entity_id"])
        elif rec["op"] == "alias":                 # merge_alias: новое написание той же сущности
            ent = self.entities[rec["entity_id"]]
            if rec["alias"] not in ent["aliases"]:
                ent["aliases"].append(rec["alias"])
            self._alias_to_entity.setdefault(rec["alias"].lower(), rec["entity_id"])
        elif rec["op"] == "entity_noise":          # чистка старого графа: узел больше не связывается
            ent = self.entities.get(rec["entity_id"])
            if ent is not None:
                ent["noisy"] = True
                for a in [ent["canonical"]] + list(ent.get("aliases", [])):
                    if self._alias_to_entity.get(a.lower()) == rec["entity_id"]:
                        self._alias_to_entity.pop(a.lower(), None)
        elif rec["op"] == "relation":
            canon = rec["canonical"]
            old = self.relations.get(canon, {})
            self.relations[canon] = {"aliases": list(rec.get("aliases", [])),
                                     "functional": bool(rec.get("functional", False)),
                                     "tau_days": rec.get("tau_days"),
                                     "proposed": bool(rec.get("proposed", False)),
                                     "penalty": float(old.get("penalty") or rec.get("penalty") or 0.0)}
            for a in [canon] + self.relations[canon]["aliases"]:
                self._rel_alias[a.lower()] = canon
        elif rec["op"] == "relation_penalty":
            name = rec["relation"]
            rel = self.relations.setdefault(name, {"aliases": [], "functional": False,
                                                   "tau_days": None, "proposed": True})
            rel["penalty"] = max(0.0, min(0.6, float(rec.get("value") or 0.0)))
        elif rec["op"] == "source_penalty":
            self._source_penalty[str(rec["doc_id"])] = max(0.0, min(0.6, float(rec.get("value") or 0.0)))
        elif rec["op"] == "disputed":
            self._disputed.add(str(rec["fact_id"]))
        else:
            raise ValueError(f"неизвестная meta-операция {rec['op']!r}")

    def _write_meta(self, rec: dict) -> None:
        with open(self._meta_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False, sort_keys=True) + "\n")
            f.flush()
            os.fsync(f.fileno())
        self._apply_meta(rec)

    def _rebuild_indexes(self) -> None:
        chunks = list(self.docs.all_chunks())
        if chunks:
            vecs = self.encoder.embed([c.text for c in chunks])
            for c, v in zip(chunks, vecs):
                self.chunk_index.add(c.chunk_id, v)
                self.chunk_lsh.add(c.chunk_id, v)
        if self.entities:
            names = list(self.entities)
            vecs = self.encoder.embed([self.entities[e]["canonical"] for e in names])
            for e, v in zip(names, vecs):
                self.entity_index.add(e, v)
        if self.relations:
            names = list(self.relations)
            vecs = self.encoder.embed(names)
            for r, v in zip(names, vecs):
                self.rel_index.add(r, v)
        facts = list(self.journal.facts.values())
        if facts:
            vecs = self.encoder.embed([self._fact_embed_text(f) for f in facts])
            for f, v in zip(facts, vecs):
                self.fact_index.add(f.fact_id, v)
                self.fact_lsh.add(f.fact_id, v)

    # ---------- онтология ----------

    def define_relation(self, canonical: str, aliases=(), functional: bool = False,
                        tau_days: Optional[float] = None) -> dict:
        """Явно описать отношение: синонимы, cardinality (functional) и τ decay."""
        if not canonical.strip():
            raise ValueError("пустое отношение")
        if tau_days is not None and tau_days <= 0:
            raise ValueError("tau_days должен быть положительным или None")
        with self._lock:
            rec = {"op": "relation", "canonical": canonical, "aliases": list(aliases),
                   "functional": bool(functional), "tau_days": tau_days, "proposed": False}
            self._write_meta(rec)
            if canonical not in self.rel_index.pos:
                self.rel_index.add(canonical, self.encoder.embed([canonical])[0])
            return dict(self.relations[canonical], canonical=canonical)

    def normalize_relation(self, r: str) -> Tuple[str, str]:
        """A3: alias → онтология; иначе cos ≥ 0.8 → map (max-cos); иначе propose (review)."""
        with self._lock:
            key = r.strip().lower()
            if key in self._rel_alias:
                return self._rel_alias[key], "known"
            # Отрицание меняет смысл в обе стороны: «не умеет» нельзя приравнять к
            # «загружает», а «работает_в» — к существующему «не_является». Боевой прогон
            # показал именно такую инверсию. Косинусный маппинг дополнительно требует
            # словарного покрытия, иначе «сидит_на» превращается в «проведена_на».
            negation = ("не ", "не_", "без ")
            if self.rel_index.keys and not key.startswith(negation):
                vec = self.encoder.embed([r.strip()])[0]
                for canonical, cos in self.rel_index.topk(vec, 8):
                    if cos < REL_COS or canonical.startswith(negation):
                        continue
                    if _lex_overlap(r, canonical) >= LEX_LINK_MIN:
                        return canonical, "mapped"
            canon = r.strip()
            self._write_meta({"op": "relation", "canonical": canon, "aliases": [],
                              "functional": False, "tau_days": None, "proposed": True})
            self.rel_index.add(canon, self.encoder.embed([canon])[0])
            return canon, "proposed"

    # ---------- сущности: A2 ----------

    @staticmethod
    def _type_compat(a: Optional[str], b: Optional[str]) -> bool:
        return a is None or b is None or a == b or "other" in (a, b)

    def link_entity(self, name: str, etype: Optional[str] = None) -> Tuple[str, Optional[str], float, list]:
        """Вернуть (action, entity_id, conf_factor, candidates).

        action: 'link' | 'create' | 'ask'. 'ask' — ≥2 сильных кандидата (tie-break брифа).
        Совместимость типов: сущности разных типов не сливаются (закрывает TBD #2).
        """
        with self._lock:
            key = name.strip().lower()
            eid = self._alias_to_entity.get(key)
            if (eid and not self.entities[eid].get("noisy")
                    and self._type_compat(etype, self.entities[eid]["type"])):
                return "link", eid, 1.0, []
            if not self.entity_index.keys:
                return "create", None, 1.0, []
            vec = self.encoder.embed([name.strip()])[0]
            cands = []
            for e, cos in self.entity_index.topk(vec, 8):
                if self.entities[e].get("noisy"):
                    continue
                if self._type_compat(etype, self.entities[e]["type"]):
                    cands.append((e, cos))
            # bge-m3 на коротких строках даёт завышенный базовый cos (~0.86 у «Ёлка» и
            # «2026»), поэтому словарное покрытие требуется и для сильных кандидатов.
            # Синонимы/написания связываются явно через triplex_link, а не по косинусу.
            strong = [c for c in cands if c[1] >= LINK_HI
                      and _same_version(name, self.entities[c[0]]["canonical"])
                      and _lex_entity_match(name, self.entities[c[0]]["canonical"])]
            if len(strong) >= 2:
                return "ask", None, 1.0, [{"entity_id": e, "canonical": self.entities[e]["canonical"],
                                           "cos": round(c, 3)} for e, c in strong]
            if len(strong) == 1:
                return "link", strong[0][0], 1.0, []
            mid = [c for c in cands
                   if LINK_LO <= c[1] < LINK_HI
                   and _same_version(name, self.entities[c[0]]["canonical"])
                   and _lex_entity_match(name, self.entities[c[0]]["canonical"])]
            if mid:
                return "link", mid[0][0], 0.7, []
            return "create", None, 1.0, []

    def _create_entity(self, name: str, etype: str) -> str:
        eid = _entity_id(name, etype)
        if eid not in self.entities:
            self._write_meta({"op": "entity", "entity_id": eid, "canonical": name,
                              "type": etype, "aliases": []})
            self.entity_index.add(eid, self.encoder.embed([name])[0])
        return eid

    def merge_alias(self, entity_id: str, alias: str) -> dict:
        """Привязать написание к существующей сущности (закрывает склонения вручную: «кота» → «кот»)."""
        with self._lock:
            if entity_id not in self.entities:
                raise KeyError(entity_id)
            key = alias.strip().lower()
            owner = self._alias_to_entity.get(key)
            if owner not in (None, entity_id):
                raise ValueError(f"алиас {alias!r} уже принадлежит другой сущности")
            self._write_meta({"op": "alias", "entity_id": entity_id, "alias": alias.strip()})
            return {"entity_id": entity_id, "canonical": self.entities[entity_id]["canonical"],
                    "aliases": list(self.entities[entity_id]["aliases"])}

    def confirm(self, fact_id: str, yes: bool) -> dict:
        """I9: подтверждение поднимает confidence на 0.15, но не выше 0.95; отказ только снижает (×0.5)."""
        with self._lock:
            f = self.journal.facts[fact_id]
            if yes:
                new = min(0.95, max(f.confidence, min(1.0, f.confidence + 0.15)))
            else:
                new = f.confidence * 0.5
            self.journal.adjust_confidence(fact_id, round(new, 4))
            return {"fact_id": fact_id, "confidence": round(new, 4), "action": "confirm" if yes else "deny"}

    def supersede(self, old_fact_id: str, s_name: str, r: str, o_name: str, valid_from: str,
                  source: dict, confidence: float = 0.8, functional: bool = False) -> dict:
        """Вытеснить факт новым через тот же путь A2/A3/ворота, что и assert_triple.

        Раньше здесь создавались сущности с типом other напрямую: при замене факта
        «Иван Петров» из графа появлялся дубль-узел другого типа, а шумные и
        фразовые отношения обходили ворота."""
        with self._lock:
            err, prepared = self._prepare_direct_triple(
                s_name, r, o_name, confidence=confidence, functional=functional)
            if err is not None:
                return err
            s_id, rel, o_id, conf, functional, how = prepared
            fact = self.journal.supersede(old_fact_id, s_id, rel, o_id, source=source, valid_from=valid_from,
                                          confidence=conf, functional=functional)
            if fact.fact_id not in self.fact_index.pos:
                v = self.encoder.embed([self._fact_embed_text(fact)])[0]
                self.fact_index.add(fact.fact_id, v)
                self.fact_lsh.add(fact.fact_id, v)
            return {"status": "ok", "fact_id": fact.fact_id, "supersedes": old_fact_id,
                    "text": self._fact_text(fact), "confidence": round(fact.confidence, 4),
                    "relation": rel, "relation_status": how}

    def resolve_entity_id(self, name_or_id: Optional[str]) -> Optional[str]:
        """Найти id сущности по id, каноническому имени или алиасу.

        Нужен для чтения (triplex_query), где пользователь передаёт имя, а журнал
        хранит id сущностей. Неизвестное значение возвращается как есть — так
        продолжают работать старые/сырые записи и пустой результат запроса.
        """
        if name_or_id is None:
            return None
        raw = str(name_or_id).strip()
        if not raw:
            return raw
        if raw in self.entities:
            return raw
        return self._alias_to_entity.get(raw.lower(), raw)

    def resolve_relation_name(self, r: Optional[str]) -> Optional[str]:
        """Каноническое имя отношения для чтения: точное, алиас или регистр."""
        if r is None:
            return None
        raw = str(r).strip()
        if not raw or raw in self.relations:
            return raw
        key = raw.lower()
        if key in self._rel_alias:
            return self._rel_alias[key]
        for canon in self.relations:
            if canon.lower() == key:
                return canon
        return raw

    def _ename(self, eid: str) -> str:
        return self.entities[eid]["canonical"] if eid in self.entities else eid

    def _fact_text(self, f: Fact) -> str:
        return f"{self._ename(f.s)} {f.r} {self._ename(f.o)}"

    def _fact_evidence(self, f: Fact, limit: int = 300) -> str:
        """Дословный фрагмент источника; пусто, если документ или span недоступны."""
        try:
            doc = self.docs.docs.get(f.source.get("doc_id"))
            span = f.source.get("span") or []
            if doc is not None and len(span) == 2:
                return doc.text[int(span[0]):int(span[1])].strip()[:limit]
        except (AttributeError, KeyError, TypeError, ValueError):
            pass
        return ""

    def _fact_embed_text(self, f: Fact) -> str:
        """Текст для эмбеддинга: триада + evidence.

        Пользователь помнит формулировку из документа, а не нормализованную
        триаду; без evidence поиск по пересказу терял такие факты. В контекст
        и ``fact_text`` evidence не попадает — там нужен стабильный короткий вид.
        """
        base = self._fact_text(f)
        ev = self._fact_evidence(f)
        return f"{base}. {ev}" if ev and ev.lower() not in base.lower() else base

    # ---------- write path ----------

    def ingest(self, text: str, session_id: str = "", role: str = "user",
               recorded_at: Optional[str] = None, agent: str = "",
               extractor: Optional[Callable[[str], Dict[str, List[dict]]]] = None,
               extract: bool = True) -> dict:
        """extractor — разовый экстрактор для этого документа (например, под выбранную в чате модель).
        Без него используется экстрактор памяти по умолчанию.
        extract=False — только сохранить документ и чанки, без LLM-экстракции фактов
        (факты можно записать вручную через triplex_assert)."""
        # 1) Документ и чанки фиксируются быстро; сетевые эмбеддинги и LLM-экстрактор
        #    идут вне глобального lock. Иначе один ingest на 30 секунд останавливал
        #    recall/think всех пользователей.
        with self._lock:
            doc = self.docs.add(text, session_id=session_id, role=role, recorded_at=recorded_at, agent=agent)
            for c in doc.chunks:
                self._chunk_by_id[c.chunk_id] = c
            need_chunks = [c for c in doc.chunks if c.chunk_id not in self.chunk_index.pos]
        out = {"doc_id": doc.doc_id, "status": "ok", "facts": [],
               "needs_confirmation": [], "relations_proposed": [], "dropped": []}
        chunk_vecs = self.encoder.embed([c.text for c in need_chunks]) if need_chunks else None
        if need_chunks:                       # документ ищется сразу, ещё до экстракции
            with self._lock:
                self._add_chunk_vectors(need_chunks, chunk_vecs)
        if not extract:
            out["extraction_skipped"] = True
            return out
        use_extractor = extractor or self.extractor
        if use_extractor is None:
            out["status"] = "no_extractor"
            return out
        try:
            extracted = use_extractor(doc.text)
        except Exception as exc:                          # I8: документ сохранён, фактов нет
            out["status"] = "extraction_failed"
            out["error"] = str(exc)
            out["retryable"] = True
            out["hint"] = ("документ сохранён; факты можно записать вручную через triplex_assert "
                           "с quote/span по этому doc_id или повторить позже")
            return out

        # 2) Прогреваем кэш эмбеддингов для сущностей/отношений одним батчем:
        #    link_entity/normalize_relation внутри lock тогда работают с кэшем.
        fact_rows = [f for f in (extracted.get("facts") or []) if isinstance(f, dict)
                     and f.get("s") and f.get("r") and f.get("o")]
        names = []
        rels = []
        for f in fact_rows:
            names.extend([str(f["s"]), str(f["o"])])
            rels.append(str(f["r"]))
        if names:
            self.encoder.embed(list(dict.fromkeys(names)))
        if rels:
            self.encoder.embed(list(dict.fromkeys(rels)))
        # Векторы фактов считаем по сырой триаде до lock; это дешевле, чем
        # сетевой вызов на каждый новый факт уже под глобальным lock.
        fact_vecs: Dict[Tuple[str, str, str], object] = {}
        if fact_rows:
            key_order: List[Tuple[str, str, str]] = []
            key_text: Dict[Tuple[str, str, str], str] = {}
            for row in fact_rows:
                key = (str(row["s"]), str(row["r"]), str(row["o"]))
                if key not in key_text:
                    key_order.append(key)
                    key_text[key] = " ".join(key)
                ev = str(row.get("evidence") or "").strip()
                if ev and ev.lower() not in key_text[key].lower():
                    key_text[key] += f". {ev[:300]}"
            vecs = self.encoder.embed([key_text[key] for key in key_order])
            fact_vecs = dict(zip(key_order, vecs))

        with self._lock:
            types = {e["name"].lower(): e["type"] for e in extracted.get("entities", [])
                     if not is_noise_entity(e["name"])}
            valid_from = doc.recorded_at
            for d in extracted.get("dropped") or []:
                out["dropped"].append(d)
            for f in extracted.get("facts") or []:
                span = f.get("span")
                if isinstance(span, (list, tuple)) and len(span) == 2:
                    a, b = int(span[0]), int(span[1])
                    if a < 0 or b > len(doc.text) or b <= a:
                        a = doc.text.find(f.get("evidence", ""))
                        b = a + len(f.get("evidence", "")) if a >= 0 else -1
                else:
                    ev = f.get("evidence", "")
                    a = doc.text.find(ev) if isinstance(ev, str) else -1
                    b = a + len(ev) if a >= 0 else -1
                if a < 0:                                     # защита повторно: span из текста
                    out["dropped"].append({"reason": "evidence_not_found",
                                           "fact": {"s": f.get("s"), "r": f.get("r"), "o": f.get("o")}})
                    continue
                # Шум экстракции не должен становиться узлом: иначе «ты» склеивает
                # несвязанные факты в один хаб и портит активационные пути.
                s_noise, o_noise = noise_reason(f["s"]), noise_reason(f["o"])
                if s_noise or o_noise:
                    out["dropped"].append({"reason": "noise", "noise_reason": s_noise or o_noise,
                                           "fact": {"s": f["s"], "r": f["r"], "o": f["o"]}})
                    out["facts"].append({"status": "rejected_noise",
                                         "message": "шумная сущность",
                                         "reason": s_noise or o_noise,
                                         "fact": {"s": f["s"], "r": f["r"], "o": f["o"]}})
                    continue
                # Отношение-предложение отсекаем до normalize_relation, чтобы не
                # плодить proposed-рёбра из целых придаточных фраз.
                r_bad = relation_gate_reason(f.get("r", ""))
                if r_bad:
                    details = _gate_details(str(f["s"]), str(f["r"]), str(f["o"]), r_bad)
                    out["dropped"].append({"reason": "gate:" + r_bad,
                                           "fact": {"s": f["s"], "r": f["r"], "o": f["o"]}})
                    out["facts"].append({"status": "rejected_gate", "reason": r_bad,
                                         "message": "отношение должно быть коротким предикатом, а не фразой",
                                         **details,
                                         "fact": {"s": f["s"], "r": f["r"], "o": f["o"]}})
                    continue
                span = [a, b]
                s_act, s_id, s_cf, s_c = self.link_entity(f["s"], types.get(f["s"].lower()))
                o_act, o_id, o_cf, o_c = self.link_entity(f["o"], types.get(f["o"].lower()))
                if "ask" in (s_act, o_act):
                    out["needs_confirmation"].append({"fact": f, "candidates": s_c or o_c})
                    continue
                s_id = s_id or self._create_entity(f["s"], types.get(f["s"].lower(), "other"))
                o_id = o_id or self._create_entity(f["o"], types.get(f["o"].lower(), "other"))
                rel, how = self.normalize_relation(f["r"])
                if how == "proposed":
                    out["relations_proposed"].append(rel)
                functional = self.relations[rel]["functional"]
                conf = f["conf"] * CONF_PRIOR * min(s_cf, o_cf)
                gate = fact_gate_reason(f["s"], rel, f["o"], conf)
                if gate:
                    details = _gate_details(str(f["s"]), rel, str(f["o"]), gate)
                    out["dropped"].append({"reason": "gate:" + gate,
                                           "fact": {"s": f["s"], "r": rel, "o": f["o"], "conf": round(conf, 4)}})
                    out["facts"].append({"status": "rejected_gate", "reason": gate,
                                         **details,
                                         "fact": {"s": f["s"], "r": rel, "o": f["o"]}})
                    continue
                try:
                    fact = self.journal.assert_fact(s_id, rel, o_id, source={"doc_id": doc.doc_id, "span": span},
                                                    valid_from=valid_from, confidence=conf,
                                                    functional=functional)
                except ConflictError as exc:
                    out["facts"].append({"status": "conflict", "message": str(exc),
                                         "old_fact_id": exc.old_fact_id})
                    continue
                if fact.fact_id not in self.fact_index.pos:
                    v = fact_vecs.get((str(f["s"]), str(f["r"]), str(f["o"])))
                    if v is None:
                        v = self.encoder.embed([self._fact_embed_text(fact)])[0]
                    self.fact_index.add(fact.fact_id, v)
                    self.fact_lsh.add(fact.fact_id, v)
                out["facts"].append({"status": "ok", "fact_id": fact.fact_id,
                                     "text": self._fact_text(fact), "confidence": round(conf, 4)})
            return out

    def _add_chunk_vectors(self, chunks, vecs) -> None:
        if vecs is None:
            return
        for c, v in zip(chunks, vecs):
            self.chunk_index.add(c.chunk_id, v)
            self.chunk_lsh.add(c.chunk_id, v)

    # ---------- decay / archive (A5) ----------

    def _tau(self, f: Fact) -> Optional[float]:
        rel = self.relations.get(f.r)
        return rel["tau_days"] if rel else None

    def decay_factor(self, f: Fact, t: datetime) -> float:
        tau = self._tau(f)
        if tau is None:
            return 1.0
        dt = max(0.0, (t - _dt(f.valid_from)).total_seconds() / DAY)
        return math.exp(-dt / tau)

    def salience(self, f: Fact, t: datetime) -> float:
        """salience(t) = s0·e^{−Δt/τ} + 0.1·min(ln(1+access), 10). Δt — от последнего обращения или valid_from."""
        tau = self._tau(f)
        ref = _dt(f.last_accessed or f.valid_from)
        ref = max(ref, _dt(f.valid_from))
        if tau is None:
            base = f.salience
        else:
            base = f.salience * math.exp(-max(0.0, (t - ref).total_seconds() / DAY) / tau)
        return base + 0.1 * min(math.log(1 + f.access_count), 10.0)

    def is_archived(self, f: Fact, t: datetime) -> bool:
        return self._tau(f) is not None and self.salience(f, t) < ARCHIVE_THETA

    # ---------- read path ----------

    def recall(self, query: str, as_of: Optional[str] = None, k_facts: int = 8, k_chunks: int = 4,
               coarse: int = 24, depth: int = 2, include_archived: bool = False,
               budget_facts_chars: int = 3200, budget_chunks_chars: int = 1600,
               activate: bool = False, goal: str = "", steps: int = 3,
               scope: str = "", remember_thought: bool = True, adaptive: bool = True,
               parent_thought_id: Optional[str] = None,
               open_questions_limit: int = 5, min_confidence: Optional[float] = 0.7,
               min_fact_confidence: float = 0.35,
               suppress_near_duplicates: bool = True) -> dict:
        # Эмбеддинги запроса и подцелей — вне lock: сетевой эмбеддер не должен
        # блокировать чтения памяти других чатов.
        if min_confidence is None:
            min_confidence = 0.7
        as_of = as_of or _now()
        t = _dt(as_of)
        qv = self.encoder.embed_query([query])[0]     # запрос: у nomic/e5 свой префикс
        subs = split_goal(goal) if adaptive and activate else []
        if subs:
            cue_vecs = [self.encoder.embed_query([s])[0] for s in subs]
        else:
            cue_vecs = [qv]
        activation_layer.prewarm_relation_vectors(self)
        with self._lock:
            live = self.journal.query(as_of=as_of)
            if not include_archived:
                live = [f for f in live if not self.is_archived(f, t)]
            if min_fact_confidence and float(min_fact_confidence) > 0:
                live = [f for f in live if f.confidence >= float(min_fact_confidence)]
            by_id = {f.fact_id: f for f in live}
            allowed = set(by_id)

            # Phase4+: цель разлагается на подцели и участвует уже в отборе seeds.
            budget = plan_budget(len(live), goal, k_facts, steps) if adaptive and activate else {
                "steps": steps, "top_k": max(coarse, k_facts * 2), "fanout": 4,
                "beam": 1, "subgoals": []}

            # Stage 1: coarse
            seeds: List[str] = []
            if allowed:
                seed_rank = self._seed_ids(qv, allowed, coarse)
                if subs:
                    # каждая подцель добавляет своих кандидатов, а не только переранжирует
                    for cv in cue_vecs:
                        seed_rank.extend(self._seed_ids(cv, allowed, 24))
                seeds = list(dict.fromkeys(seed_rank))[:coarse]
                # порог релевантности: запрос ИЛИ любая подцель. Goal расширяет,
                # но не вытесняет запрос — старые вызовы без goal ведут себя как раньше.
                qtok = set(_tokens(query))
                qlem = _lemmas(query)
                gtok = set(_tokens(" ".join(subs))) if subs else set()
                glem = _lemmas(" ".join(subs)) if subs else set()
                kept = []
                for fid in seeds:
                    ftext = self._fact_text(by_id[fid])
                    ftok, flem = set(_tokens(ftext)), _lemmas(ftext)
                    cos = self._fact_cos(fid, qv)
                    if self._relevant(cos, ftok, qtok, flem, qlem):
                        kept.append(fid)
                    elif gtok and self._relevant(
                            max([cos] + [self._fact_cos(fid, cv) for cv in cue_vecs]),
                            ftok, gtok, flem, glem):
                        kept.append(fid)
                seeds = kept
            chunk_rank = [k for k, _ in self.chunk_index.topk(qv, coarse)]

            # Stage 2: expand. Phase4 — активационный поток вместо плоского BFS.
            # Старый BFS остаётся за activate=False (регрессии и дешёвый путь).
            thought: Optional[activation_layer.Thought] = None
            thought_meta: Optional[dict] = None
            if activate and seeds:
                thought = activation_layer.run(
                    self, seeds, live, by_id, qv, cue_vecs,
                    t, query, goal=goal, steps=budget["steps"], top_k=budget["top_k"],
                    fanout=budget["fanout"], beam=budget["beam"],
                    min_confidence=min_confidence,
                )
                path_w = dict(thought.activation)
                candidates = list(dict.fromkeys(
                    seeds + thought.path + [fid for fid in path_w if fid not in seeds]
                ))
                tid = uuid.uuid4().hex[:12] if remember_thought else ""
                state = ThoughtState.from_thought(
                    thought, thought_id=tid, scope=scope,
                    parent_thought_id=parent_thought_id, subgoals=subs)
                thought_meta = state.to_dict(self)
                # Показываем только вопросы, привязанные к текущему запросу/цели.
                # В activate=False мысль не строится — filtering нечего.
                questions = thought_meta.get("open_questions") or []
                seen_q, shown_q = set(), []
                for q in questions:
                    key = q.strip().lower()
                    if not key or key in seen_q:
                        continue
                    if not _question_relevant(q, query, " ".join(subs)):
                        continue
                    seen_q.add(key)
                    shown_q.append(q)
                thought_meta["open_questions"] = shown_q[:max(0, int(open_questions_limit))]
                state.open_questions = thought_meta["open_questions"]
                if remember_thought:
                    self.thoughts.append(state)
                    self._thoughts[scope] = {"thought": thought_meta, "at": time.monotonic()}
            else:
                adj = self._adjacency(live)
                path_w = {}
                q: deque = deque()
                seen_ent = set()
                for fid in seeds:
                    f = by_id[fid]
                    for e in (f.s, f.o):
                        if e not in seen_ent:
                            seen_ent.add(e)
                            q.append((e, 1.0, 0))
                while q:
                    ent, w, d = q.popleft()
                    if d >= depth:
                        continue
                    for f in adj.get(ent, []):
                        if f.fact_id not in by_id:   # кэш смежности может быть построен для другого as_of
                            continue
                        other = f.o if f.s == ent else f.s
                        if other == ent:
                            continue
                        pw = w * f.confidence * self.decay_factor(f, t)
                        if pw > path_w.get(f.fact_id, 0.0):
                            path_w[f.fact_id] = pw
                        if other not in seen_ent:
                            seen_ent.add(other)
                            q.append((other, pw, d + 1))
                candidates = list(dict.fromkeys(seeds + [fid for fid in path_w if fid not in seeds]))

            # Stage 3: rerank (косинус + лексическое перекрытие; путь умножает expanded).
            # Лексика считается по evidence, а цель добавляет отдельный вес — запрос
            # остаётся главным, но «зачем ищем» больше не теряется после отбора seeds.
            qtok, qlem = set(_tokens(query)), _lemmas(query)
            gtok, glem = (set(_tokens(goal)), _lemmas(goal)) if goal else (set(), set())
            scored = []
            for fid in candidates:
                f = by_id[fid]
                cos = float(self.fact_index.mat[self.fact_index.pos[fid]] @ qv) if fid in self.fact_index.pos else 0.0
                ftext = self._fact_embed_text(f)
                ftok, flem = set(_tokens(ftext)), _lemmas(ftext)
                lex = max(_overlap(qtok, ftok), _overlap(qlem, flem))
                if gtok:
                    glex = max(_overlap(gtok, ftok), _overlap(glem, flem))
                    base = 0.6 * cos + 0.25 * lex + 0.15 * glex
                else:
                    base = 0.7 * cos + 0.3 * lex
                if fid not in seeds:
                    base *= path_w.get(fid, 0.0)
                scored.append((base, fid))
            scored.sort(key=lambda x: (-x[0], x[1]))
            if suppress_near_duplicates:
                top_facts = self._diverse_top(scored, k_facts, by_id)
            else:
                top_facts = [fid for _, fid in scored[:k_facts]]

            # чанки: общий coarse-список + чанки-источники верхних фактов
            chunk_ids = list(dict.fromkeys(chunk_rank))
            for fid in top_facts:
                f = by_id[fid]
                c = self.docs.chunk_containing(f.source["doc_id"], tuple(f.source["span"]))
                if c is not None and c.chunk_id not in chunk_ids:
                    chunk_ids.append(c.chunk_id)
            chunk_scores = []
            qtok_all, qlem_all = set(_tokens(query)), _lemmas(query)
            chunk_by_id = self._chunk_by_id
            for cid in chunk_ids:
                if cid in self.chunk_index.pos:
                    cs = float(self.chunk_index.mat[self.chunk_index.pos[cid]] @ qv)
                    ctext = chunk_by_id[cid].text if cid in chunk_by_id else ""
                    ctoks, clem = set(_tokens(ctext)), _lemmas(ctext)
                    if self._relevant(cs, ctoks, qtok_all, clem, qlem_all):   # фрагменты тоже по порогу
                        chunk_scores.append((cs, cid))
            chunk_scores.sort(key=lambda x: (-x[0], x[1]))
            top_chunks = [cid for _, cid in chunk_scores[:k_chunks]]

            if not top_facts:                                  # I8: нет фактов → чистый RAG
                status = "rag_fallback"
                top_facts = []
            else:
                status = "ok"
                self.journal.access(top_facts, at=as_of)       # I10: только top-k

            fact_ctx_lines, chunk_ctx_lines = [], []
            ctx_lines, used = [], 0
            for fid in top_facts:
                f = by_id[fid]
                ev = self._fact_evidence(f, 160)
                line = (f"- [{fid}] {self._fact_text(f)} "
                        f"(уверенность {f.confidence:.2f}, с {str(f.valid_from)[:10]}, "
                        f"источник {f.source['doc_id']})")
                if ev and ev.lower() not in line.lower():
                    line += f" — «{ev}»"
                if used + len(line) > budget_facts_chars:
                    break
                ctx_lines.append(line)
                fact_ctx_lines.append(line)
                used += len(line)
            used = 0
            for cid in top_chunks:
                line = f"> {chunk_by_id[cid].text}"
                if used + len(line) > budget_chunks_chars:
                    break
                ctx_lines.append(line)
                chunk_ctx_lines.append(line)
                used += len(line)

            return {
                "status": status,
                "as_of": as_of,
                "facts": [{"fact_id": fid, "text": self._fact_text(by_id[fid]),
                           "score": round(next(s for s, x in scored if x == fid), 4),
                           "confidence": by_id[fid].confidence} for fid in top_facts],
                "chunks": [{"chunk_id": cid, "text": chunk_by_id[cid].text} for cid in top_chunks],
                "context": "\n".join(ctx_lines),
                # Раздельные секции нужны brief-у: он упаковывает их по приоритету,
                # не обрезая строку факта посередине.
                "context_sections": {"facts": "\n".join(fact_ctx_lines),
                                     "chunks": "\n".join(chunk_ctx_lines)},
                "thought": thought_meta,
            }

    # ---------- Phase4: мысль и валентность ----------

    def think(self, query: str, goal: str = "", as_of: Optional[str] = None,
              k: int = 8, steps: int = 3, scope: str = "",
              parent_thought_id: Optional[str] = None, adaptive: bool = True) -> dict:
        """Запустить координированные потоки мыслей и вернуть синтезированную Thought."""
        out = self.think_orchestrated(query, goal=goal, as_of=as_of, k=k, steps=steps,
                                      scope=scope, parent_thought_id=parent_thought_id,
                                      adaptive=adaptive)
        return out.get("thought") or {"status": "empty", "query": query, "goal": goal,
                                      "steps": [], "path": [], "facts": [], "activation": {},
                                      "paths": [], "alternatives": [], "open_questions": [],
                                      "conflicts": []}

    def _thought_stream_specs(self, query: str, goal: str) -> List[dict]:
        subs = split_goal(goal)
        specs = []
        base_goal = goal or query
        if subs:
            # Три подцели + verify: скептика не должно пропадать на сложной цели.
            for i, sub in enumerate(subs[:3], 1):
                specs.append({"id": f"goal-{i}", "query": query, "goal": sub, "weight": 1.0, "kind": "subgoal"})
        else:
            specs.append({"id": "goal-1", "query": query, "goal": base_goal, "weight": 1.0, "kind": "goal"})
        # Скептический поток: ищет конфликты/ограничения. Раньше он возникал
        # только при одной подцели — именно там, где проверка нужнее всего, его не было.
        specs.append({"id": "verify", "query": query,
                      "goal": f"проверить ограничения и противоречия: {base_goal}",
                      "weight": 0.8, "kind": "verify"})
        return specs[:4]

    def think_orchestrated(self, query: str, goal: str = "", as_of: Optional[str] = None,
                           k: int = 8, steps: int = 3, scope: str = "",
                           parent_thought_id: Optional[str] = None, adaptive: bool = True) -> dict:
        """Координированный multi-stream think: несколько потоков активации + синтез."""
        # Векторы всех потоков считаются до lock: один embed_query на подцель
        # больше не держит глобальную память на время сетевого вызова.
        as_of = as_of or _now()
        t = _dt(as_of)
        qv = self.encoder.embed_query([query])[0]
        specs = self._thought_stream_specs(query, goal)
        stream_cues = []
        for spec in specs:
            subs = split_goal(spec["goal"]) if adaptive else [spec["goal"]]
            cue_vecs = [self.encoder.embed_query([s])[0] for s in subs] if subs else [qv]
            stream_cues.append((subs, cue_vecs))
        activation_layer.prewarm_relation_vectors(self)
        with self._lock:
            live = self.journal.query(as_of=as_of)
            live = [f for f in live if not self.is_archived(f, t)]
            by_id = {f.fact_id: f for f in live}
            allowed = set(by_id)
            streams = []
            for spec, (subs, cue_vecs) in zip(specs, stream_cues):
                subgoal = spec["goal"]
                budget = plan_budget(len(live), subgoal, k, steps) if adaptive else {
                    "steps": steps, "top_k": max(12, k * 2), "fanout": 4, "beam": 2, "subgoals": subs}
                # seed selection
                seeds = []
                if allowed:
                    seed_rank = self._seed_ids(qv, allowed, max(24, budget.get("top_k", 24)))
                    for cv in cue_vecs:
                        seed_rank.extend(self._seed_ids(cv, allowed, 24))
                    seen = set()
                    for fid in seed_rank:
                        if fid in seen or fid not in by_id:
                            continue
                        seen.add(fid)
                        seeds.append(fid)
                        if len(seeds) >= budget.get("top_k", 24):
                            break
                if not seeds:
                    streams.append({"spec": spec, "thought": None, "seeds": []})
                    continue
                th = activation_layer.run(
                    self, seeds, live, by_id, qv, cue_vecs, t, query, goal=subgoal,
                    steps=budget["steps"], top_k=budget["top_k"], fanout=budget["fanout"], beam=budget.get("beam", 2))
                streams.append({"spec": spec, "thought": th, "seeds": seeds[:8]})

            synthesized = self._synthesize_streams(query, goal, streams, by_id, scope,
                                                    parent_thought_id=parent_thought_id)
            if synthesized.get("thought_id"):
                self._thoughts[scope or ""] = {"thought": synthesized, "at": time.monotonic()}
            return {"status": synthesized.get("status", "empty"), "thought": synthesized,
                    "streams": [{
                        "id": s["spec"]["id"], "kind": s["spec"]["kind"], "goal": s["spec"]["goal"],
                        "seed_count": len(s["seeds"]),
                        "status": (s["thought"].status if s["thought"] else "empty"),
                        "path": [self._fact_text(by_id[f]) for f in (s["thought"].path if s["thought"] else []) if f in by_id][:6],
                    } for s in streams]}

    def _synthesize_streams(self, query: str, goal: str, streams: List[dict], by_id: Dict[str, Fact],
                            scope: str, parent_thought_id: Optional[str] = None) -> dict:
        # Собираем активации и пути из всех потоков
        merged_act: Dict[str, float] = {}
        merged_paths: List[dict] = []
        conflicts = []
        open_questions = []
        subgoals = []
        for s in streams:
            spec = s["spec"]
            th = s["thought"]
            subgoals.append(spec["goal"])
            if th is None:
                continue
            w = float(spec.get("weight", 1.0))
            for fid, a in (th.activation or {}).items():
                merged_act[fid] = merged_act.get(fid, 0.0) + a * w
            for p in (th.paths or []):
                item = dict(p)
                item["stream"] = spec["id"]
                item["score"] = round(float(p.get("score", 0.0)) * w, 6)
                merged_paths.append(item)
            for c in (th.conflicts or []):
                if c not in conflicts:
                    conflicts.append(c)
            for q in (th.open_questions or []):
                if not q or not _question_relevant(q, query, goal):
                    continue
                if q.lower() not in {x.lower() for x in open_questions}:
                    open_questions.append(q)
        # нормализуем и выбираем лучший путь
        merged_paths.sort(key=lambda p: (-float(p.get("score", 0.0)), len(p.get("ids") or [])))
        seen_keys = set()
        uniq_paths = []
        for p in merged_paths:
            key = tuple(p.get("ids") or [])
            if not key or key in seen_keys:
                continue
            seen_keys.add(key)
            uniq_paths.append(p)
        primary = uniq_paths[0]["ids"] if uniq_paths else []
        thought_id = uuid.uuid4().hex[:12]
        status = "conflict" if conflicts else ("ok" if primary else "empty")
        # собрать ThoughtState-подобный dict
        def line(fid: str) -> dict:
            f = by_id.get(fid)
            return {
                "fact_id": fid,
                "text": self._fact_text(f) if f is not None else fid,
                "relation": f.r if f is not None else None,
                "activation": round(merged_act.get(fid, 0.0), 4),
                "source": f.source if f is not None else None,
                "confidence": round(f.confidence, 4) if f is not None else None,
            }
        ranked = sorted(merged_act.items(), key=lambda kv: (-kv[1], kv[0]))[:20]
        # Диагностика потоков уходит вместе с мыслью: агент видит, какой поток
        # дал путь и сколько seed-фактов в него вошло, а не только итог.
        stream_meta = [{
            "id": s["spec"]["id"],
            "kind": s["spec"]["kind"],
            "goal": s["spec"]["goal"],
            "seed_count": len(s["seeds"]),
            "status": (s["thought"].status if s["thought"] else "empty"),
            "path": [self._fact_text(by_id[f]) for f in (s["thought"].path if s["thought"] else [])
                     if f in by_id][:6],
        } for s in streams]
        thought = {
            "status": status,
            "query": query,
            "goal": goal,
            "thought_id": thought_id,
            "scope": scope,
            "parent_thought_id": parent_thought_id,
            "subgoals": subgoals,
            "mode": "orchestrated",
            "paths": uniq_paths[:6],
            "alternatives": uniq_paths[1:6],
            "open_questions": open_questions[:5],
            "conflicts": conflicts[:10],
            "path": [line(fid) for fid in primary],
            "facts": [line(fid) for fid, _ in ranked],
            "activation": {fid: round(a, 4) for fid, a in ranked},
            "path_length": len(primary),
            "steps": [{"step": 1, "active": len(merged_act), "streams": len(streams)}],
            "streams": stream_meta,
            "stream_steps": [{"id": m["id"], "steps": (s["thought"].steps if s["thought"] else [])}
                             for m, s in zip(stream_meta, streams)],
            "outcome": {},
            "created_at": _now(),
            "updated_at": _now(),
        }
        # сохранить в журнал мыслей
        try:
            state = ThoughtState(thought_id=thought_id, scope=scope, parent_thought_id=parent_thought_id,
                                 query=query, goal=goal, subgoals=subgoals, mode="orchestrated",
                                 status=status, activation=dict(merged_act), path=list(primary),
                                 paths=uniq_paths[:6], alternatives=uniq_paths[1:6],
                                 open_questions=open_questions[:5], conflicts=conflicts[:10],
                                 steps=thought["steps"], streams=stream_meta)
            self.thoughts.append(state)
        except Exception:
            pass
        return thought

    # Причины структурированных verdict'ов и их вклад в подкрепление.
    _VERDICT_SCALE = {
        "good": 1.0, "irrelevant": 1.0, "outdated": 0.5,
        "wrong_relation": 0.5, "missing_link": 0.3, "contradiction": 1.0,
    }

    def feedback(self, fact_ids: Optional[List[str]] = None, valence: Optional[float] = None,
                 thought_id: Optional[str] = None, scope: Optional[str] = None,
                 verdicts: Optional[List[dict]] = None,
                 overall_valence: Optional[float] = None, outcome: str = "") -> dict:
        """Обратное кредитование мысли. Старый вызов (fact_ids, valence) работает как раньше.

        Phase4+ добавляет структурированные verdict'ы: для каждого факта можно
        указать свою валентность и причину. Причины влияют не только на boost,
        но и наprior отношения/надёжность источника/флаг спорного факта.
        Если передан scope (MCP/интерфейс), все факты должны принадлежать хотя
        бы одному пути мысли — произвольный id по-прежнему отвергается.
        """
        with self._lock:
            ids = [str(i) for i in (fact_ids or [])]
            v = valence if valence is not None else overall_valence
            items: List[dict] = []
            for verdict in verdicts or []:
                if not isinstance(verdict, dict):
                    return {"status": "rejected", "message": "verdicts: ожидается список объектов"}
                fid = str(verdict.get("fact_id") or "")
                try:
                    vv = float(verdict.get("valence", v if v is not None else 0.0))
                except (TypeError, ValueError):
                    return {"status": "rejected", "message": "verdicts: неверная valence"}
                reason = str(verdict.get("reason") or "good")
                if reason not in self._VERDICT_SCALE:
                    return {"status": "rejected", "message": f"неизвестная причина: {reason}"}
                items.append({"fact_id": fid, "valence": max(-1.0, min(1.0, vv)), "reason": reason})
                ids.append(fid)
            ids = list(dict.fromkeys(ids))
            if items:
                # Один факт — один verdict за мысль: иначе boost складывается дважды.
                by_fid: Dict[str, dict] = {}
                for item in items:
                    by_fid.setdefault(item["fact_id"], item)
                items = list(by_fid.values())
            if not ids and not items:
                return {"status": "rejected", "message": "нужны fact_ids или verdicts"}
            if v is None and not items:
                return {"status": "rejected", "message": "нужна valence или overall_valence"}

            thought = None
            if scope is not None:
                thought, err = self._feedback_thought(ids, thought_id, scope)
                if err:
                    return {"status": "rejected", "message": err}

            updates: List[Tuple[str, float]] = []
            if items:
                for item in items:
                    fid = item["fact_id"]
                    amount = item["valence"] * self._VERDICT_SCALE[item["reason"]]
                    updates.extend(activation_layer.apply_valence(
                        self, [fid], amount, at=thought.get("as_of") if thought else None))
                    self._apply_verdict(fid, item["reason"])
            else:
                updates = activation_layer.apply_valence(self, ids, float(v or 0.0))

            tid = (thought or {}).get("thought_id") or thought_id or ""
            if tid and scope is not None:
                self.thoughts.event(tid, "feedback", outcome=outcome or "ok", verdicts=items,
                                    overall_valence=v)
            return {
                "status": "ok",
                "updates": [{"fact_id": fid, "amount": a} for fid, a in updates],
                "thought_id": tid,
                "outcome": outcome or "ok",
                "verdicts": items,
            }

    def _apply_verdict(self, fact_id: str, reason: str) -> None:
        """Записать оценочный штраф в meta.jsonl (не в журнал фактов)."""
        f = self.journal.facts.get(fact_id)
        if f is None:
            return
        if reason == "wrong_relation":
            name = self._rel_alias.get(f.r.lower(), f.r)
            rel = self.relations.get(name, {})
            old = float(rel.get("penalty") or 0.0)
            self._write_meta({"op": "relation_penalty", "relation": name,
                              "value": round(min(0.6, old + 0.05), 4)})
        elif reason == "outdated":
            doc_id = f.source.get("doc_id")
            if doc_id:
                old = self._source_penalty.get(doc_id, 0.0)
                value = round(min(0.6, old + 0.05), 4)
                self._write_meta({"op": "source_penalty", "doc_id": doc_id, "value": value})
        elif reason == "contradiction" and fact_id not in self._disputed:
            self._write_meta({"op": "disputed", "fact_id": fact_id})

    @staticmethod
    def _thought_allowed(thought: dict) -> set:
        """Факты, допустимые для feedback: live + persisted forms."""
        allowed: set = set()
        if not isinstance(thought, dict):
            return allowed
        for line in thought.get("path") or []:
            if isinstance(line, dict) and line.get("fact_id"):
                allowed.add(str(line["fact_id"]))
        for fid in thought.get("path_ids") or []:
            if fid:
                allowed.add(str(fid))
        for key in ("activation", "activation_summary"):
            val = thought.get(key)
            if isinstance(val, dict):
                allowed.update(str(k) for k in val.keys() if k)
        for p in (thought.get("paths") or []) + (thought.get("alternatives") or []):
            if isinstance(p, dict):
                allowed.update(str(x) for x in (p.get("ids") or []) if x)
        return allowed

    def _feedback_thought(self, fact_ids: List[str], thought_id: Optional[str],
                          scope: str) -> Tuple[Optional[dict], str]:
        """Найти мысль по id (или последнюю в scope) и проверить, что факты из неё."""
        with self._lock:
            entry, entry_key = None, scope
            if thought_id:
                for key, e in self._thoughts.items():
                    if e["thought"].get("thought_id") == thought_id:
                        entry, entry_key = e, key
                        break
            else:
                entry = self._thoughts.get(scope)
                if entry is None:
                    return None, "нет мысли: сначала вызовите think() или search(activate=True)"

            thought = None
            if entry is not None:
                thought, _ = self._decay_thought(entry)
                if thought is None:
                    # Живой след угас (~15 с), но снимок остался в thoughts.jsonl.
                    # Раньше с явным thought_id эта ветка сразу отдавала ошибку,
                    # а повторный вызов находил журнал и проходил. Теперь журнал
                    # проверяется в обоих случаях.
                    self._thoughts.pop(entry_key, None)
            if thought is None:
                wanted = thought_id or (entry or {}).get("thought", {}).get("thought_id", "")
                logged = self.thoughts.get(wanted) if wanted else None
                # Явный thought_id — как и для живого следа — действует из любого
                # scope; безымянный «последняя мысль» остаётся локальным для scope.
                if logged is not None and (thought_id or not logged.get("scope")
                                           or logged["scope"] == scope):
                    extra = [fid for fid in fact_ids if fid not in self._thought_allowed(logged)]
                    if extra:
                        return None, "факты не из этой мысли: " + ", ".join(extra[:5])
                    return logged, ""
                if thought_id:
                    return None, "мысль с таким thought_id не найдена"
                return None, "мысль угасла: пустите импульс заново"
            extra = [fid for fid in fact_ids if fid not in self._thought_allowed(thought)]
            if extra:
                return None, "факты не из этой мысли: " + ", ".join(extra[:5])
            return thought, ""

    def _adjacency(self, live: List[Fact]) -> Dict[str, List[Fact]]:
        """Смежность сущностей для обхода.

        Ключ кэша — состав актуальных фактов, а не только generation журнала:
        при одном и том же generation разные as_of и архив дают разные графы.
        """
        key = (self.journal.generation, frozenset(f.fact_id for f in live))
        if self._adj_cache is not None and self._adj_cache[0] == key:
            return self._adj_cache[1]
        adj: Dict[str, List[Fact]] = {}
        for f in live:
            adj.setdefault(f.s, []).append(f)
            adj.setdefault(f.o, []).append(f)
        self._adj_cache = (key, adj)
        return adj

    def _prepare_direct_triple(self, s_name: str, r: str, o_name: str, *,
                               confidence: float = 0.8,
                               functional: bool = False) -> Tuple[Optional[dict], Optional[tuple]]:
        """Общая проверка и нормализация для assert_triple и supersede (A2/A3 + ворота)."""
        s_noise, o_noise = noise_reason(s_name), noise_reason(o_name)
        if s_noise or o_noise:
            return {"status": "rejected_noise",
                    "message": "сущность похожа на местоимение, общее слово или обрывок фразы; "
                               "назовите конкретный объект",
                    "reason": s_noise or o_noise}, None
        r_bad = relation_gate_reason(r)
        if r_bad:
            return {"status": "rejected_gate", "reason": r_bad,
                    "message": "отношение должно быть коротким предикатом "
                               "(например «использует», «часть_от»), а не фразой-предложением"}, None
        s_act, s_id, s_cf, s_c = self.link_entity(s_name)
        o_act, o_id, o_cf, o_c = self.link_entity(o_name)
        if "ask" in (s_act, o_act):
            return {"status": "ambiguous",
                    "message": "несколько похожих сущностей: уточните, какую имеете в виду",
                    "candidates": s_c or o_c}, None
        s_id = s_id or self._create_entity(s_name, "other")
        o_id = o_id or self._create_entity(o_name, "other")
        rel, how = self.normalize_relation(r)
        functional = self.relations[rel]["functional"] or functional
        conf = confidence * min(s_cf, o_cf)
        gate = fact_gate_reason(s_name, rel, o_name, conf)
        if gate:
            details = _gate_details(s_name, rel, o_name, gate)
            message = {
                "low_confidence": "низкая уверенность",
                "overlong_subject": f"субъект похож на предложение ({details.get('got', '?')} > "
                                    f"{details.get('limit', MAX_SUBJECT_CHARS)} символов): назовите сущность",
                "overlong_object": f"объект похож на предложение ({details.get('got', '?')} > "
                                   f"{details.get('limit', MAX_OBJECT_CHARS)} символов): сократите до сущности",
                "self_loop": "субъект и объект совпадают",
                "empty_relation": "нет отношения", "empty_entity": "пустая сущность",
                "relation_too_long": f"отношение слишком длинное ({details.get('got', '?')} > "
                                     f"{details.get('limit', MAX_RELATION_CHARS)} символов) — нужен короткий предикат",
                "relation_clause": "отношение похоже на придаточное предложение — нужен предикат",
            }.get(gate, gate)
            return {"status": "rejected_gate", "reason": gate, "confidence": round(conf, 4),
                    "message": "факт не прошёл ворота: " + message, **details}, None
        return None, (s_id, rel, o_id, conf, functional, how)

    def assert_triple(self, s_name: str, r: str, o_name: str, *, source: dict, confidence: float = 0.8,
                      functional: bool = False, valid_from: Optional[str] = None) -> dict:
        """Единая точка прямой записи факта (MCP triplex_assert). Тот же путь, что и у ingest:
        связывание сущностей (A2), нормализация отношения (A3), конфликты functional (A1),
        индекс факта. Раньше инструмент писал в журнал напрямую: сущности не связывались,
        факт не попадал в поиск до перезапуска, дубли не отсекались."""
        with self._lock:
            err, prepared = self._prepare_direct_triple(
                s_name, r, o_name, confidence=confidence, functional=functional)
            if err is not None:
                return err
            s_id, rel, o_id, conf, functional, how = prepared
            if valid_from is None and source.get("doc_id") in self.docs.docs:
                valid_from = self.docs.docs[source["doc_id"]].recorded_at
            try:
                fact = self.journal.assert_fact(s_id, rel, o_id, source=source, valid_from=valid_from,
                                                confidence=conf, functional=functional)
            except ConflictError as exc:
                return {"status": "conflict", "message": str(exc), "old_fact_id": exc.old_fact_id}
            if fact.fact_id not in self.fact_index.pos:
                v = self.encoder.embed([self._fact_embed_text(fact)])[0]
                self.fact_index.add(fact.fact_id, v)
                self.fact_lsh.add(fact.fact_id, v)
            return {"status": "ok", "fact_id": fact.fact_id, "text": self._fact_text(fact),
                    "confidence": round(fact.confidence, 4), "relation": rel, "relation_status": how}

    def _diverse_top(self, scored, k: int, by_id: dict) -> List[str]:
        """Отбор top-k без парафраз: MMR по эмбеддингам + жёсткий фильтр лексических дублей.

        Один и тот же факт из двух документов или пересказ («Нел тестирует...» /
        «Нел testing...») занимал слоты и вытеснял другие опоры при бюджете 4k.
        Дубликат не выбирается, а похожий кандидат штрафуется на 0.35 сходства.
        """
        picked: List[str] = []
        picked_vecs = []
        picked_toks = []
        remaining = list(scored)
        while remaining and len(picked) < k:
            best_i = -1
            best_val = None
            for i, (base, fid) in enumerate(remaining):
                f = by_id[fid]
                toks = set(_tokens(self._fact_embed_text(f)))
                pos = self.fact_index.pos.get(fid)
                vec = self.fact_index.mat[pos] if pos is not None else None
                dup = False
                max_cos = 0.0
                for pv, pt in zip(picked_vecs, picked_toks):
                    if toks and pt:
                        jac = len(toks & pt) / max(1, len(toks | pt))
                        if jac >= 0.8:
                            dup = True
                            break
                    if vec is not None and pv is not None:
                        cos = float(vec @ pv)
                        if cos > max_cos:
                            max_cos = cos
                        if cos >= 0.97:
                            dup = True
                            break
                if dup:
                    continue
                val = base - 0.35 * max_cos
                if best_val is None or val > best_val:
                    best_val, best_i = val, i
            if best_i < 0:
                break
            _, fid = remaining.pop(best_i)
            picked.append(fid)
            pos = self.fact_index.pos.get(fid)
            picked_vecs.append(self.fact_index.mat[pos] if pos is not None else None)
            picked_toks.append(set(_tokens(self._fact_embed_text(by_id[fid]))))
        return picked

    def _seed_ids(self, qv, allowed: set, limit: int, pool: int = 64) -> List[str]:
        """Кандидаты Stage 1. На малом корпусе — точный косинус без LSH+RRF."""
        if len(allowed) <= EXACT_SEARCH_MAX:
            return [k for k, _ in self.fact_index.topk(qv, max(1, int(limit)), allowed)]
        fl = self.fact_lsh.topk(qv, pool, allowed)
        ff = [k for k, _ in self.fact_index.topk(qv, pool, allowed)]
        return [k for k, _ in rrf([fl, ff])[:max(1, int(limit))]]

    def _relevant(self, cos: float, text_tokens: set, query_tokens: set,
                  text_lemmas: Optional[set] = None,
                  query_lemmas: Optional[set] = None) -> bool:
        """Релевантность: cos ≥ порога ИЛИ половина слов запроса есть в тексте.

        Леммы — второй шанс для падежей, которые обрезка до 5 символов не ловит.
        """
        if cos >= self.min_cos:
            return True
        if query_tokens and _overlap(query_tokens, text_tokens) >= 0.5:
            return True
        return bool(query_lemmas and text_lemmas) and _overlap(query_lemmas, text_lemmas) >= 0.5

    def _fact_cos(self, fid: str, qv) -> float:
        pos = self.fact_index.pos.get(fid)
        return float(self.fact_index.mat[pos] @ qv) if pos is not None else 0.0

    def fact_is_live(self, fid: str, at: Optional[str] = None) -> bool:
        """Факт действует сейчас: не отозван, не закрыт supersede и не истёк valid_to."""
        f = self.journal.facts.get(fid)
        if f is None or f.retracted or f.invalid_at is not None:
            return False
        now = _dt(at) if at else _dt(_now())
        return f.valid_to is None or _dt(f.valid_to) > now

    def associations(self, fact_ids, limit: int = 8) -> List[dict]:
        """Соседи сущностей фокуса в графе: контекст для голоса, не доказательство.

        Вес — уверенность соседнего факта. Факты самого фокуса и фактов с ещё
        не живыми концами не возвращаются.
        """
        seeds = {str(x) for x in (fact_ids or []) if str(x) in self.journal.facts}
        if not seeds:
            return []
        seed_entities = set()
        for fid in seeds:
            f = self.journal.facts[fid]
            seed_entities |= {f.s, f.o}
        live = [f for f in self.journal.facts.values() if self.fact_is_live(f.fact_id)]
        adj = self._adjacency(live)
        best: dict = {}
        for ent in seed_entities:
            for f in adj.get(ent, []):
                if f.fact_id in seeds or not self.fact_is_live(f.fact_id):
                    continue
                best[f.fact_id] = max(best.get(f.fact_id, 0.0), float(f.confidence))
        ranked = sorted(best.items(), key=lambda kv: (-kv[1], kv[0]))[:max(0, int(limit))]
        return [{"fact_id": fid, "text": self.fact_text(fid), "weight": round(w, 3)} for fid, w in ranked]

    def fact_text(self, fid: str) -> str:
        """Актуальный текст факта по id; для неизвестного id — сам id."""
        f = self.journal.facts.get(fid)
        return self._fact_text(f) if f is not None else fid

    def retract(self, fact_id: str, at: Optional[str] = None) -> Fact:
        with self._lock:
            return self.journal.retract(fact_id, at=at)     # KeyError для неизвестного факта

    def health(self, limit: int = 10) -> dict:
        """Диагностика качества памяти: шум, дубли, фразы-отношения, хабы.

        Ничего не меняет — только показывает, что лечит recall/чистка. Без этого
        «память стала хуже» замечается только по случайному мусору в выдаче.
        """
        limit = max(1, min(int(limit), 50))
        with self._lock:
            live = self.journal.query()
            low = [f for f in live if f.confidence < 0.35]
            clause = []
            for f in live:
                why = relation_gate_reason(f.r)
                if why:
                    clause.append({"fact_id": f.fact_id, "text": self._fact_text(f),
                                   "reason": why})
            proposed = [r for r, rec in self.relations.items() if rec.get("proposed")]
            # Near-duplicates: O(n²) по токенам, но с потолком, чтобы гигантский
            # граф не подвесил диагностику.
            pairs = []
            sample = live[:1200]
            token_sets = [(f, set(_tokens(self._fact_text(f)))) for f in sample]
            for i in range(len(token_sets)):
                f1, t1 = token_sets[i]
                if not t1:
                    continue
                for j in range(i + 1, len(token_sets)):
                    f2, t2 = token_sets[j]
                    if not t2:
                        continue
                    jac = len(t1 & t2) / max(1, len(t1 | t2))
                    if jac >= 0.8:
                        pairs.append({"a": f1.fact_id, "b": f2.fact_id,
                                      "a_text": self._fact_text(f1), "b_text": self._fact_text(f2),
                                      "similarity": round(jac, 3)})
                        if len(pairs) >= limit:
                            break
                if len(pairs) >= limit:
                    break
            degree = Counter()
            for f in live:
                degree[f.s] += 1
                degree[f.o] += 1
            hubs = [{"entity": self._ename(e), "degree": d}
                    for e, d in degree.most_common(limit)]
            noisy = sum(1 for e in self.entities.values() if e.get("noisy"))
            suggestions = []
            if clause:
                suggestions.append("есть отношения-предложения: заменяйте их короткими предикатами "
                                   "(использует, часть_от, зависит_от, создал)")
            if low:
                suggestions.append(f"фактов с уверенностью < 0.35: {len(low)} — они уже "
                                   f"исключены из recall; подтвердите или отзовите")
            if pairs:
                suggestions.append("найдены почти-дубли: объедините сущности через triplex_link")
            if len(proposed) > 20:
                suggestions.append(f"proposed-отношений: {len(proposed)} — опишите канонические "
                                   f"через triplex_define_relation и добавьте синонимы")
            return {
                "facts": {"total": len(self.journal.facts), "active": len(live),
                          "low_confidence": len(low), "disputed": len(self._disputed)},
                "low_confidence_examples": [
                    {"fact_id": f.fact_id, "text": self._fact_text(f),
                     "confidence": round(f.confidence, 3)} for f in low[:limit]],
                "relations": {"defined": len(self.relations), "proposed": len(proposed),
                              "proposed_examples": sorted(proposed)[:limit],
                              "clause_like": len(clause),
                              "clause_like_examples": clause[:limit]},
                "near_duplicates": pairs[:limit],
                "entities": {"total": len(self.entities),
                             "noisy_marked": noisy,
                             "hubs": hubs[:limit]},
                "suggestions": suggestions,
            }

    def quality(self, sample_limit: int = 300) -> dict:
        """Интегральное качество памяти 0..1 для метрик (не оценка интеллекта).

        Считается только по наблюдаемым свойствам: доля действующих записей,
        уверенность, отношения-фразы, proposed-онтология и почти-дубли.
        Нет действующих фактов — score=None: пустая память не «идеальна» и не «плоха».
        """
        with self._lock:
            live = self.journal.query()
            total_records = len(self.journal.facts)
            if not live:
                return {"score": None, "facts_active": 0, "facts_records": total_records,
                        "components": {}, "suggestions": ["память пуста: сохраните подтверждённые факты"],
                        "note": "score=None, пока нет действующих фактов"}
            n = max(1, len(live))
            low = sum(1 for f in live if f.confidence < 0.35)
            clause = sum(1 for f in live if relation_gate_reason(f.r))
            relations = max(1, len(self.relations))
            proposed = sum(1 for r in self.relations.values() if r.get("proposed"))
            sample = live[:max(1, min(int(sample_limit), 600))]
            token_sets = [set(_tokens(self._fact_text(f))) for f in sample]
            duplicate_pairs = 0
            for i in range(len(token_sets)):
                t1 = token_sets[i]
                if not t1:
                    continue
                for j in range(i + 1, len(token_sets)):
                    t2 = token_sets[j]
                    if not t2:
                        continue
                    jac = len(t1 & t2) / max(1, len(t1 | t2))
                    if jac >= 0.8:
                        duplicate_pairs += 1
                        if duplicate_pairs >= max(10, len(sample)):
                            break
                if duplicate_pairs >= max(10, len(sample)):
                    break
            active_ratio = len(live) / max(1, total_records)
            confidence = 1.0 - low / n
            relations_clean = 1.0 - clause / n
            ontology = 1.0 - proposed / relations
            uniqueness = 1.0 - min(1.0, duplicate_pairs / max(1, len(sample)))
            parts = {
                "active_ratio": round(active_ratio, 4),
                "confidence": round(confidence, 4),
                "relations_clean": round(relations_clean, 4),
                "ontology": round(ontology, 4),
                "uniqueness": round(uniqueness, 4),
            }
            weights = {"active_ratio": 0.15, "confidence": 0.25, "relations_clean": 0.25,
                       "ontology": 0.15, "uniqueness": 0.20}
            score = round(sum(parts[k] * w for k, w in weights.items()), 4)
            suggestions = []
            if low:
                suggestions.append(f"подтвердите или отзовите факты с уверенностью < 0.35: {low}")
            if clause:
                suggestions.append(f"замените отношения-фразы короткими предикатами: {clause}")
            if proposed > 20:
                suggestions.append(f"опишите канонические отношения: proposed={proposed}")
            if duplicate_pairs:
                suggestions.append(f"объедините почти-дубли через triplex_link: {duplicate_pairs}")
            return {
                "score": score,
                "facts_active": len(live),
                "facts_records": total_records,
                "components": parts,
                "counts": {"low_confidence": low, "clause_like": clause,
                           "relations_proposed": proposed, "near_duplicate_pairs": duplicate_pairs},
                "suggestions": suggestions,
                "note": "интегральное качество памяти по наблюдаемым свойствам",
            }

    def clean_noise(self, dry_run: bool = True) -> dict:
        """Разовая чистка шумных сущностей, попавших в граф до включения фильтра.

        По умолчанию только доклад (dry_run=True): журнал остаётся append-only,
        поэтому даже при реальной чистке факты не удаляются, а отзываются (I3).
        Узлы помечаются как шумные записью meta ``entity_noise`` и перестают
        участвовать в link_entity.
        """
        with self._lock:
            retracted = []
            for f in self.journal.query():
                s, o = self._ename(f.s), self._ename(f.o)
                reasons = [r for r in (noise_reason(s), noise_reason(o)) if r]
                if reasons:
                    retracted.append({"fact_id": f.fact_id, "text": self._fact_text(f),
                                      "reasons": reasons})
            marked = []
            for eid, ent in self.entities.items():
                reason = noise_reason(ent["canonical"])
                if reason and not ent.get("noisy"):
                    marked.append({"entity_id": eid, "name": ent["canonical"], "reason": reason})
            if not dry_run:
                for item in retracted:
                    self.journal.retract(item["fact_id"])
                for item in marked:
                    self._write_meta({"op": "entity_noise", "entity_id": item["entity_id"]})
            return {"dry_run": bool(dry_run), "retracted": retracted, "entities_marked": marked}

    def agent_of(self, f: Fact) -> str:
        """Агент-автор факта: из source.agent, иначе из документа-источника."""
        if f.source.get("agent"):
            return str(f.source["agent"])
        doc = self.docs.docs.get(f.source.get("doc_id"))
        return doc.agent if doc is not None else ""

    def list_facts(self, limit: int = 50) -> List[dict]:
        """Действующие факты с провенансом — для списка в интерфейсе и для других клиентов."""
        with self._lock:
            out = []
            for f in self.journal.query()[:max(1, min(int(limit), 500))]:
                out.append({"fact_id": f.fact_id, "text": self._fact_text(f),
                            "s": self._ename(f.s), "r": f.r, "o": self._ename(f.o),
                            "valid_from": f.valid_from,
                            "confidence": round(f.confidence, 3), "valid_to": f.valid_to,
                            "source": f.source, "access_count": f.access_count, "agent": self.agent_of(f)})
            return out

    def stats(self) -> dict:
        with self._lock:
            return {
                "docs": len(self.docs.docs),
                "chunks": len(self.chunk_index),
                "entities": len(self.entities),
                "entities_noisy": sum(1 for e in self.entities.values() if e.get("noisy")),
                "relations": len(self.relations),
                "relations_proposed": sum(1 for r in self.relations.values() if r["proposed"]),
                "facts_records": len(self.journal.facts),
                "facts_active": len(self.journal.query()),
                "thoughts_logged": len(self.thoughts),
                "encoder": self.encoder.name,
                "embed_model": getattr(self.encoder, "model", None),
                "embed_dim": getattr(self.encoder, "dim", None),
                "extractor": self.extractor is not None,
            }

    def _decay_thought(self, entry: dict) -> Tuple[Optional[dict], Dict[str, float]]:
        """Применить полураспад к следу мысли. Возвращает (мета, угасшая_активация)."""
        source = entry["thought"]
        elapsed = max(0.0, time.monotonic() - (entry.get("at") or 0.0))
        factor = 0.5 ** (elapsed / THOUGHT_HALF_LIFE_SEC)
        act = {fid: round(float(a) * factor, 4)
               for fid, a in (source.get("activation") or {}).items()}
        if not act or max(act.values()) < THOUGHT_CLEAR_BELOW:
            return None, {}
        meta = dict(source)
        meta["activation"] = act
        return meta, act

    def _live_thought(self, scope: str = "") -> Tuple[Optional[dict], Dict[str, float]]:
        """Живой след мысли для заданного scope; угасший удаляется."""
        entry = self._thoughts.get(scope)
        if entry is None:
            return None, {}
        meta, act = self._decay_thought(entry)
        if meta is None:
            self._thoughts.pop(scope, None)
            return None, {}
        return meta, act

    def graph(self, max_edges: int = 400, scope: str = "") -> dict:
        """Срез памяти для визуализации: сущности — узлы («нейроны»), действующие факты — связи.

        Узел появляется, когда на него ссылается хотя бы один действующий факт; created — момент
        первого факта. growth — накопительное число фактов по дням (как память росла).
        Архивные (затухшие) факты в срез не входят. Если фактов больше max_edges — берутся свежие.
        """
        with self._lock:
            now = _now()
            t = _dt(now)
            active = self.journal.query(as_of=now)
            alive = [f for f in active if not self.is_archived(f, t)]
            alive.sort(key=lambda f: f.recorded_at, reverse=True)
            shown = alive[:max_edges]

            nodes: Dict[str, dict] = {}

            def node(key: str) -> dict:
                if key not in nodes:
                    ent = self.entities.get(key)
                    nodes[key] = {"id": key, "label": ent["canonical"] if ent else key,
                                  "type": ent["type"] if ent else None, "degree": 0,
                                  "created": None, "linked": ent is not None, "activation": 0.0}
                return nodes[key]

            thought, active_now = self._live_thought(scope)

            def edge_strength(f: Fact) -> float:
                # Собственный вес ребра без текущего запроса (кью-множитель = 1).
                return round(activation_layer.edge_weight(self, f, t, 1.0), 3)

            edges = []
            for f in shown:
                a, b = node(f.s), node(f.o)
                imp = float(active_now.get(f.fact_id, 0.0))
                for n in (a, b):
                    n["degree"] += 1
                    n["activation"] = round(n.get("activation", 0.0) + imp, 3)
                    if n["created"] is None or f.recorded_at < n["created"]:
                        n["created"] = f.recorded_at
                edges.append({"id": f.fact_id, "source": f.s, "target": f.o, "label": f.r,
                              "confidence": round(f.confidence, 3), "recorded_at": f.recorded_at,
                              "access_count": f.access_count,
                              "boost": round(activation_layer.effective_boost(f, t), 3),
                              "weight": edge_strength(f), "activation": round(imp, 3)})

            per_day: Dict[str, int] = {}
            for f in active:
                day = f.recorded_at[:10]
                per_day[day] = per_day.get(day, 0) + 1
            total = 0
            growth = []
            for day in sorted(per_day):
                total += per_day[day]
                growth.append({"day": day, "facts": total})

            thought_meta = None
            if thought:
                # Legacy-проекция (path — список id) остаётся для старых клиентов;
                # Phase4+ добавляет все пути, альтернативы и сигналы для карты.
                path_ids = [line["fact_id"] for line in thought.get("path", [])
                            if line.get("fact_id")]
                paths = [p for p in (thought.get("paths") or [])
                         if isinstance(p, dict) and p.get("ids")]
                if not paths and path_ids:
                    paths = [{"ids": path_ids, "score": 0.0, "reason": "primary",
                              "activation": 0.0}]
                # Открытые вопросы приходят текстом; для «призрачных» рёбер
                # сопоставляем их с фактами, реально попавшими в срез графа.
                open_ids: List[str] = []
                for question in (thought.get("open_questions") or []):
                    for f in shown:
                        if self._fact_text(f) == question:
                            if f.fact_id not in open_ids:
                                open_ids.append(f.fact_id)
                            break
                thought_meta = {
                    "thought_id": thought.get("thought_id"),
                    "status": thought.get("status"),
                    "query": thought.get("query"),
                    "goal": thought.get("goal"),
                    "path_length": thought.get("path_length", 0),
                    "path": path_ids,
                    # Phase4+
                    "subgoals": list(thought.get("subgoals") or []),
                    "paths": paths,
                    "alternatives": list(thought.get("alternatives") or []),
                    "open_questions": list(thought.get("open_questions") or []),
                    "open_fact_ids": open_ids,
                    "conflicts": [c for c in (thought.get("conflicts") or [])
                                  if isinstance(c, dict) and c.get("fact_ids")],
                }

            return {
                "as_of": now,
                "nodes": list(nodes.values()),
                "edges": edges,
                "truncated": len(alive) > len(shown),
                "totals": {"entities": len(self.entities), "facts": len(active),
                           "alive": len(alive), "relations": len(self.relations)},
                "growth": growth,
                "thought": thought_meta,
            }
