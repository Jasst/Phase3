# -*- coding: utf-8 -*-
"""Метрики работы MCP и памяти: скорость, надёжность и честный композитный индекс.

Здесь нет «IQ модели» и других непроверяемых чисел. Композитный индекс собирается
только из измеримых компонент (качество памяти, успех задач, калибровка, навыки,
надёжность инструментов) и явно сообщает, какие компоненты отсутствуют. Скорость
измеряется отдельно: задержки tool-вызовов и производная оценка по p95.

Файл на пользователя: `<data_dir>/users/<uid>/metrics.jsonl`, append-only с
ротацией хвоста (как журнал активности). Аргументы и результаты инструментов не
сохраняются — только имя, факт успеха, длительность и размер ответа. Для
`kind="generation"` клиент присылает длительность, токены, TTFT и признак оценки
через `pulsenet_record_generation`; сервер сам генерацию клиентской LLM не видит.
"""
from __future__ import annotations

import json
import math
import os
import re
import statistics
import threading
import time
from collections import Counter, defaultdict
from typing import Dict, Iterable, List, Optional

MAX_BYTES = 512 * 1024
KEEP_LINES = 2000
_SAFE_UID = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")

# Веса компонент интеллектуального индекса. Сумма = 1.0.
INTELLIGENCE_WEIGHTS: Dict[str, float] = {
    "memory_quality": 0.22,
    "task_success": 0.22,
    "calibration": 0.16,
    "thought_acceptance": 0.12,
    "retrieval_success": 0.10,
    "skill_effectiveness": 0.10,
    "tool_reliability": 0.08,
}

INTELLIGENCE_NOTE = (
    "Операционный индекс (0–100), не IQ и не оценка сознания. Считается только по "
    "измеримым компонентам; отсутствующие компоненты исключаются из знаменателя. "
    "Низкая калибровка (Brier) или самооценка модели не повышают индекс."
)


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())


def _clamp(value: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, float(value)))


def percentile(values: Iterable[float], q: float) -> Optional[float]:
    """Ближайший ранговый перцентиль без numpy. None для пустого ряда."""
    nums = sorted(float(v) for v in values if v is not None and math.isfinite(float(v)))
    if not nums:
        return None
    q = _clamp(q, 0.0, 1.0)
    idx = max(0, min(len(nums) - 1, int(math.ceil(q * len(nums))) - 1))
    return round(nums[idx], 2)


def _latency_stats(values: List[float]) -> Dict[str, Optional[float]]:
    if not values:
        return {"avg_ms": None, "p50_ms": None, "p95_ms": None, "p99_ms": None,
                "min_ms": None, "max_ms": None, "total_ms": 0.0}
    return {
        "avg_ms": round(sum(values) / len(values), 2),
        "p50_ms": percentile(values, 0.50),
        "p95_ms": percentile(values, 0.95),
        "p99_ms": percentile(values, 0.99),
        "min_ms": round(min(values), 2),
        "max_ms": round(max(values), 2),
        "total_ms": round(sum(values), 2),
    }


def latency_score(p95_ms: Optional[float]) -> Optional[float]:
    """Оценка 0..100 по p95 задержке: интерактивная цель — до ~250 мс.

    Кусочно-линейная шкала по десятичному логарифму: 50 мс → 100, 100 мс → ~85,
    250 мс → ~62, 500 мс → ~45, 1 с → ~27, 2 с → ~10, >=5 с → 0. Это не benchmark
    модели, а грубая оценка отзывчивости инструмента.
    """
    if p95_ms is None:
        return None
    x = max(1.0, float(p95_ms))
    if x <= 50:
        return 100.0
    if x >= 5000:
        return 0.0
    return round(_clamp(100.0 * (1.0 - (math.log10(x) - math.log10(50.0))
                                 / (math.log10(5000.0) - math.log10(50.0))), 0.0, 100.0), 1)


def intelligence_index(components: Dict[str, Optional[float]]) -> Dict[str, object]:
    """Собрать композитный индекс из компонент 0..1 (None — данных нет)."""
    rows: Dict[str, dict] = {}
    weighted = 0.0
    total_weight = 0.0
    for name, weight in INTELLIGENCE_WEIGHTS.items():
        raw = components.get(name)
        value = None if raw is None else round(_clamp(float(raw)), 4)
        contribution = 0.0 if value is None else value * weight
        if value is not None:
            weighted += contribution
            total_weight += weight
        rows[name] = {"value": value, "weight": weight, "contribution": round(contribution, 4)}
    for name, raw in components.items():
        if name not in rows and raw is not None:
            rows[name] = {"value": round(_clamp(float(raw)), 4), "weight": 0.0, "contribution": 0.0}
    index = round(100.0 * weighted / total_weight, 1) if total_weight > 0 else None
    return {
        "index": index,
        "scale": "0-100",
        "components": rows,
        "available_weight": round(total_weight, 3),
        "missing": [name for name, row in rows.items() if row["value"] is None and row["weight"] > 0],
        "note": INTELLIGENCE_NOTE,
    }


