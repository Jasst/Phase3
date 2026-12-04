# -*- coding: utf-8 -*-
"""Фокус: мысли и импульсы конкурируют за внимание.

Механика — боковое торможение: победитель подавляет кандидатов, которые опираются
на тот же путь. Так в фокусе остаются разные гипотезы, а не один и тот же факт пять раз.
Аффект меняет, насколько далеко фокус расходится: при высоком возбуждении
побеждают сильные пути, при высокой широте (любопытство) берутся и соперники.

Ассоциации — соседи сущностей фокуса в графе. Это контекст для голоса,
не доказательство: они не попадают в утверждения без своих fact_id в пакете.
"""
from __future__ import annotations

from typing import Iterable, List, Optional


def _jaccard(a: set, b: set) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / float(len(a | b))


def items_from(thought: Optional[dict], impulses: Optional[Iterable[dict]] = None) -> List[dict]:
    """Кандидаты фокуса: сама мысль и импульсы. Каждый — путь фактов и базовая сила."""
    out: List[dict] = []
    t = thought if isinstance(thought, dict) else {}
    path = [x.get("fact_id") for x in (t.get("path") or []) if isinstance(x, dict) and x.get("fact_id")]
    act = t.get("activation") or {}
    if path:
        base = sum(float(act.get(fid, 0.0)) for fid in path) or float(len(path))
        out.append({"id": str(t.get("thought_id") or "thought"), "kind": "thought",
                    "ids": list(path), "score": base, "confidence": 0.8, "freshness": 1.0,
                    "text": str(t.get("query") or "")[:200]})
    for imp in impulses or []:
        if not isinstance(imp, dict) or not imp.get("path_ids"):
            continue
        out.append({"id": str(imp.get("title") or "impulse")[:120], "kind": "impulse",
                    "ids": [str(x) for x in imp["path_ids"]],
                    "score": float(imp.get("score") or 0.0),
                    "confidence": 0.8,
                    "freshness": float(imp.get("freshness") if imp.get("freshness") is not None else 1.0),
                    "text": str(imp.get("trigger") or imp.get("title") or "")[:200]})
    return out


def _strength(item: dict, affect) -> float:
    conf = max(0.0, min(1.0, float(item.get("confidence") or 0.8)))
    fresh = max(0.0, min(1.0, float(item.get("freshness") or 0.0)))
    arousal = float(getattr(affect, "arousal", 0.3))
    certainty = float(getattr(affect, "certainty", 0.5))
    return float(item.get("score") or 0.0) * (0.5 + 0.5 * conf) * (0.5 + 0.5 * fresh) \
        * (1.0 + 0.2 * arousal) * (0.8 + 0.2 * certainty)


def select(items: List[dict], affect=None, *, breadth: float = 0.5, inhibition: float = 0.9) -> dict:
    """Выбрать фокус: сильнейший путь плюс альтернативы, которые не дублируют его.

    breadth (0…1) — сколько альтернатив берём: 0 — только победитель, 1 — до трёх.
    """
    pool = []
    for it in items:
        ids = set(it.get("ids") or [])
        if not ids:
            continue
        pool.append({**it, "_ids": ids, "_base": _strength(it, affect)})
    if not pool:
        return {"winner": None, "focus": [], "rivals": [], "breadth": 0}
    want = 1 + int(round(max(0.0, min(1.0, breadth)) * 2))
    chosen: List[dict] = []
    remaining = list(pool)
    while remaining and len(chosen) < want:
        best, best_score = None, -1.0
        for it in remaining:
            overlap = max((_jaccard(it["_ids"], c["_ids"]) for c in chosen), default=0.0)
            if overlap >= 0.999:          # точный дубль уже выбранного пути — не альтернатива
                continue
            s = it["_base"] * (1.0 - inhibition * overlap)
            if s > best_score:
                best, best_score = it, s
        if best is None:
            break
        chosen.append(best)
        remaining.remove(best)
    rivals = []
    if chosen:
        for it in remaining:
            ov = _jaccard(it["_ids"], chosen[0]["_ids"])
            if ov > 0:
                rivals.append({"id": it["id"], "overlap": round(ov, 3), "kind": it["kind"]})
    out_focus = []
    for c in chosen:
        row = {k: v for k, v in c.items() if not k.startswith("_")}
        row["strength"] = round(c["_base"], 4)
        out_focus.append(row)
    return {"winner": out_focus[0]["id"] if out_focus else None,
            "focus": out_focus, "rivals": rivals[:3], "breadth": len(out_focus)}
