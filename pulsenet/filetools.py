# -*- coding: utf-8 -*-
"""Файловые инструменты агента: чтение кода и запись в разрешённые корни.

Корни чтения: рабочее пространство агента + AGENT_FILE_ROOTS (по умолчанию CODE_ROOTS).
Корни записи: рабочее пространство + AGENT_FILE_WRITE_ROOTS (по умолчанию только оно).
Пути режутся по realpath: выход за корень, .env, ключи и токены запрещены. Запись
атомарная, прежняя версия файла уходит в .file_history рядом с корнем.
"""
from __future__ import annotations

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
             ".opencode", ".pytest_cache", ".file_history"}
DENY_NAME = re.compile(
    r"(^\.|secret|passw|credential|^id_rsa|\.pem$|\.key$|"
    r"^tokens?\.sqlite|^mcp_token\.key$|^auth\.db$)", re.I)
HISTORY_DIR = ".file_history"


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

    def write(self, path: str, content: str, patch: bool = False,
              old: str = "", new: str = "") -> dict:
        name, full, rel = self.resolve(path, write=True)
        if os.path.isdir(full):
            raise FileError("путь указывает на каталог")
        if os.path.splitext(full)[1].lower() not in TEXT_EXT:
            raise FileError("расширение не входит в разрешённые текстовые файлы")
        base = self.write_roots[name]
        existed = os.path.isfile(full)
        if patch:
            if not existed:
                raise FileError(f"файл не найден: {rel}")
            with open(full, "r", encoding="utf-8", errors="replace") as fh:
                body = fh.read()
            count = body.count(old or "")
            if not old or count != 1:
                raise FileError(f"фрагмент встречается {count} раз(а); нужен ровно один")
            text = body.replace(old, new, 1)
        else:
            text = str(content or "")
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