class MetricsLog:
    """Журнал метрик вызовов на пользователя."""

    def __init__(self, data_dir: str):
        self.data_dir = data_dir
        self._lock = threading.Lock()

    def _path(self, uid: str) -> str:
        value = (uid or "").strip() or "shared"
        if not _SAFE_UID.match(value):
            raise ValueError("некорректный user_id для метрик")
        return os.path.join(self.data_dir, "users", value, "metrics.jsonl")

    def record(self, uid: str, name: str, ok: bool, duration_ms: float, *,
               kind: str = "tool", chars: int = 0, tokens: int = 0,
               error: str = "", ttft_ms: float = 0.0, reasoning_tokens: int = 0,
               estimated: bool = False, source: str = "") -> Dict[str, object]:
        """Записать одно измерение. Ошибка записи не должна ломать инструмент.

        ``kind="generation"`` — замер генерации LLM. Это данные клиента/harness
        (usage провайдера или оценка), а не догадка сервера: ``estimated`` и
        ``source`` сохраняются, чтобы отчёт не путал usage с оценкой.
        """
        row = {
            "t": _now_iso(),
            "epoch": round(time.time(), 3),
            "kind": str(kind or "tool"),
            "name": str(name or "unknown"),
            "ok": bool(ok),
            "ms": round(max(0.0, float(duration_ms or 0.0)), 2),
            "chars": max(0, int(chars or 0)),
        }
        if int(tokens or 0) > 0:
            row["tokens"] = int(tokens)
        if float(ttft_ms or 0.0) > 0:
            row["ttft_ms"] = round(float(ttft_ms), 2)
        if int(reasoning_tokens or 0) > 0:
            row["reasoning_tokens"] = int(reasoning_tokens)
        if estimated:
            row["estimated"] = True
        if source:
            row["source"] = str(source)[:24]
        if error:
            row["error"] = str(error)[:200]
        try:
            path = self._path(uid)
            line = json.dumps(row, ensure_ascii=False, sort_keys=True)
            with self._lock:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "a", encoding="utf-8", newline="\n") as fh:
                    fh.write(line + "\n")
                    fh.flush()
                if os.path.getsize(path) > MAX_BYTES:
                    with open(path, encoding="utf-8") as fh:
                        tail = fh.readlines()[-KEEP_LINES:]
                    with open(path, "w", encoding="utf-8", newline="\n") as fh:
                        fh.writelines(tail)
        except Exception:  # noqa: BLE001 — телеметрия не ломает операцию
            pass
        return row

    def _rows(self, uid: str, limit: int = 5000) -> List[dict]:
        try:
            path = self._path(uid)
        except ValueError:
            return []
        with self._lock:
            if not os.path.exists(path):
                return []
            with open(path, encoding="utf-8") as fh:
                lines = fh.readlines()[-max(1, min(int(limit), 20000)):]
        out: List[dict] = []
        for raw in lines:
            try:
                row = json.loads(raw)
            except ValueError:
                continue
            if isinstance(row, dict):
                out.append(row)
        return out

    def recent(self, uid: str, limit: int = 50, kind: str = "") -> List[dict]:
        rows = self._rows(uid, limit=5000)
        if kind:
            rows = [r for r in rows if str(r.get("kind") or "") == kind]
        return rows[-max(1, min(int(limit), 1000)):][::-1]

    def summary(self, uid: str, *, kind: str = "", window_hours: float = 0.0,
                limit: int = 5000) -> Dict[str, object]:
        rows = self._rows(uid, limit=limit)
        if kind:
            rows = [r for r in rows if str(r.get("kind") or "") == kind]
        if window_hours and float(window_hours) > 0:
            cutoff = time.time() - float(window_hours) * 3600.0
            rows = [r for r in rows if float(r.get("epoch") or 0.0) >= cutoff]
        if not rows:
            return {
                "calls": 0, "ok": 0, "errors": 0, "error_rate": 0.0,
                "latency_ms": _latency_stats([]), "latency_score": None,
                "chars": {"total": 0, "avg": 0.0}, "chars_per_sec": None,
                "tokens": {"total": 0, "avg": 0.0}, "tokens_per_sec": None,
                "ttft_ms": _latency_stats([]), "decode_tokens_per_sec": None,
                "reasoning_tokens": 0, "estimated_calls": 0, "by_source": {},
                "by_tool": {}, "by_kind": {}, "window_seconds": 0.0, "calls_per_sec": 0.0,
                "first_at": None, "last_at": None,
            }
        latencies = [float(r.get("ms") or 0.0) for r in rows]
        oks = sum(1 for r in rows if r.get("ok"))
        errors = len(rows) - oks
        chars = [int(r.get("chars") or 0) for r in rows]
        tokens = [int(r.get("tokens") or 0) for r in rows]
        total_ms = sum(latencies)
        total_s = total_ms / 1000.0
        total_chars = sum(chars)
        total_tokens = sum(tokens)
        by_tool: Dict[str, dict] = {}
        grouped: Dict[str, List[dict]] = defaultdict(list)
        for row in rows:
            grouped[str(row.get("name") or "unknown")].append(row)
        for name, items in sorted(grouped.items()):
            ms = [float(x.get("ms") or 0.0) for x in items]
            ok_n = sum(1 for x in items if x.get("ok"))
            stats = _latency_stats(ms)
            by_tool[name] = {
                "calls": len(items),
                "errors": len(items) - ok_n,
                "error_rate": round((len(items) - ok_n) / len(items), 4),
                "avg_ms": stats["avg_ms"],
                "p50_ms": stats["p50_ms"],
                "p95_ms": stats["p95_ms"],
                "max_ms": stats["max_ms"],
            }
        by_kind = dict(Counter(str(r.get("kind") or "tool") for r in rows))
        epochs = [float(r.get("epoch") or 0.0) for r in rows if float(r.get("epoch") or 0.0) > 0]
        span = max(0.0, max(epochs) - min(epochs)) if epochs else 0.0
        ttfts = [float(r.get("ttft_ms") or 0.0) for r in rows
                 if float(r.get("ttft_ms") or 0.0) > 0]
        # Чистая скорость декодирования считается только там, где клиент передал
        # TTFT; иначе не выдаём end-to-end за decode.
        decode_ms = 0.0
        decode_tokens = 0
        for row in rows:
            ttft = float(row.get("ttft_ms") or 0.0)
            if ttft > 0:
                decode_ms += max(0.0, float(row.get("ms") or 0.0) - ttft)
                decode_tokens += int(row.get("tokens") or 0)
        decode_tps = (round(decode_tokens / (decode_ms / 1000.0), 1)
                      if decode_ms > 0 and decode_tokens > 0 else None)
        return {
            "calls": len(rows),
            "ok": oks,
            "errors": errors,
            "error_rate": round(errors / len(rows), 4),
            "latency_ms": _latency_stats(latencies),
            "latency_score": latency_score(percentile(latencies, 0.95)),
            "chars": {"total": total_chars, "avg": round(total_chars / len(chars), 1)},
            # Скорость — производная от измеренных длительностей, не самооценка модели.
            "chars_per_sec": round(total_chars / total_s, 1) if total_s > 0 else None,
            "tokens": {"total": total_tokens,
                       "avg": round(total_tokens / len(tokens), 1) if tokens else 0.0},
            "tokens_per_sec": round(total_tokens / total_s, 1) if total_s > 0 and total_tokens else None,
            "ttft_ms": _latency_stats(ttfts),
            "decode_tokens_per_sec": decode_tps,
            "reasoning_tokens": sum(int(r.get("reasoning_tokens") or 0) for r in rows),
            "estimated_calls": sum(1 for r in rows if r.get("estimated")),
            "by_source": dict(Counter(str(r.get("source") or "") for r in rows
                                      if r.get("source"))),
            "by_tool": by_tool,
            "by_kind": by_kind,
            "window_seconds": round(span, 3),
            "calls_per_sec": round(len(rows) / span, 2) if span > 0 else None,
            "first_at": rows[0].get("t"),
            "last_at": rows[-1].get("t"),
        }


