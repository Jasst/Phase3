# -*- coding: utf-8 -*-
"""Файловые инструменты: песочница, лимиты, запись с бэкапом."""
from __future__ import annotations

import pytest

from pulsenet.filetools import FileError, FileSandbox


def _sandbox(tmp_path):
    ws = tmp_path / "ws"
    code = tmp_path / "code"
    ws.mkdir()
    code.mkdir()
    return FileSandbox(str(ws), {"code": str(code)}, {}), ws, code


def test_write_read_and_backup(tmp_path):
    fs, ws, _code = _sandbox(tmp_path)
    out = fs.write("notes/idea.md", "# Идея\nстрока")
    assert out["existed"] is False and out["bytes"] > 0
    assert "строка" in fs.read("notes/idea.md")["text"]
    fs.write("notes/idea.md", "# Идея v2")
    assert fs.read("notes/idea.md")["text"].endswith("# Идея v2")
    assert list((ws / ".file_history").rglob("*.bak"))


def test_read_code_root_and_deny_secret(tmp_path):
    fs, _ws, code = _sandbox(tmp_path)
    (code / "mod.py").write_text("def hello():\n    return 1\n", encoding="utf-8")
    assert "def hello" in fs.read("code/mod.py")["text"]
    (code / ".env").write_text("SECRET=1", encoding="utf-8")
    with pytest.raises(FileError):
        fs.read("code/.env")


def test_escape_and_readonly_root(tmp_path):
    fs, _ws, _code = _sandbox(tmp_path)
    with pytest.raises(FileError):
        fs.read("../../etc/passwd")
    with pytest.raises(FileError):
        fs.write("code/hack.py", "x = 1")          # code доступен только для чтения


def test_patch_requires_unique_fragment(tmp_path):
    fs, _ws, _code = _sandbox(tmp_path)
    fs.write("a.md", "один два один")
    with pytest.raises(FileError):
        fs.write("a.md", "", patch=True, old="один", new="три")
    fs.write("a.md", "", patch=True, old="два", new="2")
    assert "один 2 один" in fs.read("a.md")["text"]


def test_grep_and_list(tmp_path):
    fs, _ws, _code = _sandbox(tmp_path)
    fs.write("x.py", "def alpha():\n    return 'beta'\n")
    fs.write("y.md", "# beta\n")
    assert {h["path"] for h in fs.grep("beta")["hits"]} == {"x.py", "y.md"}
    assert {f["path"] for f in fs.list("**/*")["files"]} >= {"x.py", "y.md"}
