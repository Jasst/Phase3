# -*- coding: utf-8 -*-
"""Фильтр шумных сущностей для графа памяти.

Местоимения, общие слова и обрывки фраз не должны становиться узлами: они
склеивают несвязанные факты и портят активацию (пути идут через «ты», «вещь»,
«на основе моего запроса»). Проверка ставится на всех точках записи:
extract → ingest → assert_triple, плюс разовая чистка уже существующего графа.

Правило здесь простое: в граф попадает только то, что можно процитировать
как отдельный объект. Собственное имя или технический токен после предлога
(«в Dome», «с Gemma 4») — объект; «на основе моего запроса» — нет.
"""
from __future__ import annotations

from typing import Iterable, Optional

NOISE_ENTITY_NAMES = frozenset({
    # русские местоимения и общие слова
    "я", "ты", "вы", "мы", "он", "она", "оно", "они", "это", "то", "эта", "тот", "те",
    "меня", "тебя", "себя", "мне", "тебе", "себе", "мой", "твой", "наш", "ваш",
    "кто", "что", "кого", "чего", "кому", "чему", "ним", "ней", "них",
    "вещь", "вещи", "штука", "штуки", "предмет", "предметы",
    "инструменты", "инструмент", "одежда", "одежду", "объект", "объекты",
    "вопрос", "вопросы", "ответ", "ответы", "запрос", "запросы", "результат",
    "результаты", "пример", "примеры", "случай", "ситуация", "часть",
    # английские двойники — память смешанная, исследователи тоже пишут по-английски
    "i", "you", "he", "she", "it", "we", "they", "this", "that", "these", "those",
    "me", "him", "her", "us", "them", "myself", "itself", "thing", "things", "stuff",
    "instruments", "tools", "clothes", "question", "answer", "request", "result", "example",
})

# Обрывок фразы начинается с предлога/союза и НЕ содержит собственного имени
# или технического токена в остатке.
_FRAGMENT_LEAD = frozenset({
    "на", "в", "во", "с", "со", "по", "для", "из", "к", "ко", "от", "о", "об", "у",
    "при", "про", "за", "до", "после", "через", "без", "и", "а", "но", "да",
})
_SUBSTANTIVE = frozenset("-_./:\\")


def _is_substantive(token: str) -> bool:
    """Собственное имя, число или технический идентификатор среди слов обрывка."""
    return (token[:1].isupper() or any(ch.isdigit() for ch in token)
            or any(ch in _SUBSTANTIVE for ch in token))


def noise_reason(name: str, extra_names: Optional[Iterable[str]] = None) -> str:
    """Вернуть причину шума ('' — не шум): empty | generic | fragment.

    ``extra_names`` — проектный стоп-лист, который можно передать без изменения
    глобального набора (например, имена агентов-посредников в конкретном графе).
    """
    raw = (name or "").strip()
    low = raw.lower()
    if not low:
        return "empty"
    extras = {str(x).strip().lower() for x in (extra_names or ()) if str(x).strip()}
    if low in NOISE_ENTITY_NAMES or low in extras:
        return "generic"
    words = raw.split()
    lowered = low.split()
    if len(words) > 1 and lowered[0] in _FRAGMENT_LEAD:
        if not any(_is_substantive(w) for w in words[1:]):
            return "fragment"
    return ""


def is_noise_entity(name: str, extra_names: Optional[Iterable[str]] = None) -> bool:
    """True для имён, которые не должны стать сущностями графа."""
    return bool(noise_reason(name, extra_names))


# ---------- ворота факта ----------
# Фильтр сущностей ловит «ты» и обрывки, но не ловит мусор целиком: факт с
# уверенностью 0.2 или с субъектом-предложением раньше записывался в журнал.
# Ворота стоят ПЕРЕД записью факта и проверяют то, что можно проверить без модели.

MIN_FACT_CONFIDENCE = 0.35   # ниже — экстракция сама сомневается, в граф не пишем
MAX_SUBJECT_CHARS = 60       # имя сущности, а не предложение
MAX_OBJECT_CHARS = 100

# Отношение — это предикат («использует», «часть_от»), а не пересказ предложения.
# В живом графе большинство proposed-рёбер оказались целыми фразами («проверяет
# журнал мыслей только когда»), из-за чего пропадают транзитивность, обратные
# связи и functional-выводы. Длинные и придаточные фразы не пропускаем.
MAX_RELATION_CHARS = 60
MAX_RELATION_WORDS = 8
_CLAUSE_MARKERS = frozenset({
    "который", "которая", "которое", "которые", "которого", "которой",
    "которых", "которым", "которую", "которым", "когда", "если", "чтобы",
    "потому", "поэтому", "также", "однако",
})


def relation_gate_reason(r: str) -> str:
    """Причина забраковать отношение как фразу-предложение, или '' (пропустить).

    Коды: empty_relation | relation_too_long | relation_clause.
    """
    text = " ".join((r or "").strip().split())
    if not text:
        return "empty_relation"
    words = [w.strip(".,;:()\"'") for w in text.lower().replace("_", " ").split()]
    if len(text) > MAX_RELATION_CHARS or len(words) > MAX_RELATION_WORDS:
        return "relation_too_long"
    if any(w in _CLAUSE_MARKERS for w in words if w):
        return "relation_clause"
    return ""


def fact_gate_reason(s: str, r: str, o: str, confidence: Optional[float], *,
                     min_confidence: float = MIN_FACT_CONFIDENCE) -> str:
    """Причина отказа в записи факта или '' (пропустить).

    Коды: low_confidence | empty_relation | relation_too_long | relation_clause |
    empty_entity | self_loop | overlong_subject | overlong_object.
    """
    if confidence is not None and float(confidence) < float(min_confidence):
        return "low_confidence"
    if not (r or "").strip():
        return "empty_relation"
    r_bad = relation_gate_reason(r)
    if r_bad:
        return r_bad
    s_n = " ".join((s or "").lower().split())
    o_n = " ".join((o or "").lower().split())
    if not s_n or not o_n:
        return "empty_entity"
    if s_n == o_n:
        return "self_loop"
    if len(s_n) > MAX_SUBJECT_CHARS:
        return "overlong_subject"
    if len(o_n) > MAX_OBJECT_CHARS:
        return "overlong_object"
    return ""