# Статистика без данных должна быть честной: пустой ряд не превращается в 0 баллов.
def safe_ratio(numerator: float, denominator: float) -> Optional[float]:
    if not denominator:
        return None
    return round(float(numerator) / float(denominator), 4)


def median(values: Iterable[float]) -> Optional[float]:
    nums = [float(v) for v in values if v is not None]
    return round(statistics.median(nums), 2) if nums else None


def _call(obj, method: str) -> Optional[dict]:
    fn = getattr(obj, method, None) if obj is not None else None
    if not callable(fn):
        return None
    try:
        out = fn()
    except Exception:  # noqa: BLE001 — метрика не должна ломать отчёт
        return None
    return out if isinstance(out, dict) else None


def skill_effectiveness(summary: Optional[dict]) -> Optional[float]:
    """Средняя успешность навыков с применениями; None, если оценок ещё нет.

    Активные навыки важнее кандидатов; навыки без сигналов не тянут среднее вниз
    и не завышают его. Вес — число применений/запусков.
    """
    if not isinstance(summary, dict):
        return None
    rows = []
    for row in summary.get("active") or []:
        if isinstance(row, dict):
            rows.append((float(row.get("success_rate") or 0.0),
                         max(1.0, float(row.get("applies") or row.get("uses") or 1.0))))
    if not rows:
        for row in summary.get("candidates") or []:
            if isinstance(row, dict) and float(row.get("runs") or 0) > 0:
                rows.append((float(row.get("success_rate") or 0.0),
                             max(1.0, float(row.get("runs") or 1.0))))
    if not rows:
        return None
    weight = sum(w for _, w in rows)
    return round(sum(v * w for v, w in rows) / weight, 4) if weight else None


