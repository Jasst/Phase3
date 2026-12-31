# -*- coding: utf-8 -*-
"""Метрики MCP: журнал, перцентили, скорость и честный композитный индекс."""
import json
import os
import time

import pytest

import pulsenet.metrics as metrics_mod
from pulsenet.metrics import (INTELLIGENCE_WEIGHTS, MetricsLog, collect_report,
                              format_report, intelligence_index, latency_score,
                              median, percentile, safe_ratio, skill_effectiveness)


def test_percentile_nearest_rank_and_empty():
    assert percentile([], 0.5) is None
    assert percentile([42], 0.95) == 42.0
    assert percentile([10, 20, 30, 40], 0.50) == 20.0
    assert percentile([10, 20, 30, 40], 0.95) == 40.0
    assert percentile([5, 1, 3], 0.0) == 1.0
    assert percentile([5, 1, 3], 1.0) == 5.0
    assert percentile([1, 2, float("nan")], 0.5) == 1.0


def test_latency_score_bounds_and_monotonic():
    assert latency_score(None) is None
    assert latency_score(10) == 100.0
    assert latency_score(50) == 100.0
    assert latency_score(5000) == 0.0
    assert latency_score(9000) == 0.0
    medium = latency_score(100)
    slow = latency_score(1000)
    assert medium is not None and slow is not None
    assert 0 < slow < medium < 100


def test_intelligence_index_weights_missing_and_clamp():
    assert sum(INTELLIGENCE_WEIGHTS.values()) == pytest.approx(1.0)

    empty = intelligence_index({})
    assert empty["index"] is None
    assert empty["available_weight"] == 0.0
    assert set(empty["missing"]) == set(INTELLIGENCE_WEIGHTS)
    assert all(row["value"] is None for row in empty["components"].values())

    partial = intelligence_index({"memory_quality": 1.0, "tool_reliability": 0.5})
    # (1.0 * 0.22 + 0.5 * 0.08) / (0.22 + 0.08) * 100
    assert partial["index"] == round(100.0 * 0.26 / 0.30, 1)
    assert partial["components"]["memory_quality"]["value"] == 1.0
    assert partial["components"]["tool_reliability"]["value"] == 0.5
    assert partial["missing"] == ["task_success", "calibration", "thought_acceptance",
                                  "retrieval_success", "skill_effectiveness"]
    assert partial["available_weight"] == pytest.approx(0.30)

    clamped = intelligence_index({"memory_quality": 7, "tool_reliability": -3})
    assert clamped["components"]["memory_quality"]["value"] == 1.0
    assert clamped["components"]["tool_reliability"]["value"] == 0.0
    assert "note" in clamped


def test_metrics_log_records_aggregates_and_hides_arguments(tmp_path):
    log = MetricsLog(str(tmp_path))
    log.record("u1", "triplex_search", True, 10.0, chars=100, tokens=20)
    log.record("u1", "triplex_search", True, 30.0, chars=200, tokens=30)
    log.record("u1", "code_audit", False, 50.0, chars=50, error="boom")
    log.record("u1", "plan", True, 5.0, kind="generation", chars=80, tokens=40)

    tool = log.summary("u1", kind="tool")
    assert tool["calls"] == 3 and tool["ok"] == 2 and tool["errors"] == 1
    assert tool["error_rate"] == pytest.approx(1 / 3, abs=1e-4)
    assert tool["latency_ms"]["avg_ms"] == 30.0
    assert tool["latency_ms"]["p50_ms"] == 30.0
    assert tool["latency_ms"]["p95_ms"] == 50.0
    assert tool["latency_ms"]["p99_ms"] == 50.0
    assert tool["latency_ms"]["min_ms"] == 10.0
    assert tool["latency_ms"]["max_ms"] == 50.0
    assert tool["latency_ms"]["total_ms"] == 90.0
    assert tool["latency_score"] == 100.0
    assert tool["chars"] == {"total": 350, "avg": 116.7}
    assert tool["chars_per_sec"] == round(350 / 0.09, 1)
    assert tool["tokens"] == {"total": 50, "avg": 16.7}
    assert tool["tokens_per_sec"] == round(50 / 0.09, 1)
    assert tool["by_kind"] == {"tool": 3}
    assert tool["by_tool"]["triplex_search"]["calls"] == 2
    assert tool["by_tool"]["triplex_search"]["error_rate"] == 0.0
    assert tool["by_tool"]["code_audit"]["errors"] == 1

    generation = log.summary("u1", kind="generation")
    assert generation["calls"] == 1 and generation["tokens"]["total"] == 40
    assert generation["tokens_per_sec"] == round(40 / 0.005, 1)

    recent = log.recent("u1", limit=2)
    assert [r["name"] for r in recent] == ["plan", "code_audit"]
    assert [r["name"] for r in log.recent("u1", kind="tool", limit=10)][0] == "code_audit"

    path = os.path.join(str(tmp_path), "users", "u1", "metrics.jsonl")
    rows = [json.loads(line) for line in open(path, encoding="utf-8") if line.strip()]
    assert len(rows) == 4
    assert all(set(r) <= {"t", "epoch", "kind", "name", "ok", "ms", "chars", "tokens", "error"}
               for r in rows)
    assert "boom" in rows[2]["error"]


