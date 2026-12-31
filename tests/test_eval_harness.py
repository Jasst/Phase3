# -*- coding: utf-8 -*-
"""Замороженный eval-набор агента: детерминированный прогон и метрики SELFDEV §8."""
import importlib.util
from pathlib import Path

import pytest


def _load_eval():
    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location("agent_eval", root / "eval" / "agent_eval.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def eval_module():
    return _load_eval()


def test_frozen_task_set_shape(eval_module):
    tasks = eval_module._load_tasks(eval_module.TASKS_PATH)
    assert 40 <= len(tasks) == 50 <= 60
    ids = [t["id"] for t in tasks]
    assert len(set(ids)) == len(ids)
    kinds = {t["kind"] for t in tasks}
    assert {"think", "recall", "evidence", "health", "quality", "stats", "facts",
            "code_audit", "code_glob", "code_references", "code_tree", "code_git"} <= kinds
    task_shapes = {}
    for task in tasks:
        if task["kind"] == "think":
            fid = tuple(task["expect"]["fact"])
            task_shapes.setdefault("facts", set()).add(fid)
    assert len(task_shapes["facts"]) >= 10


def test_eval_harness_metrics_are_honest_and_complete(eval_module):
    out = eval_module.run_eval()
    assert out["suite"] == "pulsenet-agent-eval" and out["version"] == 1
    assert out["tasks_total"] == 50 and out["tasks_passed"] == 50
    assert out["ok"] is True and out["failures"] == []

    metrics = out["metrics"]
    assert metrics["task_success"] == 1.0
    assert metrics["tool_error_rate"] == 0.0
    assert metrics["regression_rate"] == 0.0
    assert metrics["baseline_source"] == "frozen_expectations"
    assert metrics["skill_reuse_rate"] == pytest.approx(0.68, abs=1e-4)
    assert metrics["self_reinforcement_ratio"] == 0.0
    assert 0.0 <= metrics["brier"] <= 0.25
    assert metrics["time_to_answer"]["tasks"] == 50
    assert metrics["time_to_answer"]["mean_ms"] is not None
    assert metrics["time_to_answer"]["p95_ms"] >= metrics["time_to_answer"]["p50_ms"]
    top5 = metrics["retrieval_top5_hit_rate"]
    assert metrics["retrieval_top5_tasks"] == 24
    assert top5 is not None and 0.8 <= top5 <= 1.0

    speed = metrics["speed"]
    assert speed["tool_calls"] == 50 and speed["tool_errors"] == 0
    assert speed["total_wall_ms"] > 0
    assert speed["latency_ms"]["p50_ms"] is not None
    assert 0.0 <= speed["latency_score"] <= 100.0
    assert speed["chars_per_sec"] > 0 and speed["tokens_per_sec"] > 0
    assert speed["by_tool"]["code_git"]["calls"] == 2
    assert "оценка" in speed["tokens_note"]

    quality = metrics["quality"]
    assert quality["memory_score"] == 1.0
    assert quality["thought_acceptance"] == 1.0
    assert quality["retrieval_success"] == 1.0
    assert quality["skill_effectiveness"] == 1.0

    intel = out["intelligence"]
    assert intel["scale"] == "0-100" and intel["missing"] == []
    assert intel["index"] is not None and intel["index"] > 90
    assert intel["available_weight"] == pytest.approx(1.0)
    assert "не IQ" in intel["note"]

    cats = out["by_category"]
    assert cats["graph"]["total"] == 16 and cats["graph"]["task_success"] == 1.0
    assert cats["recall"]["total"] == 8 and cats["recall"]["top5_hit_rate"] == 1.0
    assert cats["evidence"]["total"] == 4 and cats["diagnostics"]["total"] == 4
    assert cats["code"]["total"] == 18 and cats["code"]["task_success"] == 1.0
    assert 0.8 <= cats["graph"]["top5_hit_rate"] <= 1.0


def test_regression_rate_against_file_baseline(eval_module):
    results = [{"id": "a", "ok": False}, {"id": "b", "ok": True}, {"id": "c", "ok": True}]
    rate, source = eval_module._regression_rate(
        results, {"results": [{"id": "a", "ok": True}, {"id": "b", "ok": False},
                              {"id": "c", "ok": True}]})
    assert source == "file"
    # в baseline прошли a и c; сейчас упала только a
    assert rate == 0.5
    rate, source = eval_module._regression_rate(results, None)
    assert source == "frozen_expectations" and rate == pytest.approx(1 / 3, abs=1e-4)
