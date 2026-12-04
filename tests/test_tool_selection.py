# -*- coding: utf-8 -*-
"""Выбор native-схем под задачу: ядро агентности не тонет в каталоге MCP."""
from pulsenet.tools import CORE_TOOLS, select_tools


def test_select_tools_keeps_core_and_task_relevant():
    names = ["memory_search", "todo_write", "image_generate", "triplex_search",
             "code_audit", "code_glob", "activity_recent", "whoami"]
    specs = {n: {"description": n.replace("_", " ")} for n in names}
    picked = select_tools("нарисуй картинку кота", names, specs, limit=6)
    assert "image_generate" in picked
    assert {"memory_search", "todo_write", "triplex_search"} <= set(picked)
    assert len(picked) <= 6
    assert picked == [n for n in names if n in set(picked)]   # порядок каталога сохранён


def test_select_tools_usage_breaks_ties_without_dropping_core():
    names = ["memory_search", "todo_write", "code_audit", "activity_recent", "whoami"]
    specs = {n: {"description": ""} for n in names}
    plain = select_tools("непонятно", names, specs, limit=3)
    used = select_tools("непонятно", names, specs, limit=3,
                        usage={"activity_recent": 10})
    assert set(CORE_TOOLS) & set(names) <= set(plain)
    assert "activity_recent" in used and len(used) == 3


def test_select_tools_without_limit_returns_all_names():
    names = ["b", "a", "b"]
    assert select_tools("x", names, {}, limit=0) == ["b", "a"]