def test_metrics_log_window_invalid_uid_and_empty(tmp_path):
    log = MetricsLog(str(tmp_path))
    empty = log.summary("nobody")
    assert empty["calls"] == 0 and empty["error_rate"] == 0.0
    assert empty["latency_score"] is None and empty["chars_per_sec"] is None

    log.record("u2", "whoami", True, 2.0, chars=10)
    old_row = {"t": "2026-01-01T00:00:00", "epoch": time.time() - 7200, "kind": "tool",
               "name": "old_tool", "ok": True, "ms": 4.0, "chars": 5}
    with open(log._path("u2"), "a", encoding="utf-8") as fh:
        fh.write(json.dumps(old_row) + "\n")

    assert log.summary("u2", window_hours=1)["calls"] == 1
    assert log.summary("u2", window_hours=3)["calls"] == 2
    assert log.summary("u2")["calls"] == 2

    # Некорректный uid не создаёт файлов и не ломает запись/чтение.
    assert log.record("../escape", "whoami", True, 1.0)["name"] == "whoami"
    assert log.summary("../escape")["calls"] == 0
    assert log.recent("bad uid") == []
    assert not os.path.exists(os.path.join(str(tmp_path), "users", "bad uid"))


def test_metrics_log_rotation_keeps_tail(tmp_path, monkeypatch):
    monkeypatch.setattr(metrics_mod, "MAX_BYTES", 1)
    monkeypatch.setattr(metrics_mod, "KEEP_LINES", 5)
    log = MetricsLog(str(tmp_path))
    for i in range(12):
        log.record("rot", f"tool{i}", True, float(i + 1), chars=i + 1)
    path = log._path("rot")
    lines = [ln for ln in open(path, encoding="utf-8") if ln.strip()]
    assert len(lines) == 5
    names = [json.loads(ln)["name"] for ln in lines]
    assert names == ["tool7", "tool8", "tool9", "tool10", "tool11"]


def test_collect_report_missing_components_are_not_zeros(tmp_path):
    log = MetricsLog(str(tmp_path))
    report = collect_report("u1", log)
    assert report["speed"]["tool"]["calls"] == 0
    assert report["intelligence"]["index"] is None
    assert set(report["intelligence"]["missing"]) == set(INTELLIGENCE_WEIGHTS)

    log.record("u1", "whoami", True, 5.0, chars=20)
    report = collect_report("u1", log)
    comps = report["intelligence"]["components"]
    assert comps["tool_reliability"]["value"] == 1.0
    assert comps["memory_quality"]["value"] is None
    assert report["intelligence"]["available_weight"] == 0.08
    assert "memory_quality" in report["intelligence"]["missing"]
    assert "tool_reliability" not in report["intelligence"]["missing"]
    assert "intelligence:" in format_report(report)


def test_collect_report_with_quality_episodes_thoughts_and_skills(tmp_path):
    class _Mem:
        def __init__(self):
            self.thoughts = self

        def quality(self):
            return {"score": 0.9, "components": {"confidence": 1.0}}

        def stats(self):
            return {"acceptance_rate": 0.8, "retrieval_success": 0.75}

    class _Episodes:
        def stats(self):
            return {
                "task_success": 0.9, "brier": 0.1, "self_reinforcement_ratio": 0.0,
                "skill_reuse_rate": 0.5, "time_to_answer_ms": 120.0,
                "latency_ms": {"p50_ms": 100.0, "p95_ms": 200.0, "max_ms": 250.0},
                "tokens_per_sec": 42.0, "episodes": 4,
            }

    class _Ledger:
        def summary(self):
            return {"active": [{"success_rate": 1.0, "applies": 2, "uses": 2}],
                    "candidates": []}

    log = MetricsLog(str(tmp_path))
    log.record("u1", "triplex_think", True, 20.0, chars=100)
    log.record("u1", "triplex_think", False, 40.0, chars=10, error="bad")
    report = collect_report("u1", log, memory=_Mem(), episodes=_Episodes(), ledger=_Ledger())

    comps = report["intelligence"]["components"]
    assert comps["memory_quality"]["value"] == 0.9
    assert comps["task_success"]["value"] == 0.9
    assert comps["calibration"]["value"] == 0.9
    assert comps["thought_acceptance"]["value"] == 0.8
    assert comps["retrieval_success"]["value"] == 0.75
    assert comps["skill_effectiveness"]["value"] == 1.0
    assert comps["tool_reliability"]["value"] == 0.5
    assert report["intelligence"]["missing"] == []
    assert report["intelligence"]["index"] == 85.1
    assert report["quality"]["memory"]["score"] == 0.9
    assert report["quality"]["episodes"]["task_success"] == 0.9
    assert report["speed"]["tool"]["errors"] == 1
    assert "85.1" in format_report(report)
    assert any(r["name"] == "triplex_think" for r in report["recent"])