def collect_report(uid: str, log: MetricsLog, *, memory=None, episodes=None,
                   ledger=None, thoughts=None, window_hours: float = 0.0,
                   limit: int = 5000) -> Dict[str, object]:
    """Свести скорость, надёжность, качество памяти и композитный индекс.

    Ни один компонент не берётся из самооценки модели. Если данных нет, компонент
    остаётся None и перечисляется в ``intelligence.missing`` — индекс не выдумывает
    нули и не превращает пустую систему в «умную» или «глупую».
    """
    overall = log.summary(uid, window_hours=window_hours, limit=limit)
    tool = log.summary(uid, kind="tool", window_hours=window_hours, limit=limit)
    generation = log.summary(uid, kind="generation", window_hours=window_hours, limit=limit)

    mem_quality = _call(memory, "quality")
    if thoughts is None and memory is not None:
        thoughts = getattr(memory, "thoughts", None)
    thought_stats = _call(thoughts, "stats")
    ep_stats = _call(episodes, "stats")
    skill_summary = _call(ledger, "summary")

    components: Dict[str, Optional[float]] = {
        "memory_quality": (mem_quality or {}).get("score"),
        "task_success": (ep_stats or {}).get("task_success"),
        "calibration": (None if (ep_stats or {}).get("brier") is None
                        else round(1.0 - float(ep_stats["brier"]), 4)),
        "thought_acceptance": (thought_stats or {}).get("acceptance_rate"),
        "retrieval_success": (thought_stats or {}).get("retrieval_success"),
        "skill_effectiveness": skill_effectiveness(skill_summary),
        "tool_reliability": (round(1.0 - float(tool["error_rate"]), 4)
                             if tool.get("calls") else None),
    }
    intelligence = intelligence_index(components)
    return {
        "user": uid,
        "speed": {
            "overall": overall,
            "tool": tool,
            "generation": generation,
            "latency_score": tool.get("latency_score"),
            "note": ("Скорость: длительности реальных вызовов (мс), ошибки, пропускная "
                     "способность. Генерацию сообщает клиент через pulsenet_record_generation; "
                     "tokens_per_sec — end-to-end, estimated_calls помечает оценки без usage."),
        },
        "quality": {
            "memory": mem_quality,
            "thoughts": thought_stats,
            "episodes": ep_stats,
            "skills": skill_summary,
        },
        "intelligence": intelligence,
        "recent": log.recent(uid, limit=20),
    }


def format_report(report: Dict[str, object]) -> str:
    """Короткая человекочитаемая сводка для CLI/логов (JSON остаётся главным)."""
    intel = report.get("intelligence") or {}
    speed = report.get("speed") or {}
    tool = speed.get("tool") or {}
    lat = tool.get("latency_ms") or {}
    lines = [
        f"user: {report.get('user')}",
        f"intelligence: {intel.get('index')} (missing: {', '.join(intel.get('missing') or []) or '-'})",
        f"tools: calls={tool.get('calls', 0)} errors={tool.get('errors', 0)} "
        f"p50={lat.get('p50_ms')}ms p95={lat.get('p95_ms')}ms",
        f"latency_score: {speed.get('latency_score')}",
    ]
    for name, row in sorted((intel.get("components") or {}).items()):
        if row.get("value") is not None:
            lines.append(f"  {name}: {row.get('value')} (weight {row.get('weight')})")
    return "\n".join(lines)
