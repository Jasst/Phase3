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


def test_outline_and_symbol_for_python(tmp_path):
    fs, _ws, _code = _sandbox(tmp_path)
    fs.write("shape.py", "import os\n\n"
                         "class Shape:\n"
                         "    def area(self, scale=1):\n"
                         "        return scale * 2\n\n"
                         "def top(a, b=1):\n"
                         "    return a + b\n")
    out = fs.outline("shape.py")
    names = [s["qualname"] for s in out["symbols"]]
    assert "Shape" in names and "Shape.area" in names and "top" in names
    area = fs.symbol("shape.py", "area")
    assert "def area" in area["text"] and "return scale * 2" in area["text"]
    with pytest.raises(FileError):
        fs.symbol("shape.py", "missing_symbol")
    # Битый Python не должен оставлять карту пустой: срабатывает regex-запасной путь.
    fs.write("broken.py", "class Ok:\n    pass\n\ndef later(:\n    pass\n")
    assert [s["name"] for s in fs.outline("broken.py")["symbols"]] == ["Ok", "later"]


def test_outline_for_markdown_and_js(tmp_path):
    fs, _ws, _code = _sandbox(tmp_path)
    fs.write("doc.md", "# Заголовок\nтекст\n## Раздел\n")
    heads = [s["name"] for s in fs.outline("doc.md")["symbols"]]
    assert heads == ["Заголовок", "Раздел"]
    fs.write("app.js", "export function run() {}\nclass Box {}\nconst value = 1;\n")
    kinds = {s["name"]: s["kind"] for s in fs.outline("app.js")["symbols"]}
    assert kinds == {"run": "function", "Box": "class", "value": "const"}


def test_multi_patch_is_atomic(tmp_path):
    fs, _ws, _code = _sandbox(tmp_path)
    fs.write("a.md", "один два три")
    out = fs.multi_patch("a.md", [{"old": "один", "new": "1"},
                                  {"old": "три", "new": "3"}])
    assert out["edits"] == 2 and out["bytes"] > 0
    assert "1 два 3" in fs.read("a.md")["text"]
    with pytest.raises(FileError):
        fs.multi_patch("a.md", [{"old": "два", "new": "2"},
                                {"old": "нет-такого", "new": "x"}])
    assert "1 два 3" in fs.read("a.md")["text"]      # ни одна замена не применилась
