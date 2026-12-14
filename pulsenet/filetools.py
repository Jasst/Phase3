# -*- coding: utf-8 -*-
"""Файловые инструменты агента: чтение кода и запись в разрешённые корни.

Корни чтения: рабочее пространство агента + AGENT_FILE_ROOTS (по умолчанию CODE_ROOTS).
Корни записи: рабочее пространство + AGENT_FILE_WRITE_ROOTS (по умолчанию только оно).
Пути режутся по realpath: выход за корень, .env, ключи и токены запрещены. Запись
атомарная, прежняя версия файла уходит в .file_history рядом с корнем.
"""
from __future__ import annotations

import ast
import glob
import os
import re
import time
from typing import Dict, List, Optional, Tuple

MAX_READ_BYTES = 200_000
MAX_WRITE_BYTES = 100_000
MAX_READ_LINES = 300
MAX_LIST_FILES = 50
MAX_HITS = 50

TEXT_EXT = {".py", ".pyi", ".js", ".ts", ".tsx", ".jsx", ".vue", ".md", ".txt", ".json",
            ".jsonl", ".yml", ".yaml", ".toml", ".ini", ".cfg", ".conf", ".html", ".css",
            ".svg", ".sh", ".bat", ".ps1", ".sql", ".rs", ".go", ".java", ".c", ".h",
            ".cpp", ".example"}
DENY_DIRS = {"data", "data_unified", "logs", "__pycache__", ".venv", ".git", ".idea",
             ".opencode", ".pytest_cache", ".file_history", "node_modules", "dist", "build",
             ".next", "coverage", ".mypy_cache", ".ruff_cache"}
DENY_NAME = re.compile(
    r"(^\.|secret|passw|credential|^id_rsa|\.pem$|\.key$|"
    r"^tokens?\.sqlite|^mcp_token\.key$|^auth\.db$)", re.I)
HISTORY_DIR = ".file_history"
MAX_OUTLINE_SYMBOLS = 200

