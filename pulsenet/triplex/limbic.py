# -*- coding: utf-8 -*-
"""Лимбический слой: аффект, который меняется от реакции пользователя и исходов мыслей.

Не модель эмоций и не чувства. Это несколько числовых сигналов, которые:

* реагируют на сообщения пользователя (тон, вопросы, восклицания) — интерактивность;
* реагируют на исходы (принято / отвергнуто / конфликт / пробел в памяти);
* затухают к базовому уровню со временем (полупериод ``half_life_min``);
* сохраняются по пользователю и влияют только на подачу: широту фокуса и тон
  речи. Аффект сам по себе никогда не становится фактом и не попадает в доказательства.

Лексиконы маленькие и явные: их легко поправить, а результат объясним.
"""
from __future__ import annotations

import json
import math
import os
import re
import threading
import time
from dataclasses import asdict, dataclass
from typing import Dict, Optional

_SAFE_UID = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_WORD = re.compile(r"[a-zа-яё]+", re.IGNORECASE)

POSITIVE = frozenset({"спасибо", "отлично", "круто", "супер", "здорово", "нравится", "класс",
                      "хорошо", "понятно", "да", "молодец", "умница", "thanks", "great", "good", "nice"})
NEGATIVE = frozenset({"нет", "неправильно", "плохо", "ошибка", "ошибаешься", "бред", "не так",
                      "ужасно", "глупо", "не работает", "wrong", "bad", "broken", "no"})
PROBE = frozenset({"почему", "зачем", "как", "что", "кто", "где", "когда", "why", "how", "what", "who"})

BASELINE = {"valence": 0.1, "arousal": 0.3, "certainty": 0.5, "curiosity": 0.5}
_STEP = {"valence": 0.25, "arousal": 0.2, "certainty": 0.2, "curiosity": 0.2}


