# -*- coding: utf-8 -*-
"""M3-слой: несколько потоков рассуждения + третье мнение + внешняя оценка.

Идея пользователя («две модели обсуждают, третья делает вывод») реализуется как
debate: адвокат строит ответ, критик ищет ошибки, арбитр синтезирует. Но важна
не форма, а математика:

* **Разнообразие** потоков измеряется (Jaccard), и при корреляции вводится
  эффективное число потоков. Три копии одной модели, повторяющие друг друга,
  не дают трёх мнений — это записывается предупреждением.
* **Выбор** делает либо внешний верификатор (`judge`), либо арбитр/медоид.
  Самооценка модели ограничена `self_opinion_cap` и **никогда** не выбирает ответ.
* **Уверенность** — это либо балл верификатора, либо согласие потоков. Она
  пишется в эпизод, чтобы потом считался Brier: предсказание против исхода.

Это не «сознание». Это измеримый ансамбль с калибровкой; эмерджентность из него
не следует и здесь не проверяется.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Callable, Dict, List, Optional, Sequence

_TOKEN = re.compile(r"[0-9a-zа-яё]{3,}", re.IGNORECASE)

DEFAULT_SELF_OPINION_CAP = 0.1


def tokens(text: str) -> set:
    return set(_TOKEN.findall(str(text or "").lower()))


def jaccard(a: str, b: str) -> float:
    ta, tb = tokens(a), tokens(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def diversity(texts: Sequence[str]) -> float:
    """1 - средняя попарная похожесть. 0 — все потоки одинаковы, 1 — не пересекаются."""
    if len(texts) < 2:
        return 0.0
    pairs, total = 0, 0.0
    for i in range(len(texts)):
        for j in range(i + 1, len(texts)):
            total += jaccard(texts[i], texts[j])
            pairs += 1
    return round(1.0 - (total / pairs), 4) if pairs else 0.0


def _medoid(texts: Sequence[str]) -> int:
    if len(texts) <= 1:
        return 0
    best, best_score = 0, -1.0
    for i, text in enumerate(texts):
        score = sum(jaccard(text, other) for j, other in enumerate(texts) if j != i)
        if score > best_score:
            best, best_score = i, score
    return best


def _clamp(value: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, float(value)))


def _normalize_scores(scores: Optional[Sequence[float]], n: int) -> Optional[List[float]]:
    if scores is None:
        return None
    out: List[float] = []
    for i in range(n):
        try:
            out.append(_clamp(scores[i]))
        except (IndexError, TypeError, ValueError):
            out.append(0.5)
    return out


@dataclass
class Sample:
    role: str
    text: str
    index: int = 0

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class Decision:
    question: str
    samples: List[dict] = field(default_factory=list)
    scores: List[float] = field(default_factory=list)
    chosen_index: int = 0
    chosen: str = ""
    confidence: float = 0.0
    agreement: float = 0.0
    diversity: float = 0.0
    effective_streams: float = 1.0
    selected_by: str = "medoid"
    self_opinion: float = 0.0
    warnings: List[str] = field(default_factory=list)
    positive: str = ""
    negative: str = ""
    verdict: str = ""
    prior: str = ""

    def as_dict(self) -> dict:
        return asdict(self)


def decide(question: str, samples: Sequence[Sample], scores: Optional[Sequence[float]] = None,
           prefer_index: Optional[int] = None, self_opinion: float = 0.0,
           self_opinion_cap: float = DEFAULT_SELF_OPINION_CAP) -> Decision:
    """Свести потоки в один вывод. `scores` — внешний верификатор, а не мнение модели."""
    texts = [str(s.text or "").strip() for s in samples]
    n = len(texts)
    if n == 0:
        return Decision(question=question, warnings=["нет потоков: нечего сводить"],
                        prior="")
    norm_scores = _normalize_scores(scores, n)
    if norm_scores is not None:
        chosen = max(range(n), key=lambda i: (norm_scores[i], _medoid(texts) == i))
        selected_by = "verifier"
        confidence = norm_scores[chosen]
    else:
        if prefer_index is not None and 0 <= int(prefer_index) < n:
            chosen = int(prefer_index)
            selected_by = "arbiter"
        else:
            chosen = _medoid(texts)
            selected_by = "medoid"
        confidence = 0.0

    agree = [jaccard(texts[chosen], t) for i, t in enumerate(texts) if i != chosen]
    agreement = round(sum(agree) / len(agree), 4) if agree else 1.0
    div = diversity(texts)
    effective = round(1.0 + (n - 1) * div, 3)

    if norm_scores is None:
        confidence = round(agreement, 4)

    cap = _clamp(self_opinion_cap, 0.0, 0.5)
    self_capped = min(max(float(self_opinion or 0.0), 0.0), cap)

    warnings: List[str] = []
    if norm_scores is None:
        warnings.append("оценка без внешнего верификатора: это мнение, а не проверка")
    if n >= 3 and effective < 1.6:
        warnings.append(f"потоки коррелированы: эффективных потоков {effective} из {n}")
    if n > 1 and agreement < 0.4:
        warnings.append(f"нет согласия: расхождение потоков (agreement={agreement})")
    if float(self_opinion or 0.0) > cap:
        warnings.append(f"самооценка ограничена сверху {cap}")
    if len(texts[chosen]) < 40:
        warnings.append("слишком короткий вывод — проверь вручную")

    prior = (f"Предварительный вывод ({selected_by}, уверенность {confidence:.2f}, "
             f"согласие {agreement:.2f}): {texts[chosen][:400]}")
    if warnings:
        prior += "\nОграничения: " + "; ".join(warnings)

    return Decision(
        question=question, samples=[s.as_dict() for s in samples],
        scores=norm_scores or [], chosen_index=chosen, chosen=texts[chosen],
        confidence=round(float(confidence), 4), agreement=agreement, diversity=div,
        effective_streams=effective, selected_by=selected_by, self_opinion=self_capped,
        warnings=warnings, prior=prior)


def run_debate(question: str,
               advocate: Callable[[str], str],
               critic: Callable[[str, str], str],
               arbiter: Callable[[str, str, str], str],
               judge: Optional[Callable[[str, List[str]], Sequence[float]]] = None,
               self_opinion: float = 0.0,
               self_opinion_cap: float = DEFAULT_SELF_OPINION_CAP) -> Decision:
    """Адвокат → критик (видит адвоката) → арбитр (видит обоих) → вывод.

    Порядок важен: критик обязан отвечать на конкретный тезис, а арбитр — решать
    между двумя, а не генерировать третью независимую версию.
    """
    positive = str(advocate(question) or "").strip()
    negative = str(critic(question, positive) or "").strip()
    verdict = str(arbiter(question, positive, negative) or "").strip()
    samples = [Sample("advocate", positive, 0), Sample("critic", negative, 1),
               Sample("arbiter", verdict, 2)]
    scores = judge(question, [positive, negative, verdict]) if judge else None
    decision = decide(question, samples, scores=scores,
                      prefer_index=2 if judge is None else None,
                      self_opinion=self_opinion, self_opinion_cap=self_opinion_cap)
    decision.positive = positive
    decision.negative = negative
    decision.verdict = verdict
    return decision


def self_consistency(question: str, sampler: Callable[[str], str], n: int = 3,
                     judge: Optional[Callable[[str, List[str]], Sequence[float]]] = None,
                     self_opinion: float = 0.0) -> Decision:
    """N независимых прогонов одного вопроса; выбор по верификатору или большинству."""
    n = max(1, min(int(n), 9))
    samples = [Sample(f"stream-{i + 1}", str(sampler(question) or "").strip(), i) for i in range(n)]
    scores = judge(question, [s.text for s in samples]) if judge else None
    return decide(question, samples, scores=scores, self_opinion=self_opinion)


def as_system_block(decision: Decision, max_chars: int = 700) -> str:
    """Компактный блок для промпта: вывод + ограничения, без простыни рассуждений."""
    text = decision.prior if decision.prior else (
        f"Предварительный вывод (уверенность {decision.confidence:.2f}): {decision.chosen}")
    if decision.warnings:
        text += "\nНе считай это доказанным: " + "; ".join(decision.warnings[:3])
    return text[:max_chars]
