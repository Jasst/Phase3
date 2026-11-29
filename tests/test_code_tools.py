# -*- coding: utf-8 -*-
"""Проверка новых код-инструментов MCP: glob-чтение, outline, symbol и аудит."""
import os

from pulsenet.unified_mcp.code import CodeAccess, parse_roots


def _access(root):
    return CodeAccess(parse_roots(f"proj={root}"), allowed_users={"owner"})


def test_glob_read_returns_full_paths_outline_and_symbol_window(tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    src = root / "mod.py"
    src.write_text(
        "# module\n"
        "def deco(fn):\n"
        "    return fn\n"
        "\n"
        "@deco\n"
        "def target(a, b=1):\n"
        "    return a + b\n",
        encoding="utf-8",
    )
    ca = _access(str(root))

    listing = ca.glob_read("owner", "proj/*.py")
    assert listing["status"] == "ok"
    assert listing["files"][0]["path"].replace("\\", "/") == "mod.py"
    assert listing["files"][0]["abs_path"].replace("\\", "/") == str(src).replace("\\", "/")
    assert listing["files"][0]["sha256"]
    assert [o["name"] for o in listing["files"][0]["outline"]] == ["deco", "target"]

    symbol = ca.glob_read("owner", "proj/*.py", symbol="target", content=True, context=1)
    item = symbol["files"][0]
    assert item["symbol_found"] is True
    assert item["symbol_qualname"] == "target"
    assert "@deco" in item["text"] and "def target" in item["text"]
    assert item["from"] == 4 and item["to"] == 7

    # abs_path из ответа принимается обратно — агент не угадывает root/subdir
    same = ca.glob_read("owner", item["abs_path"])
    assert same["files"][0]["path"].replace("\\", "/") == "mod.py"


def test_audit_reports_regex_text_symbols_and_checksums(tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    src = root / "mod.py"
    src.write_text(
        "def alpha():\n"
        "    return 1\n"
        "\n"
        "class Beta:\n"
        "    pass\n"
        "\n"
        "def target(x):\n"
        "    return x\n",
        encoding="utf-8",
    )
    ca = _access(str(root))

    text = ca.audit("owner", r"^(def|class)\s+\w+", glob="proj/*.py", regex=True, context=1)
    assert text["status"] == "ok"
    assert text["audit"]["regex"] is True
    assert text["audit"]["files_scanned"] == 1
    assert [h["line"] for h in text["hits"]] == [1, 4, 7]
    assert all(len(h["sha256"]) == 64 for h in text["hits"])
    assert text["hits"][0]["before"] == []
    assert text["hits"][0]["after"] == ["    return 1"]

    symbols = ca.audit("owner", "target", glob="proj/*.py", symbols_only=True)
    assert symbols["audit"]["symbols_only"] is True
    assert symbols["hits"][0]["kind"] == "function"
    assert symbols["hits"][0]["symbol"] == "target"
    assert "target" in symbols["hits"][0]["match"] and "(x)" in symbols["hits"][0]["match"]


def test_code_tools_report_limits_and_denied_files(tmp_path):
    root = tmp_path / "proj"
    (root / "deep").mkdir(parents=True)
    for i in range(3):
        (root / "deep" / f"f{i}.py").write_text(f"value = {i}\n", encoding="utf-8")
    (root / ".env").write_text("SECRET=1", encoding="utf-8")
    ca = _access(str(root))

    limited = ca.glob_read("owner", "proj/**/*.py", limit=2)
    assert limited["audit"]["matched"] == 2
    assert limited["audit"]["truncated"] is True
    assert ca.glob_read("owner", "proj/.env")["files"] == []
    assert limited["audit"]["roots"]["proj"] == os.path.realpath(str(root))
    assert "CODE_ROOTS" in CodeAccess({}, {"owner"}).glob_read("owner", "proj/*.py")["message"]


def test_audit_invalid_regex_is_error(tmp_path):
    ca = _access(str(tmp_path))
    r = ca.audit("owner", "[", regex=True)
    assert r["status"] == "error" and "regex" in r["message"]