def _clamp(x: float, lo: float = -1.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


@dataclass
class Affect:
    valence: float = BASELINE["valence"]     # -1 … 1: тон диалога
    arousal: float = BASELINE["arousal"]     # 0 … 1: насколько активна система
    certainty: float = BASELINE["certainty"]  # 0 … 1: доверие к собственным путям
    curiosity: float = BASELINE["curiosity"]  # 0 … 1: интерес к пробелам в памяти
    updated: float = 0.0                      # unix time последнего обновления

    def clone(self) -> "Affect":
        return Affect(**asdict(self))


class LimbicState:
    """Аффект одного пользователя. Потокобезопасен, время можно подменить для тестов."""

    def __init__(self, half_life_min: float = 30.0, clock=time.time, state: Optional[Affect] = None):
        self.half_life_min = max(1.0, float(half_life_min))
        self._clock = clock
        self._lock = threading.RLock()
        self._state = state or Affect(updated=clock())

    # ---- время ----

    def _decay(self, now: float) -> None:
        """Тянем значения к базовым с полупериодом half_life_min."""
        dt_min = max(0.0, (now - (self._state.updated or now)) / 60.0)
        if dt_min <= 0:
            self._state.updated = now
            return
        keep = 0.5 ** (dt_min / self.half_life_min)
        for k, base in BASELINE.items():
            v = getattr(self._state, k)
            setattr(self._state, k, base + (v - base) * keep)
        self._state.updated = now

    def current(self) -> Affect:
        with self._lock:
            self._decay(self._clock())
            return self._state.clone()

    # ---- реакции ----

    def _bump(self, **deltas: float) -> None:
        self._decay(self._clock())
        for k, d in deltas.items():
            if k == "valence":
                self._state.valence = _clamp(self._state.valence + d)
            else:
                setattr(self._state, k, _clamp(getattr(self._state, k) + d, 0.0, 1.0))

    def observe_user(self, text: str) -> dict:
        """Реакция на сообщение пользователя. Возвращает, что изменилось (для отладки)."""
        raw = str(text or "")
        words = _WORD.findall(raw.lower())
        if not words:
            return {}
        pos = sum(1 for w in words if w in POSITIVE)
        neg = sum(1 for w in words if w in NEGATIVE)
        probes = sum(1 for w in words if w in PROBE) + raw.count("?")
        excl = raw.count("!")
        deltas = {
            "valence": _STEP["valence"] * math.tanh(pos - neg),
            "arousal": _STEP["arousal"] * min(1.0, 0.25 * (excl + (1 if (pos or neg) else 0))),
            "curiosity": _STEP["curiosity"] * min(1.0, 0.5 * probes),
        }
        with self._lock:
            self._bump(**deltas)
        return {k: round(v, 3) for k, v in deltas.items()}

    def observe_outcome(self, kind: str, weight: float = 1.0) -> None:
        """Исход мысли или голоса: accepted | rejected | conflict | gap | confirmed."""
        w = float(weight)
        table = {
            "accepted": {"valence": 0.2, "certainty": 0.2},
            "rejected": {"valence": -0.2, "certainty": -0.25},
            "conflict": {"arousal": 0.2, "certainty": -0.15, "valence": -0.05},
            "gap": {"curiosity": 0.2},
            "confirmed": {"certainty": 0.15},
        }
        deltas = table.get(kind)
        if not deltas:
            return
        with self._lock:
            self._bump(**{k: v * w for k, v in deltas.items()})

    # ---- как это влияет на подачу ----

    def tone(self) -> dict:
        """Подсказки для голоса. Никаких фактов — только манера речи."""
        a = self.current()
        if a.certainty < 0.35:
            style = "осторожно"
        elif a.certainty > 0.7 and a.arousal < 0.5:
            style = "уверенно"
        else:
            style = "спокойно"
        return {
            "style": style,
            "hedge": a.certainty < 0.5,           # оговаривать неопределённость
            "ask_question": a.curiosity > 0.6,     # спросить о пробеле
            "brevity": "кратко" if a.arousal > 0.7 else "обычно",
            "warmth": round((a.valence + 1.0) / 2.0, 3),
            "breadth": round(0.5 + 0.5 * a.curiosity, 3),  # сколько ассоциаций брать в фокус
        }

    # ---- хранение ----

    def to_dict(self) -> dict:
        return asdict(self.current())

    @classmethod
    def from_dict(cls, data: dict, **kw) -> "LimbicState":
        allowed = {k: float(data[k]) for k in ("valence", "arousal", "certainty", "curiosity", "updated")
                   if k in data}
        return cls(state=Affect(**allowed), **kw)


class LimbicStore:
    """Состояние по пользователям: ``<root>/affect/<uid>.json``."""

    def __init__(self, root: str, half_life_min: float = 30.0, clock=time.time):
        self.root = os.path.abspath(root)
        self.half_life_min = half_life_min
        self._clock = clock
        self._cache: Dict[str, LimbicState] = {}
        self._lock = threading.RLock()

    def _path(self, uid: str) -> str:
        if not _SAFE_UID.match(uid or ""):
            raise ValueError("некорректный uid для аффекта")
        return os.path.join(self.root, "affect", f"{uid}.json")

    def for_uid(self, uid: Optional[str]) -> LimbicState:
        key = (uid or "").strip() or "shared"
        with self._lock:
            if key in self._cache:
                return self._cache[key]
            path = self._path(key)
            state = None
            if os.path.isfile(path):
                try:
                    with open(path, "r", encoding="utf-8") as fh:
                        state = LimbicState.from_dict(json.load(fh), half_life_min=self.half_life_min,
                                                      clock=self._clock)
                except (OSError, ValueError, TypeError):
                    state = None
            if state is None:
                state = LimbicState(self.half_life_min, self._clock)
            self._cache[key] = state
            return state

    def save(self, uid: Optional[str]) -> None:
        key = (uid or "").strip() or "shared"
        state = self.for_uid(key)
        path = self._path(key)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(state.to_dict(), fh, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
