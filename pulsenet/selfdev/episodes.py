# -*- coding: utf-8 -*-
"""Эпизоды опыта: единица кредит-ассайнмента, а не «ещё одна память».

Один ход = одна строка `episodes.jsonl`. В строке — что спросили, какую мысль
использовали, какие факты и навыки, чем закончилось и **каким сигналом** это
подтверждено. Сигналы делятся на внешние (пользователь, тесты, среда, инструменты)
и собственные (модель). Собственные сигналы записываются для аудита, но никогда
не участвуют в продвижении навыков — иначе система подкрепляет сама себя.

Файл append-only: сигнал, пришедший позже, — отдельная строка `type: signal`.
Чтение применяет сигналы к эпизоду, поэтому история остаётся неизменной.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from collections import Counter
from dataclasses import asdict, dataclass, field
from typing import Dict, Iterable, List, Optional

# uid веб-пользователя: u1, owner, local_user. Пустая строка — общий журнал.
_SAFE_UID = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")

# Вес источника сигнала. Модель — 0: её «мне кажется, получилось» не доказательство.
SOURCE_WEIGHT = {
    "user": 1.0,      # пользователь подтвердил/принял
    "tests": 1.0,     # тесты, eval, проверяемый результат
    "test": 1.0,      # алиас MCP
    "eval": 1.0,      # алиас MCP
    "env": 0.75,      # среда: файл/сервис реально существует
    "document": 0.75, # внешний документ/артефакт
    "tools": 0.25,    # инструмент отработал — слабое, но внешнее свидетельство
    "tool_result": 0.25,  # алиас MCP
    "model": 0.0,     # самооценка модели
    "self": 0.0,
}
EXTERNAL_SOURCES = frozenset(SOURCE_WEIGHT) - {"model", "self"}
OUTCOMES = ("accepted", "partial", "rejected", "error", "unknown")
_OUTCOME_TARGET = {"accepted": 1.0, "partial": 0.5, "rejected": 0.0}


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


_SEARCH_WORD = re.compile(r"[a-zа-яё0-9_]+", re.IGNORECASE)


def _search_tokens(text: str) -> set:
    """Грубые корни для сравнения задач: обрезаем длинные слова до 5 символов."""
    out = set()
    for tok in _SEARCH_WORD.findall((text or "").lower()):
        if len(tok) <= 2:
            continue
        out.add(tok if len(tok) <= 5 else tok[:5])
    return out


def _uid_key(uid: Optional[str]) -> str:
    value = (uid or "").strip() or "shared"
    if not _SAFE_UID.match(value):
        raise ValueError("некорректный uid для журнала эпизодов")
    return value


@dataclass
class Episode:
    """Один ход агента. `policy` — снимок ручек, которые могли повлиять на исход."""

    episode_id: str = ""
    uid: str = ""
    chat_id: str = ""
    task_id: str = ""
    ts: str = ""
    task: str = ""
    answer_chars: int = 0
    thought_id: str = ""
    fact_ids: List[str] = field(default_factory=list)
    skills_used: List[str] = field(default_factory=list)
    tools: List[str] = field(default_factory=list)
    policy: Dict[str, object] = field(default_factory=dict)
    outcome: str = "unknown"
    stop_reason: str = ""
    failures: int = 0
    gaps: List[dict] = field(default_factory=list)
    confidence: float = 0.0          # предсказанная вероятность успеха (для Brier)
    signals: List[dict] = field(default_factory=list)

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class Signal:
    source: str
    valence: float
    note: str = ""

    def __post_init__(self) -> None:
        if self.source not in SOURCE_WEIGHT:
            raise ValueError(f"неизвестный источник сигнала: {self.source}")
        self.valence = max(-1.0, min(1.0, float(self.valence)))

    def as_dict(self) -> dict:
        return {"source": self.source, "valence": round(self.valence, 3),
                "note": str(self.note)[:300], "ts": _now()}


def credit(episode: Episode) -> float:
    """Взвешенная валентность: только внешние сигналы дают ненулевой вклад."""
    total = 0.0
    for sig in episode.signals or []:
        total += SOURCE_WEIGHT.get(str(sig.get("source")), 0.0) * float(sig.get("valence") or 0.0)
    return round(total, 4)


def outcome_from_credit(value: float, failures: int = 0) -> str:
    if failures > 0 and value <= 0:
        return "error"
    if value >= 0.5:
        return "accepted"
    if value <= -0.5:
        return "rejected"
    if value > 0 or value < 0:
        return "partial"
    return "unknown"


class EpisodeStore:
    """Append-only журнал эпизодов пользователя (или общий, если uid пуст)."""

    def __init__(self, root: str, uid: Optional[str] = ""):
        self.root = os.path.abspath(root)
        self.uid = _uid_key(uid)
        self.path = os.path.join(self.root, "users", self.uid, "episodes.jsonl")
        self._lock = threading.RLock()

    # ---------- запись ----------

    def _ensure(self) -> None:
        os.makedirs(os.path.dirname(self.path), exist_ok=True)

    def _append_line(self, row: dict) -> None:
        self._ensure()
        line = json.dumps(row, ensure_ascii=False, sort_keys=True)
        with self._lock:
            with open(self.path, "a", encoding="utf-8", newline="\n") as fh:
                fh.write(line + "\n")
                fh.flush()

    def append(self, episode: Episode) -> str:
        """Записать эпизод; возвращает id (генерируется, если не задан)."""
        ep = episode
        ep.uid = ep.uid or self.uid
        ep.ts = ep.ts or _now()
        if ep.outcome not in OUTCOMES:
            ep.outcome = "unknown"
        if not ep.episode_id:
            seed = f"{ep.uid}:{ep.ts}:{ep.task[:80]}:{os.getpid()}:{time.time_ns()}"
            ep.episode_id = "e-" + hashlib.sha1(seed.encode("utf-8")).hexdigest()[:12]
        row = ep.as_dict()
        row["type"] = "episode"
        self._append_line(row)
        return ep.episode_id

    def add_signal(self, episode_id: str, source: str, valence: float, note: str = "") -> dict:
        """Добавить внешний (или собственный) сигнал к уже записанному эпизоду."""
        sig = Signal(source=source, valence=valence, note=note)
        self._append_line({"type": "signal", "episode_id": str(episode_id), **sig.as_dict()})
        return {"status": "recorded", "episode_id": episode_id, **sig.as_dict()}

    def set_outcome(self, episode_id: str, outcome: str, *, stop_reason: str = "",
                    thought_id: str = "", fact_ids: Optional[List[str]] = None,
                    skills_used: Optional[List[str]] = None, note: str = "") -> dict:
        """Зафиксировать исход эпизода отдельной append-only строкой."""
        outcome = str(outcome or "unknown")
        if outcome not in OUTCOMES:
            outcome = "unknown"
        row = {"type": "outcome", "episode_id": str(episode_id), "outcome": outcome, "ts": _now()}
        if stop_reason:
            row["stop_reason"] = str(stop_reason)[:200]
        if thought_id:
            row["thought_id"] = str(thought_id)
        if fact_ids:
            row["fact_ids"] = [str(x) for x in fact_ids][:20]
        if skills_used:
            row["skills_used"] = [str(x) for x in skills_used][:20]
        if note:
            row["note"] = str(note)[:300]
        self._append_line(row)
        return {"status": "recorded", "episode_id": episode_id, "outcome": outcome}

    # ---------- чтение ----------

    def _load(self) -> Dict[str, Episode]:
        out: Dict[str, Episode] = {}
        if not os.path.isfile(self.path):
            return out
        allowed = set(Episode.__dataclass_fields__.keys())
        with self._lock:
            with open(self.path, "r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        row = json.loads(line)
                    except json.JSONDecodeError:
                        continue          # битая строка не должна ронять весь журнал
                    kind = row.pop("type", "episode")
                    if kind == "episode":
                        eid = str(row.get("episode_id") or "")
                        if not eid:
                            continue
                        row.setdefault("signals", [])
                        row["signals"] = list(row.get("signals") or [])
                        clean = {k: v for k, v in row.items() if k in allowed}
                        out[eid] = Episode(**clean)
                    elif kind == "signal":
                        eid = str(row.get("episode_id") or "")
                        ep = out.get(eid)
                        if ep is not None:
                            ep.signals.append({"source": row.get("source"), "valence": row.get("valence"),
                                               "note": row.get("note", ""), "ts": row.get("ts", "")})
                    elif kind == "outcome":
                        eid = str(row.get("episode_id") or "")
                        ep = out.get(eid)
                        if ep is not None:
                            outcome = str(row.get("outcome") or "").strip()
                            if outcome in OUTCOMES:
                                ep.outcome = outcome
                            if row.get("stop_reason"):
                                ep.stop_reason = str(row["stop_reason"])[:200]
                            if row.get("thought_id"):
                                ep.thought_id = str(row["thought_id"])
                            if row.get("fact_ids"):
                                ep.fact_ids = list(dict.fromkeys(ep.fact_ids + [str(x) for x in (row.get("fact_ids") or [])]))[:20]
                            if row.get("skills_used"):
                                ep.skills_used = list(dict.fromkeys(ep.skills_used + [str(x) for x in (row.get("skills_used") or [])]))[:20]
                            if row.get("note"):
                                # note is informational; keep in signals-like trail? no, just ignore
                                pass
        return out

    def all(self) -> List[Episode]:
        items = list(self._load().values())
        items.sort(key=lambda e: e.ts)
        return items

    def recent(self, limit: int = 20) -> List[Episode]:
        limit = max(1, int(limit))
        return self.all()[-limit:]

    def search(self, query: str, limit: int = 5, min_score: float = 0.15) -> List[dict]:
        """Похожие прошлые эпизоды по лексическому пересечению задачи/цели.

        Без модели и эмбеддингов: журнал маленький, а ценность в том, чтобы
        triplex_task_begin сразу напоминал, что уже пробовали и чем это кончилось
        (включая провалы — они полезнее успехов).
        """
        q = _search_tokens(query)
        if not q:
            return []
        scored = []
        for ep in self.all():
            text = " ".join([ep.task or "", str(ep.policy.get("goal") or ""),
                             str(ep.policy.get("query") or "")])
            t = _search_tokens(text)
            if not t:
                continue
            score = len(q & t) / max(1, len(q))
            if score < float(min_score):
                continue
            notes = [str(s.get("note") or "") for s in (ep.signals or []) if s.get("note")]
            scored.append({
                "episode_id": ep.episode_id,
                "ts": ep.ts,
                "task": ep.task,
                "outcome": ep.outcome,
                "credit": round(credit(ep), 3),
                "score": round(score, 3),
                "thought_id": ep.thought_id,
                "skills_used": list(ep.skills_used[:8]),
                "fact_ids": list(ep.fact_ids[:8]),
                "stop_reason": ep.stop_reason,
                "notes": notes[:3],
            })
        # При равном score — свежие выше.
        scored.sort(key=lambda r: (-r["score"], r["ts"]))
        return scored[:max(1, int(limit))]

    def get(self, episode_id: str) -> Optional[Episode]:
        return self._load().get(str(episode_id))

    # ---------- сводка ----------

    def stats(self) -> dict:
        items = self.all()
        by_source: Counter = Counter()
        self_count = external_count = 0
        credits: List[float] = []
        brier_rows: List[float] = []
        for ep in items:
            credits.append(credit(ep))
            for sig in ep.signals or []:
                source = str(sig.get("source") or "")
                by_source[source] += 1
                if SOURCE_WEIGHT.get(source, 0.0) > 0:
                    external_count += 1
                else:
                    self_count += 1
            target = _OUTCOME_TARGET.get(ep.outcome)
            # Исход мог не знать сам ход, но его знает внешний сигнал: не терять
            # калибровку только из-за того, что outcome записан как unknown.
            if target is None and ep.signals:
                target = _OUTCOME_TARGET.get(outcome_from_credit(credit(ep)))
            if target is not None and 0.0 < float(ep.confidence) <= 1.0:
                brier_rows.append((float(ep.confidence) - target) ** 2)
        total_signals = self_count + external_count
        return {
            "uid": self.uid,
            "episodes": len(items),
            "outcomes": dict(Counter(e.outcome for e in items)),
            "signal_sources": dict(by_source),
            "external_signals": external_count,
            "self_signals": self_count,
            # > 0.5 — система в основном сама себя и оценивает; рост навыков остановить.
            "self_reinforcement_ratio": round(self_count / total_signals, 3) if total_signals else 0.0,
            "mean_credit": round(sum(credits) / len(credits), 3) if credits else 0.0,
            # Brier: калибровка прогноза. Меньше — лучше; 0.25 = «всегда 0.5».
            "brier": round(sum(brier_rows) / len(brier_rows), 4) if brier_rows else None,
            "calibration_n": len(brier_rows),
        }


def apply_signals(episodes: Iterable[Episode], pairs: Iterable[tuple]) -> None:
    """Утилита для тестов и миграций: применить (episode_id, Signal) без записи."""
    index = {e.episode_id: e for e in episodes}
    for eid, sig in pairs:
        ep = index.get(str(eid))
        if ep is not None:
            ep.signals.append(sig.as_dict())