def test_generation_metrics_ttft_decode_estimate_and_source(tmp_path):
    log = MetricsLog(str(tmp_path))
    empty = log.summary("u", kind="generation")
    assert empty["calls"] == 0 and empty["decode_tokens_per_sec"] is None
    assert empty["ttft_ms"]["avg_ms"] is None and empty["estimated_calls"] == 0

    log.record("u", "deepseek", True, 2000.0, kind="generation", chars=600, tokens=300,
               ttft_ms=500.0, reasoning_tokens=50, estimated=True, source="client")
    log.record("u", "deepseek", True, 1000.0, kind="generation", chars=400, tokens=200,
               ttft_ms=200.0, source="proxy")
    gen = log.summary("u", kind="generation")
    assert gen["calls"] == 2 and gen["errors"] == 0
    assert gen["tokens"]["total"] == 500 and gen["tokens_per_sec"] == round(500 / 3.0, 1)
    assert gen["decode_tokens_per_sec"] == round(500 / 2.3, 1)
    assert gen["ttft_ms"]["avg_ms"] == 350.0 and gen["ttft_ms"]["p50_ms"] == 200.0
    assert gen["ttft_ms"]["p95_ms"] == 500.0
    assert gen["reasoning_tokens"] == 50 and gen["estimated_calls"] == 1
    assert gen["by_source"] == {"client": 1, "proxy": 1}
    assert gen["by_tool"]["deepseek"]["calls"] == 2

    rows = [json.loads(line) for line in open(log._path("u"), encoding="utf-8") if line.strip()]
    assert rows[0]["ttft_ms"] == 500.0 and rows[0]["estimated"] is True
    assert rows[0]["reasoning_tokens"] == 50 and rows[0]["source"] == "client"
    assert rows[1]["ttft_ms"] == 200.0 and rows[1]["source"] == "proxy"
    assert "estimated" not in rows[1] and "reasoning_tokens" not in rows[1]

    # Без TTFT decode-скорость не выдаётся за измеренную.
    log2 = MetricsLog(str(tmp_path / "no_ttft"))
    log2.record("u", "model2", True, 1000.0, kind="generation", tokens=100)
    only = log2.summary("u", kind="generation")
    assert only["tokens_per_sec"] == 100.0
    assert only["decode_tokens_per_sec"] is None
    assert only["ttft_ms"]["avg_ms"] is None


def test_app_records_generation_metric(tmp_path):
    from pulsenet.app import App

    app = App({"LLM_BACKEND": "lmstudio", "TRIPLEX_EXTRACT": "0", "TRIPLEX_MEMORY": "1",
               "PULSENET_SELFDEV": "0", "PULSENET_DATA_DIR": str(tmp_path / "unified")},
              data_dir=str(tmp_path / "data"))
    app._record_episode(uid="u1", chat_id="c1", message="q", answer="hello world",
                        stop_reason="stop", failures=0, trace=[], tools=None,
                        elapsed_ms=1200, tokens_out=42)
    rows = app.metrics.recent("u1", kind="generation", limit=10)
    assert len(rows) == 1
    row = rows[0]
    assert row["kind"] == "generation" and row["tokens"] == 42 and row["ms"] == 1200.0
    assert row["estimated"] is True and row["source"] == "app" and row["ok"] is True
    summary = app.metrics.summary("u1", kind="generation")
    assert summary["tokens_per_sec"] == round(42 / 1.2, 1)


def test_safe_ratio_median_and_skill_effectiveness():
    assert safe_ratio(1, 0) is None
    assert safe_ratio(1, 4) == 0.25
    assert median([]) is None
    assert median([1, 3]) == 2.0
    assert skill_effectiveness(None) is None
    assert skill_effectiveness({}) is None
    candidate = skill_effectiveness({"candidates": [{"runs": 2, "success_rate": 0.5},
                                                    {"runs": 0, "success_rate": 1.0}]})
    assert candidate == 0.5
    active = skill_effectiveness({"active": [{"applies": 1, "success_rate": 1.0},
                                             {"applies": 3, "success_rate": 0.5}],
                                   "candidates": [{"runs": 5, "success_rate": 0.0}]})
    assert active == 0.625
