# -*- coding: utf-8 -*-
"""Phase4+ · состояние мысли, декомпозиция цели и журнал мыслей.

Слой не заменяет активационный граф из ``activation.py``: он добавляет к нему
четыре вещи, которых не было в первой версии Phase4:

  1. ``split_goal``   — детерминированная декомпозиция цели на подцели;
  2. ``plan_budget``  — адаптивный бюджет импульса под размер графа и сложность цели;
  3. ``ThoughtState`` — многопутевая мысль с рабочим набором, альтернативами,
     открытыми вопросами и структурированным исходом;
  4. ``ThoughtLog``   — append-only журнал мыслей рядом с памятью, чтобы мысль
     переживала перезапуск и была доступна для разбора (`triplex_reflect`).

Журнал мыслей — это не источник истины и не замена журнала фактов: он хранит
только след рассуждения (id фактов, цель, исход). Право на факт по-прежнему
даёт ``doc_id + span`` в ``journal.jsonl``.
"""
from __future__ import annotations

import json
import os
import re
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, Dict, List, Optional

_TOKEN = re.compile(r"\w+", re.UNICODE)
_GOAL_SPLIT = re.compile(r"\s+(?:и|но|а также|чтобы|затем|далее|;)\s+", re.UNICODE)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def split_goal(goal: str) -> List[str]:
    """ Разложить цель на подцели без вызова модели.

    ``"чтобы понять X и проверить Y"`` → ``["чтобы понять X", "проверить Y"]``.
    Возвращает ``[goal]``, если разложить нечем: активация должна работать
    и с обычной фразой. Парсер консервативный — лучше оставить одну цель,
    чем нарезать осмысленную фразу на мусор.
    """
    text = (goal or "").strip()
    if not text:
        return []
    parts = [p.strip(" .,;:!?—-") for p in _GOAL_SPLIT.split(text)]
    parts = [p for p in parts if len(_TOKEN.findall(p)) >= 2]
    if len(parts) <= 1:
        return [text]
    # «чтобы понять X» и «проверить Y» — разные кью; документы остаются теми же.
    return parts


def plan_budget(live_count: int, goal: str = "", k_facts: int = 8, steps: int = 3) -> dict:
    """Детерминированный бюджет импульса: сложная цель → длиннее, маленький граф → уже.

    Все значения остаются в границах старого импульса (steps ≤ 8, top_k ≤ 50),
    поэтому старые вызовы без цели ведут себя как раньше.
    """
    subs = split_goal(goal)
    n = max(0, int(live_count))
    out_steps = int(steps)
    if subs and len(subs) > 1:
        out_steps = min(4, max(1, out_steps + 1))
    top_k = max(12, int(k_facts) * 2)
    top_k = min(top_k, max(12, n), 50)
    fanout = 4 if n >= 12 else 3
    return {
        "steps": max(1, min(8, out_steps)),
        "top_k": top_k,
        "fanout": fanout,
        "beam": 3 if subs else 1,
        "subgoals": subs,
    }


def _safe_live(is_live: Callable[[str], bool], fid: str) -> bool:
    """Ошибка проверки = факт считается не живым: лучше пропустить импульс, чем протечь."""
    try:
        return bool(is_live(fid))
    except Exception:  # noqa: BLE001
        return False


def _safe_describe(describe: Callable[[str], str], fid: str) -> str:
    try:
        return str(describe(fid))
    except Exception:  # noqa: BLE001
        return fid


def _recency_weight(row: dict, now: datetime, half_life_days: float) -> float:
    """Вес подтверждения: 0.5 ** (возраст / полупериод). Нечитаемая дата → 1.0."""
    if not half_life_days or half_life_days <= 0:
        return 1.0
    raw = str(row.get("updated_at") or row.get("created_at") or "")
    try:
        when = datetime.fromisoformat(raw)
    except ValueError:
        return 1.0
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    age_days = max(0.0, (now - when).total_seconds() / 86400.0)
    return 0.5 ** (age_days / float(half_life_days))


