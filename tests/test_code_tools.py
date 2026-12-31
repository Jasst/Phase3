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
    assert limited["audit"]["matched_total"] == 3
    assert limited["audit"]["truncated"] is True
    assert ca.glob_read("owner", "proj/.env")["files"] == []
    assert limited["audit"]["roots"]["proj"] == os.path.realpath(str(root))
    assert "CODE_ROOTS" in CodeAccess({}, {"owner"}).glob_read("owner", "proj/*.py")["message"]


def test_audit_invalid_regex_is_error(tmp_path):
    ca = _access(str(tmp_path))
    r = ca.audit("owner", "[", regex=True)
    assert r["status"] == "error" and "regex" in r["message"]


def test_deny_rules_are_exact_and_do_not_hide_test_names(tmp_path):
    root = tmp_path / "proj"
    (root / "tests").mkdir(parents=True)
    (root / "data_unified" / "notes").mkdir(parents=True)
    (root / "eval").mkdir()
    (root / "web").mkdir()
    (root / "tests" / "test_triplex_tokens.py").write_text("value = 1\n", encoding="utf-8")
    (root / "data_unified" / "notes" / "private.md").write_text("личная заметка\n", encoding="utf-8")
    (root / ".env").write_text("SECRET=1", encoding="utf-8")
    (root / "nginx.conf").write_text("server {}\n", encoding="utf-8")
    (root / "eval" / "gold.jsonl").write_text("{}\n", encoding="utf-8")
    (root / "web" / "icon.svg").write_text("<svg/>\n", encoding="utf-8")
    ca = _access(str(root))

    py = ca.glob_read("owner", "proj/**/*.py")
    assert [f["path"].replace("\\", "/") for f in py["files"]] == ["tests/test_triplex_tokens.py"]
    assert ca.glob_read("owner", "proj/**/*.md")["files"] == []

    for pattern, expected in (
        ("proj/**/*.conf", "nginx.conf"),
        ("proj/**/*.jsonl", "eval/gold.jsonl"),
        ("proj/**/*.svg", "web/icon.svg"),
    ):
        got = ca.glob_read("owner", pattern)["files"]
        assert [f["path"].replace("\\", "/") for f in got] == [expected]

    assert ca.glob_read("owner", "proj/.env")["files"] == []


def test_audit_truncated_only_when_more_hits_exist(tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    (root / "mod.py").write_text("\n".join(f"x = {i}" for i in range(3)) + "\n", encoding="utf-8")
    ca = _access(str(root))

    exact = ca.audit("owner", "x =", glob="proj/*.py", limit=3)
    assert exact["audit"]["hits"] == 3
    assert exact["audit"]["truncated"] is False

    more = ca.audit("owner", "x =", glob="proj/*.py", limit=2)
    assert more["audit"]["hits"] == 2
    assert more["audit"]["truncated"] is True


def test_code_audit_relevance_matches_total_and_count_only(tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    (root / "a.py").write_text("foo = 1\n", encoding="utf-8")
    (root / "b.py").write_text("foo = 1\nfoo = 2\nfoo = 3\n", encoding="utf-8")
    ca = _access(str(root))

    by_path = ca.audit("owner", "foo", glob="proj/*.py")
    assert [h["path"] for h in by_path["hits"]] == ["a.py", "b.py", "b.py", "b.py"]
    assert by_path["audit"]["sort"] == "path"
    assert by_path["audit"]["matches_total"] == 4

    ranked = ca.audit("owner", "foo", glob="proj/*.py", sort="relevance", limit=2)
    assert ranked["audit"]["sort"] == "relevance"
    assert [h["path"] for h in ranked["hits"]] == ["b.py", "b.py"]
    assert ranked["audit"]["hits"] == 2
    assert ranked["audit"]["matches_total"] == 4
    assert ranked["audit"]["truncated"] is True

    counted = ca.audit("owner", "foo", glob="proj/*.py", count_only=True, sort="relevance")
    assert counted["audit"]["hits"] == 4 and counted["audit"]["matches_total"] == 4
    assert [(c["path"], c["count"]) for c in counted["counts"]] == [("b.py", 3), ("a.py", 1)]
    assert counted["audit"]["truncated"] is False

    fallback = ca.audit("owner", "foo", glob="proj/*.py", sort="unknown")
    assert fallback["audit"]["sort"] == "path"


def test_code_glob_audit_extensions_and_bytes_total(tmp_path):
    root = tmp_path / "proj"
    (root / "pkg").mkdir(parents=True)
    py = root / "pkg" / "a.py"
    md = root / "README.md"
    py.write_text("x = 1\n", encoding="utf-8")
    md.write_text("hello\n", encoding="utf-8")
    ca = _access(str(root))
    listing = ca.glob_read("owner", "proj/**/*")
    paths = [f["path"] for f in listing["files"]]
    assert sorted(paths) == ["README.md", "pkg/a.py"]
    assert listing["audit"]["extensions"] == {".md": 1, ".py": 1}
    assert listing["audit"]["bytes_total"] == py.stat().st_size + md.stat().st_size


def test_code_references_separates_definitions_from_usages(tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    (root / "a.py").write_text(
        "def foo():\n"
        "    return 1\n"
        "\n"
        "print(foo())\n"
        "foo()\n",
        encoding="utf-8",
    )
    (root / "b.py").write_text("from a import foo\nfoo()\n", encoding="utf-8")
    ca = _access(str(root))
    refs = ca.references("owner", "foo", glob="proj/**/*.py")
    assert refs["status"] == "ok" and refs["tool"] == "code_references"
    assert len(refs["hits"]) == 5
    assert refs["definition_count"] == 1 and len(refs["definitions"]) == 1
    assert refs["usage_count"] == 4
    definition = refs["definitions"][0]
    assert definition["path"] == "a.py" and definition["line"] == 1
    assert definition["is_definition"] is True and definition["definition_kind"] == "function"
    assert definition["symbol"] == "foo"
    for hit in refs["hits"]:
        if hit is definition:
            continue
        assert hit["is_definition"] is False
        assert "definition_kind" not in hit


def test_code_git_status_clean_and_dirty(tmp_path):
    import shutil
    import subprocess

    if not shutil.which("git"):
        pytest.skip("git недоступен")
    root = tmp_path / "proj"
    root.mkdir()
    (root / "a.py").write_text("x = 1\n", encoding="utf-8")

    def git(*args):
        proc = subprocess.run(
            ["git", "-C", str(root), "-c", "user.name=Test", "-c", "user.email=t@example.invalid",
             *args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20)
        assert proc.returncode == 0, proc.stderr
        return proc.stdout

    git("init", "-q")
    git("add", "-A")
    git("commit", "-q", "-m", "init")
    ca = _access(str(root))

    clean = ca.git("owner", action="status")
    assert clean["status"] == "ok" and clean["action"] == "status"
    assert clean["clean"] is True and clean["entries"] == [] and clean["count"] == 0
    assert clean["branch"].strip() and clean["truncated"] is False

    (root / "a.py").write_text("x = 2\n", encoding="utf-8")
    dirty = ca.git("owner", action="status", path="proj/a.py")
    assert dirty["clean"] is False and dirty["count"] == 1
    assert "a.py" in dirty["entries"][0]

    bad = ca.git("owner", action="unknown")
    assert bad["status"] == "error" and "status" in bad["message"]