# Универсальный outline для языков без AST: только объявления верхнего уровня,
# чтобы карта файла оставалась компактной и не заменяла чтение тела.
_RE_JS = (
    (re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s+([A-Za-z_$][\w$]*)"), "function"),
    (re.compile(r"^\s*(?:export\s+)?(?:default\s+)?class\s+([A-Za-z_$][\w$]*)"), "class"),
    (re.compile(r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*="), "const"),
)
# Запасной путь для Python с синтаксической ошибкой: AST недоступен, но def/class видны.
_RE_PY = (
    (re.compile(r"^\s*(?:async\s+)?def\s+([A-Za-z_]\w*)"), "function"),
    (re.compile(r"^\s*class\s+([A-Za-z_]\w*)"), "class"),
)
_RE_MD = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_RE_SECTION = re.compile(r"^\s*(?:\[[^\]]+\]|[A-Za-z_][\w.-]*:)\s*\S")


class _OutlineVisitor(ast.NodeVisitor):
    """Компактный список определений Python: классы, функции и импорты верхнего уровня."""

    def __init__(self) -> None:
        self.out: List[dict] = []
        self.stack: List[str] = []

    def _add(self, node: ast.AST, kind: str, name: str, signature: str = "") -> None:
        start = min([d.lineno for d in getattr(node, "decorator_list", ()) if hasattr(d, "lineno")]
                    + ([node.lineno] if hasattr(node, "lineno") else [1]))
        self.out.append({"kind": kind, "name": name, "qualname": ".".join(self.stack + [name]),
                         "line": start, "start": start,
                         "end": getattr(node, "end_lineno", None) or start,
                         "signature": signature})

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        bases = ", ".join(ast.unparse(b) if hasattr(ast, "unparse") else getattr(b, "id", "?")
                          for b in node.bases)
        self._add(node, "class", node.name, f"({bases})" if bases else "")
        self.stack.append(node.name)
        self.generic_visit(node)
        self.stack.pop()

    def _visit_def(self, node: ast.AST) -> None:
        sig = ""
        if hasattr(ast, "unparse"):
            try:
                sig = f"({ast.unparse(node.args)})"  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001 — сигнатура не критична для карты
                sig = "(...)"
        self._add(node, "function", node.name, sig)
        self.stack.append(node.name)
        self.generic_visit(node)
        self.stack.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._visit_def(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._visit_def(node)

    def visit_Import(self, node: ast.Import) -> None:
        if not self.stack:
            self._add(node, "import", ", ".join(
                a.name + (f" as {a.asname}" if a.asname else "") for a in node.names))

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if not self.stack:
            names = ", ".join(a.name + (f" as {a.asname}" if a.asname else "")
                              for a in node.names)
            self._add(node, "import", f"{node.module or '.'}: {names}")


def _regex_outline(text: str, ext: str) -> List[dict]:
    out: List[dict] = []
    for n, line in enumerate(text.splitlines(), 1):
        if ext == ".md":
            m = _RE_MD.match(line)
            if m:
                out.append({"kind": "heading", "name": m.group(2).strip(),
                            "qualname": m.group(2).strip(), "line": n, "start": n, "end": n,
                            "signature": f" (h{len(m.group(1))})"})
            continue
        if ext in (".js", ".jsx", ".ts", ".tsx", ".vue", ".py", ".pyi"):
            # Без AST для Python definitions всё равно полезнее, чем пустая карта.
            for rx, kind in (_RE_PY if ext.startswith(".py") else _RE_JS):
                m = rx.match(line)
                if m:
                    out.append({"kind": kind, "name": m.group(1), "qualname": m.group(1),
                                "line": n, "start": n, "end": n, "signature": ""})
                    break
            continue
        if _RE_SECTION.match(line):
            out.append({"kind": "section", "name": line.strip()[:80],
                        "qualname": line.strip()[:80], "line": n, "start": n, "end": n,
                        "signature": ""})
    return out


class FileError(ValueError):
    """Ошибка песочницы или аргументов: текст уходит модели как результат инструмента."""


def parse_roots(spec: str) -> Dict[str, str]:
    roots: Dict[str, str] = {}
    for part in (spec or "").split(";"):
        if "=" in part:
            name, path = part.split("=", 1)
            if name.strip() and path.strip():
                roots[name.strip()] = os.path.realpath(path.strip())
    return roots


def _parts(rel: str) -> List[str]:
    return [p for p in re.split(r"[\\/]", rel or "") if p]


def _denied(rel: str) -> bool:
    return any(p.lower() in DENY_DIRS or DENY_NAME.search(p) for p in _parts(rel))


class FileSandbox:
    """Один слой проверок для file_* инструментов чата."""

    def __init__(self, workspace: str, read_roots: Optional[Dict[str, str]] = None,
                 write_roots: Optional[Dict[str, str]] = None):
        self.read_roots: Dict[str, str] = {"workspace": os.path.realpath(workspace)}
        self.write_roots: Dict[str, str] = {"workspace": os.path.realpath(workspace)}
        for name, path in (read_roots or {}).items():
            self.read_roots.setdefault(name, path)
        for name, path in (write_roots or {}).items():
            self.write_roots.setdefault(name, path)

    # ---------- пути ----------

    def _split(self, path: str, roots: Dict[str, str]) -> Tuple[str, str]:
        """(имя корня, относительный путь). Префикс имени корня сужает выбор."""
        raw = (path or "").strip().replace("\\", "/")
        if not raw:
            raise FileError("пустой путь")
        if os.path.isabs(raw) or raw.startswith(("/", "\\")):
            full = os.path.realpath(raw)
            for name, base in sorted(roots.items()):
                try:
                    if os.path.commonpath([base, full]) == base:
                        return name, os.path.relpath(full, base).replace("\\", "/")
                except ValueError:               # разные диски
                    continue
            raise FileError("абсолютный путь вне разрешённых корней")
        parts = raw.split("/")
        if parts[0] in roots:
            return parts[0], "/".join(parts[1:]) or "."
        return "workspace", raw

    def resolve(self, path: str, write: bool = False) -> Tuple[str, str, str]:
        """(корень, абсолютный путь, относительный путь) с проверкой песочницы."""
        roots = self.write_roots if write else self.read_roots
        if write:
            first = (path or "").strip().replace("\\", "/").split("/")[0]
            # Корень, который виден только на чтение, не должен молча стать
            # папкой внутри workspace: явная ошибка понятнее и безопаснее.
            if first in self.read_roots and first not in self.write_roots:
                raise FileError(f"корень «{first}» доступен только для чтения")
        name, rel = self._split(path, roots)
        base = roots[name]
        full = os.path.realpath(os.path.join(base, rel.replace("/", os.sep)))
        if os.path.commonpath([base, full]) != base:
            raise FileError("путь выходит за разрешённый корень")
        if _denied(rel):
            raise FileError("этот файл или каталог закрыт песочницей (секреты, данные, служебное)")
        return name, full, rel.replace("\\", "/")

    # ---------- чтение ----------

    def _files(self, pattern: str) -> List[dict]:
        name, rel = self._split(pattern or "**/*", self.read_roots)
        base = self.read_roots[name]
        full_pattern = os.path.join(base, rel.replace("/", os.sep))
        out, seen = [], set()
        for raw in glob.glob(full_pattern, recursive=True):
            if not os.path.isfile(raw):
                continue
            full = os.path.realpath(raw)
            if os.path.commonpath([base, full]) != base:
                continue
            rel_path = os.path.relpath(full, base).replace("\\", "/")
            if _denied(rel_path) or os.path.splitext(full)[1].lower() not in TEXT_EXT:
                continue
            try:
                size = os.path.getsize(full)
            except OSError:
                continue
            if size > MAX_READ_BYTES:
                continue
            key = full.lower() if os.name == "nt" else full
            if key in seen:
                continue
            seen.add(key)
            out.append({"root": name, "base": base, "path": rel_path, "abs_path": full,
                        "bytes": size})
        out.sort(key=lambda f: (f["root"], f["path"].lower()))
        return out

    def list(self, pattern: str = "**/*", limit: int = 20) -> dict:
        files = self._files(pattern)
        limit = max(1, min(int(limit), MAX_LIST_FILES))
        return {"status": "ok", "matched": len(files), "truncated": len(files) > limit,
                "files": files[:limit]}

    def read(self, path: str, start: int = 1, end: Optional[int] = None) -> dict:
        name, full, rel = self.resolve(path)
        if not os.path.isfile(full):
            raise FileError(f"файл не найден: {rel}")
        if os.path.getsize(full) > MAX_READ_BYTES:
            raise FileError(f"файл больше {MAX_READ_BYTES} байт")
        with open(full, "r", encoding="utf-8", errors="replace") as fh:
            lines = fh.read().splitlines()
        a = max(1, int(start))
        b = min(len(lines), int(end) if end else a + MAX_READ_LINES - 1)
        text = "\n".join(f"{i:5d}  {lines[i - 1]}" for i in range(a, b + 1))
        return {"status": "ok", "root": name, "path": rel, "abs_path": full,
                "lines_total": len(lines), "from": a, "to": b, "text": text}

    def grep(self, pattern: str, glob_pattern: str = "**/*", regex: bool = False,
             context: int = 1, limit: int = MAX_HITS) -> dict:
        if not (pattern or "").strip():
            raise FileError("пустой шаблон поиска")
        try:
            rx = re.compile(pattern, re.I) if regex else None
        except re.error as exc:
            raise FileError(f"неверный regex: {exc}") from None
        needle = pattern.lower()
        context = max(0, min(int(context), 3))
        limit = max(1, min(int(limit), MAX_HITS))
        hits, extra = [], False
        for f in self._files(glob_pattern):
            with open(f["abs_path"], "r", encoding="utf-8", errors="replace") as fh:
                lines = fh.read().splitlines()
            for n, line in enumerate(lines, 1):
                if (rx.search(line) if rx else needle in line.lower()):
                    if len(hits) >= limit:
                        extra = True
                        break
                    hits.append({"root": f["root"], "path": f["path"], "abs_path": f["abs_path"],
                                 "line": n, "match": line.strip()[:300],
                                 "before": lines[max(0, n - 1 - context):n - 1],
                                 "after": lines[min(len(lines), n):min(len(lines), n + context)]})
            if extra:
                break
        return {"status": "ok", "hits": hits, "truncated": extra}

    def outline(self, path: str, limit: int = MAX_OUTLINE_SYMBOLS) -> dict:
        """Карта файла: определения и заголовки с номерами строк.

        Это дешёвый способ понять структуру, не читая файл целиком: модель
        выбирает нужный символ и запрашивает только его через file_symbol.
        Для Python используется AST, для остальных языков — компактные regex.
        """
        name, full, rel = self.resolve(path)
        if not os.path.isfile(full):
            raise FileError(f"файл не найден: {rel}")
        if os.path.getsize(full) > MAX_READ_BYTES:
            raise FileError(f"файл больше {MAX_READ_BYTES} байт")
        with open(full, "r", encoding="utf-8", errors="replace") as fh:
            text = fh.read()
        ext = os.path.splitext(full)[1].lower()
        symbols: List[dict] = []
        if ext in (".py", ".pyi"):
            try:
                tree = ast.parse(text)
            except SyntaxError:
                pass
            else:
                visitor = _OutlineVisitor()
                visitor.visit(tree)
                symbols = visitor.out
        if not symbols:
            symbols = _regex_outline(text, ext)
        limit = max(1, min(int(limit), MAX_OUTLINE_SYMBOLS))
        return {"status": "ok", "root": name, "path": rel, "abs_path": full,
                "lines_total": len(text.splitlines()), "symbols": symbols[:limit],
                "matched": len(symbols), "truncated": len(symbols) > limit}

    def symbol(self, path: str, symbol: str, context: int = 2) -> dict:
        """Фрагмент файла по имени символа из outline: строки start-context..end+context."""
        needle = (symbol or "").strip()
        if not needle:
            raise FileError("пустое имя символа")
        data = self.outline(path, limit=MAX_OUTLINE_SYMBOLS)
        items = data["symbols"]
        exact = [s for s in items if s.get("name") == needle
                 or s.get("qualname", "").split(".")[-1] == needle]
        if not exact:
            exact = [s for s in items if needle.lower() in str(s.get("name") or "").lower()]
        if not exact:
            names = ", ".join(str(s.get("name")) for s in items[:12]) or "нет определений"
            raise FileError(f"символ «{needle}» не найден. В файле: {names}")
        chosen = exact[0]
        name, full, rel = self.resolve(path)
        if os.path.getsize(full) > MAX_READ_BYTES:
            raise FileError(f"файл больше {MAX_READ_BYTES} байт")
        with open(full, "r", encoding="utf-8", errors="replace") as fh:
            lines = fh.read().splitlines()
        context = max(0, min(int(context), 10))
        start = max(1, int(chosen.get("start") or chosen.get("line") or 1) - context)
        end = min(len(lines), int(chosen.get("end") or chosen.get("line") or start) + context)
        return {"status": "ok", "root": name, "path": rel, "abs_path": full,
                "symbol": chosen, "lines_total": len(lines), "from": start, "to": end,
                "text": "\n".join(f"{i:5d}  {lines[i - 1]}" for i in range(start, end + 1))}

    # ---------- запись ----------

    def _backup(self, base: str, rel: str, full: str) -> str:
        if not os.path.isfile(full):
            return ""
        stamp = time.strftime("%Y%m%dT%H%M%S")
        dest = os.path.join(base, HISTORY_DIR, *rel.split("/"))
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        dest = f"{dest}.{stamp}.bak"
        with open(full, "rb") as src, open(dest, "wb") as dst:
            dst.write(src.read())
        return dest

    def _save(self, name: str, full: str, rel: str, text: str) -> dict:
        """Атомарная запись в разрешённый корень с бэкапом прежней версии."""
        base = self.write_roots[name]
        existed = os.path.isfile(full)
        if len(text.encode("utf-8")) > MAX_WRITE_BYTES:
            raise FileError(f"содержимое больше {MAX_WRITE_BYTES} байт")
        backup = self._backup(base, rel, full) if existed else ""
        os.makedirs(os.path.dirname(full), exist_ok=True)
        tmp = full + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        os.replace(tmp, full)
        return {"status": "ok", "root": name, "path": rel, "abs_path": full,
                "existed": existed, "bytes": len(text.encode("utf-8")),
                "backup": os.path.relpath(backup, base).replace("\\", "/") if backup else ""}

    def write(self, path: str, content: str, patch: bool = False,
              old: str = "", new: str = "") -> dict:
        name, full, rel = self.resolve(path, write=True)
        if os.path.isdir(full):
            raise FileError("путь указывает на каталог")
        if os.path.splitext(full)[1].lower() not in TEXT_EXT:
            raise FileError("расширение не входит в разрешённые текстовые файлы")
        if patch:
            if not os.path.isfile(full):
                raise FileError(f"файл не найден: {rel}")
            with open(full, "r", encoding="utf-8", errors="replace") as fh:
                body = fh.read()
            count = body.count(old or "")
            if not old or count != 1:
                raise FileError(f"фрагмент встречается {count} раз(а); нужен ровно один")
            text = body.replace(old, new, 1)
        else:
            text = str(content or "")
        return self._save(name, full, rel, text)

    def multi_patch(self, path: str, edits: List[dict]) -> dict:
        """Несколько точечных замен за один вызов и одну атомарную запись.

        Все фрагменты проверяются до записи: если хотя бы один не найден или
        встречается больше одного раза, файл остаётся нетронутым. Это дешевле,
        чем серия file_patch, и не оставляет промежуточных состояний.
        """
        if not isinstance(edits, list) or not edits:
            raise FileError("edits: нужен непустой список {old, new}")
        name, full, rel = self.resolve(path, write=True)
        if os.path.isdir(full):
            raise FileError("путь указывает на каталог")
        if os.path.splitext(full)[1].lower() not in TEXT_EXT:
            raise FileError("расширение не входит в разрешённые текстовые файлы")
        if not os.path.isfile(full):
            raise FileError(f"файл не найден: {rel}")
        with open(full, "r", encoding="utf-8", errors="replace") as fh:
            text = fh.read()
        for n, item in enumerate(edits, 1):
            if not isinstance(item, dict):
                raise FileError(f"edits[{n}]: нужен объект {{old, new}}")
            old = str(item.get("old") or "")
            new = str(item.get("new") or "")
            if not old:
                raise FileError(f"edits[{n}]: пустой old")
            count = text.count(old)
            if count != 1:
                raise FileError(f"edits[{n}]: фрагмент встречается {count} раз(а); нужен ровно один")
            text = text.replace(old, new, 1)
        out = self._save(name, full, rel, text)
        out["edits"] = len(edits)
        return out
