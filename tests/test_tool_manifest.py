# -*- coding: utf-8 -*-
"""Документация не должна расходиться с фактическим каталогом инструментов."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_documented_tool_count_matches_registered_tools():
    server = (ROOT / "pulsenet" / "unified_mcp" / "server.py").read_text(encoding="utf-8")
    registered = len(re.findall(r"@mcp\.tool\(\)", server))
    assert registered > 0

    docs = (ROOT / "docs" / "MCP.md").read_text(encoding="utf-8")
    heading = re.search(r"^## Инструменты \((\d+)\)$", docs, re.M)
    assert heading, "в docs/MCP.md нет заголовка «Инструменты (N)»"
    assert int(heading.group(1)) == registered

    check = re.search(r"должен вернуть (\d+) инструмент(?:а|ов)?", docs)
    assert check, "в docs/MCP.md нет инструкции проверки tools/list"
    assert int(check.group(1)) == registered


def test_triplex_search_exposes_open_question_controls():
    server = (ROOT / "pulsenet" / "unified_mcp" / "server.py").read_text(encoding="utf-8")
    block = server[server.index("def triplex_search("):server.index("def triplex_think(")]
    for token in ("open_questions_limit", "min_confidence",
                  "open_questions_limit=open_questions_limit",
                  "min_confidence=min_confidence"):
        assert token in block, token