@dataclass
class ThoughtState:
    """Расширенный слепок мысли: путь + альтернативы + рабочий набор + исход."""

    thought_id: str = ""
    scope: str = ""
    parent_thought_id: Optional[str] = None
    query: str = ""
    goal: str = ""
    subgoals: List[str] = field(default_factory=list)
    mode: str = "recall"
    status: str = "empty"
    activation: Dict[str, float] = field(default_factory=dict)
    parents: Dict[str, str] = field(default_factory=dict)
    path: List[str] = field(default_factory=list)
    paths: List[dict] = field(default_factory=list)
    alternatives: List[dict] = field(default_factory=list)
    open_questions: List[str] = field(default_factory=list)
    conflicts: List[dict] = field(default_factory=list)
    steps: List[dict] = field(default_factory=list)
    # Диагностика потоков: откуда thoughts пришли, а не только итоговый путь.
    streams: List[dict] = field(default_factory=list)
    outcome: dict = field(default_factory=dict)
    created_at: str = field(default_factory=_now)
    updated_at: str = field(default_factory=_now)

    @classmethod
    def from_thought(cls, thought, *, thought_id: str = "", scope: str = "",
                     parent_thought_id: Optional[str] = None,
                     subgoals: Optional[List[str]] = None,
                     mode: str = "recall") -> "ThoughtState":
        """Проекция активационного ``Thought`` в расширенное состояние."""
        paths = list(getattr(thought, "paths", []) or [])
        return cls(
            thought_id=thought_id,
            scope=scope,
            parent_thought_id=parent_thought_id,
            query=getattr(thought, "query", ""),
            goal=getattr(thought, "goal", ""),
            subgoals=list(subgoals or []),
            mode=mode,
            status=getattr(thought, "status", "empty"),
            activation=dict(getattr(thought, "activation", {}) or {}),
            parents=dict(getattr(thought, "parents", {}) or {}),
            path=list(getattr(thought, "path", []) or []),
            paths=paths,
            alternatives=list(getattr(thought, "alternatives", []) or []),
            open_questions=list(getattr(thought, "open_questions", []) or []),
            conflicts=list(getattr(thought, "conflicts", []) or []),
            steps=list(getattr(thought, "steps", []) or []),
            streams=list(getattr(thought, "streams", []) or []),
        )

    def to_dict(self, mem=None, limit: int = 20) -> dict:
        """Совместимый с UI вид плюс новые поля Phase4+."""
        def line(fid: str) -> dict:
            f = mem.journal.facts.get(fid) if mem is not None else None
            return {
                "fact_id": fid,
                "text": mem._fact_text(f) if f is not None else fid,
                "relation": f.r if f is not None else None,
                "activation": round(self.activation.get(fid, 0.0), 4),
                "source": f.source if f is not None else None,
                "confidence": round(f.confidence, 4) if f is not None else None,
            }

        ranked = sorted(self.activation.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]
        return {
            # legacy-проекция: path/facts/activation/steps остаются на своих местах
            "status": self.status,
            "query": self.query,
            "goal": self.goal,
            "steps": self.steps,
            "path": [line(fid) for fid in self.path],
            "facts": [line(fid) for fid, _ in ranked],
            "activation": {fid: round(a, 4) for fid, a in ranked},
            "path_length": len(self.path),
            # Phase4+
            "thought_id": self.thought_id,
            "scope": self.scope,
            "parent_thought_id": self.parent_thought_id,
            "subgoals": self.subgoals,
            "mode": self.mode,
            "paths": self.paths,
            "alternatives": self.alternatives,
            "open_questions": self.open_questions,
            "conflicts": self.conflicts,
            "streams": self.streams,
            "outcome": self.outcome,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    def to_log_record(self) -> dict:
        return {
            "thought_id": self.thought_id,
            "scope": self.scope,
            "parent_thought_id": self.parent_thought_id,
            "query": self.query,
            "goal": self.goal,
            "subgoals": self.subgoals,
            "mode": self.mode,
            "status": self.status,
            "path_ids": list(self.path),
            "paths": [{"ids": list(p.get("ids") or []), "score": round(float(p.get("score") or 0.0), 4)}
                      for p in self.paths],
            "alternatives": [{"ids": list(p.get("ids") or []), "score": round(float(p.get("score") or 0.0), 4)}
                             for p in self.alternatives][:5],
            "open_questions": self.open_questions[:5],
            "conflicts": self.conflicts[:10],
            "streams": self.streams[:4],
            "activation_summary": {fid: round(a, 4) for fid, a in
                                   sorted(self.activation.items(), key=lambda kv: (-kv[1], kv[0]))[:10]},
            "outcome": dict(self.outcome),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


class ThoughtLog:
    """Append-only журнал мыслей: thoughts.jsonl рядом с journal.jsonl.

    Строка ``thought`` — снимок мысли, строка ``event`` — последующее событие
    (например, обратная связь). ``get``/``recent`` склеивают их по thought_id.
    """

    MAX_ROWS = 5000

    def __init__(self, path: str):
        self.path = path
        self._lock = threading.RLock()
        self._rows: Dict[str, dict] = {}
        self._order: List[str] = []
        self._load()

    def __len__(self) -> int:
        with self._lock:
            return len(self._rows)

    def _load(self) -> None:
        if not os.path.exists(self.path):
            return
        with open(self.path, encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    try:
                        rec = json.loads(line)
                    except ValueError:
                        continue                     # оборванный хвост не ломает журнал
                    self._apply(rec)

    def _apply(self, rec: dict) -> None:
        op = rec.get("op")
        tid = rec.get("thought_id") or ""
        if op == "thought" and tid:
            row = dict(rec)
            row.pop("op", None)
            old = self._rows.get(tid)
            if old:
                row["outcome"] = dict(old.get("outcome") or {})
                row["events"] = list(old.get("events") or [])
            self._rows[tid] = row
            if tid not in self._order:
                self._order.append(tid)
        elif op == "event" and tid in self._rows:
            row = self._rows[tid]
            kind = rec.get("kind") or ""
            events = list(row.get("events") or [])
            events.append({k: v for k, v in rec.items() if k not in ("op", "kind", "thought_id")}
                          | {"kind": kind})
            row["events"] = events[-20:]
            if rec.get("outcome") is not None:
                out = rec["outcome"]
                row["outcome"] = dict(out) if isinstance(out, dict) else {"status": str(out)}
            if rec.get("verdicts") is not None:
                row["verdicts"] = list(rec["verdicts"])
            row["updated_at"] = rec.get("at") or row.get("updated_at")

    def _write(self, rec: dict) -> None:
        os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False, sort_keys=True) + "\n")

    def append(self, state: "ThoughtState") -> None:
        if not state.thought_id:
            return
        rec = state.to_log_record()
        with self._lock:
            self._write({"op": "thought", **rec})
            self._apply({"op": "thought", **rec})
            self._compact()

    def event(self, thought_id: str, kind: str, **payload) -> None:
        if not thought_id:
            return
        rec = {"op": "event", "thought_id": thought_id, "kind": kind,
               "at": payload.get("at") or _now(), **payload}
        with self._lock:
            self._write(rec)
            self._apply(rec)

    def get(self, thought_id: str) -> Optional[dict]:
        with self._lock:
            row = self._rows.get(thought_id)
            return dict(row) if row else None

    def recent(self, limit: int = 20, goal: str = "", scope: str = "") -> List[dict]:
        with self._lock:
            rows = [self._rows[tid] for tid in reversed(self._order) if tid in self._rows]
        if scope:
            rows = [r for r in rows if not r.get("scope") or r["scope"] == scope]
        if goal:
            needle = goal.lower()
            rows = [r for r in rows if needle in (r.get("goal") or "").lower()
                    or any(needle in g.lower() for g in (r.get("subgoals") or []))]
        return [dict(r) for r in rows[:max(1, min(int(limit), 200))]]

    def impulse_candidates(self, limit: int = 5, scope: str = "", min_count: int = 1, *,
                           is_live: Optional[Callable[[str], bool]] = None,
                           describe: Optional[Callable[[str], str]] = None,
                           half_life_days: float = 7.0,
                           now: Optional[datetime] = None) -> List[dict]:
        """Дистиллят импульсов: кандидаты в заметки/скиллы из журнала мыслей.

        Группировка по (цель, путь), без LLM. Три свойства, которых раньше не было:

        * актуальность — путь, в котором есть отозванный или закрытый факт
          (``is_live`` → False), не даёт очков и подтверждений. Раньше такой
          импульс продолжал тянуть удалённые факты: это и была «протечка»;
        * свежесть веса — подтверждение теряет половину веса каждые
          ``half_life_days``, чтобы старые рецепты не вытесняли свежие;
        * актуальные данные — ``describe`` даёт текущий текст каждого факта пути,
          а не снимок id на момент мысли (``path_texts``).

        Скилл-кандидат требует полной актуальности пути (freshness == 1.0).
        Журнал — источник, агент решает, что публиковать; отсев по scope обязателен.
        """
        ref = now or datetime.now(timezone.utc)
        with self._lock:
            rows = [self._rows[tid] for tid in self._order if tid in self._rows]
        if scope:
            rows = [r for r in rows if not r.get("scope") or r["scope"] == scope]
        groups: Dict[tuple, dict] = {}
        for row in rows:
            path = [str(fid) for fid in (row.get("path_ids") or []) if fid]
            if not path:
                continue
            goal = str(row.get("goal") or row.get("query") or "").strip()
            if not goal:
                continue
            outcome = dict(row.get("outcome") or {})
            status = str(outcome.get("status") or "")
            if status in {"rejected", "wrong", "contradiction"}:
                continue
            key = (goal.lower(), tuple(path))
            g = groups.setdefault(key, {
                "title": f"Импульс: {goal[:120]}",
                "trigger": goal[:300],
                "kind": "note",
                "count": 0,
                "stale_rows": 0,
                "score": 0.0,
                "path_ids": path[:12],
                "open_questions": [],
                "conflicts": [],
                "thought_ids": [],
                "outcomes": [],
                "updated_at": "",
            })
            if is_live is not None and not all(_safe_live(is_live, fid) for fid in path):
                g["stale_rows"] += 1          # путь устарел: строка не считается подтверждением
                continue
            weight = _recency_weight(row, ref, half_life_days)
            base = 1.0 if status == "accepted" else (0.4 if status in {"partial", "needs_source"} else 0.15)
            g["count"] += 1
            g["score"] += base * weight
            g["thought_ids"].append(str(row.get("thought_id") or ""))
            g["outcomes"].append(status or "unrated")
            ts = str(row.get("updated_at") or row.get("created_at") or "")
            if ts > g["updated_at"]:
                g["updated_at"] = ts
            for field_name in ("open_questions", "conflicts"):
                for text_ in (row.get(field_name) or [])[:4]:
                    if text_ not in g[field_name] and len(g[field_name]) < 5:
                        g[field_name].append(text_)
        out = []
        for g in groups.values():
            if g["count"] < max(1, int(min_count)):
                continue
            g["thought_ids"] = list(dict.fromkeys(t for t in g["thought_ids"] if t))[:10]
            total = g["count"] + g["stale_rows"]
            g["freshness"] = round(g["count"] / total, 3) if total else 0.0
            # Повтор принятого пути — кандидат в скилл; только на полностью актуальном пути.
            g["kind"] = ("skill_candidate"
                         if g["count"] >= 2 and g["score"] >= 1.4 and g["freshness"] == 1.0 else "note")
            g["score"] = round(g["score"], 3)
            if describe is not None:
                g["path_texts"] = [_safe_describe(describe, fid) for fid in g["path_ids"][:6]]
            g["body"] = "\n".join([
                f"Цель: {g['trigger']}",
                f"Путь: {' → '.join(g['path_ids'][:6])} (подтверждений: {g['count']}, "
                f"устаревших строк: {g['stale_rows']})",
                *([f"Текст: {t}" for t in g.get("path_texts", [])[:4]]),
                f"Исходы: {', '.join(list(dict.fromkeys(g['outcomes']))[:4])}",
                *([f"Открытый вопрос: {g['open_questions'][0]}"] if g["open_questions"] else []),
                *([f"Конфликт: {g['conflicts'][0]}"] if g["conflicts"] else []),
                f"Источник: {', '.join(g['thought_ids'][:3])}",
            ])
            g.pop("outcomes", None)
            out.append(g)
        out.sort(key=lambda g: (-g["score"], -g["count"], g["title"]))
        return out[:max(1, min(int(limit), 20))]

    def stats(self, scope: str = "") -> dict:
        """Сводка мыслей: сколько оценено, принято и осталось без ответа.

        ``acceptance_rate`` — внешний/явный исход из triplex_feedback:
        accepted=1, partial=0.5, rejected/wrong/contradiction=0. Мысли без
        оценки не считаются успехом и не раздувают знаменатель.
        """
        with self._lock:
            rows = [self._rows[tid] for tid in self._order if tid in self._rows]
        if scope:
            rows = [r for r in rows if not r.get("scope") or r["scope"] == scope]
        by_status: Dict[str, int] = {}
        open_questions = conflicts = with_paths = 0
        scores: List[float] = []
        accepted = partial = rejected = 0
        for row in rows:
            outcome = row.get("outcome") or {}
            status = str(outcome.get("status") or outcome.get("outcome") or "unrated")
            if status in ("success", "ok"):
                # Старый вызов feedback(fact_ids, valence) без outcome сохраняет
                # статус "ok"; восстанавливаем оценку по последней валентности.
                events = [e for e in (row.get("events") or [])
                          if isinstance(e, dict) and e.get("kind") == "feedback"]
                val = events[-1].get("overall_valence") if events else None
                if val is not None:
                    val = float(val)
                    status = "accepted" if val >= 0.5 else ("rejected" if val <= -0.5 else "partial")
                elif status == "success":
                    status = "accepted"
                else:
                    status = "unrated"
            by_status[status] = by_status.get(status, 0) + 1
            if status == "accepted":
                accepted += 1
                scores.append(1.0)
            elif status in ("partial", "needs_source"):
                partial += 1
                scores.append(0.5)
            elif status in ("rejected", "wrong", "contradiction", "failed", "error"):
                rejected += 1
                scores.append(0.0)
            open_questions += len(row.get("open_questions") or [])
            conflicts += len(row.get("conflicts") or [])
            if row.get("path_ids") or row.get("paths"):
                with_paths += 1
        total = len(rows)
        rated = len(scores)
        return {
            "total": total,
            "with_paths": with_paths,
            "path_rate": round(with_paths / total, 4) if total else None,
            # Доля мыслей, где поиск реально нашёл путь/факты: пустой recall — не успех.
            "retrieval_success": round(with_paths / total, 4) if total else None,
            "rated": rated,
            "accepted": accepted,
            "partial": partial,
            "rejected": rejected,
            "unrated": total - rated,
            "by_status": by_status,
            "acceptance_rate": round(sum(scores) / rated, 4) if rated else None,
            "acceptance_counted": rated,
            "open_questions": open_questions,
            "conflicts": conflicts,
        }

    def _compact(self) -> None:
        """Ограничить рост файла: события старых мыслей сворачиваются в последнюю запись."""
        if len(self._order) <= self.MAX_ROWS:
            return
        keep = set(self._order[-self.MAX_ROWS:])
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            for tid in self._order:
                if tid in keep:
                    fh.write(json.dumps({"op": "thought", **self._rows[tid]},
                                        ensure_ascii=False, sort_keys=True) + "\n")
        os.replace(tmp, self.path)
        self._rows = {tid: self._rows[tid] for tid in self._order if tid in keep}
        self._order = [tid for tid in self._order if tid in keep]
