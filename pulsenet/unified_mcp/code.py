# -*- coding: utf-8 -*-
"""Чтение кода для агентов: glob-доступ и аудит вместо трёх разрозненных инструментов.

Инструменты:
  code_glob  — найти файлы по glob, вернуть полные пути, outline и нужный фрагмент;
  code_audit — найти текст/regex/определения по всем файлам, вернуть полные пути,
               контекст и SHA-256 founding-файлов для проверяемости.

Формат CODE_ROOTS: name=/абсолютный/путь;name2=/путь2. Все пути режутся по realpath:
выход за корень и симлинки наружу запрещены. Файлы с секретами (.env, ключи, токены)
не отдаются. Старые code_list/code_read/code_search удалены намеренно: они заставляли
агента делать несколько вызовов и не возвращали полный путь.
"""
from __future__ import annotations

import ast
import glob
import hashlib
import os
import re
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

MAX_FILE_BYTES = 200_000
MAX_READ_LINES = 300
TOOL_VERSION = "2.1.0"

TEXT_EXT = {".py", ".pyi", ".js", ".ts", ".tsx", ".jsx", ".vue", ".md", ".txt", ".json",
            ".jsonl", ".yml", ".yaml", ".toml", ".ini", ".cfg", ".conf", ".html", ".css",
            ".svg", ".sh", ".bat", ".ps1", ".sql", ".rs", ".go", ".java", ".c", ".h",
            ".cpp", ".example"}
# Точные имена каталогов раньше проверялись только по «точке в начале»: data_unified
# и __pycache__ проходили, поэтому инструмент чтения кода отдавал личные заметки
# и скиллы из data_unified. Запрещаем по компоненту пути, а не по подстроке.
DENY_DIRS = {"data", "data_unified", "logs", "__pycache__", ".venv", ".git", ".idea",
             ".opencode", ".pytest_cache"}
# «token» убран: он скрывал обычный tests/test_triplex_tokens.py. Секреты маскируются
# по точным суффиксам и-name, а не по любому упоминанию слова.
DENY_NAME = re.compile(
    r"(^\.|secret|passw|credential|^id_rsa|\.pem$|\.key$|"
    r"^tokens?\.sqlite|^mcp_token\.key$|^auth\.db$)", re.I)

_RE_JS = (
    (re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s+([A-Za-z_$][\w$]*)"), "function"),
    (re.compile(r"^\s*(?:export\s+)?(?:default\s+)?class\s+([A-Za-z_$][\w$]*)"), "class"),
    (re.compile(r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*="), "const"),
)
_RE_MD = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_RE_SECTION = re.compile(r"^\s*(?:\[[^\]]+\]|[A-Za-z_][\w.-]*:)\s*\S")


def parse_roots(spec: str) -> Dict[str, str]:
    roots: Dict[str, str] = {}
    for part in (spec or "").split(";"):
        if "=" in part:
            name, path = part.split("=", 1)
            if name.strip() and path.strip():
                roots[name.strip()] = os.path.realpath(path.strip())
    return roots


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _parts(rel: str) -> List[str]:
    return [p for p in re.split(r"[\\/]", rel or "") if p]


def _denied(rel: str) -> bool:
    """Запрет по точным именам каталогов/файлов, а не по подстроке в любом слове."""
    return any(p.lower() in DENY_DIRS or DENY_NAME.search(p) for p in _parts(rel))


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(65536), b""):
            h.update(block)
    return h.hexdigest()


def _numbered(lines: List[str], start: int, end: int) -> str:
    return "\n".join(f"{i:5d}  {lines[i - 1]}" for i in range(start, end + 1))


class _OutlineVisitor(ast.NodeVisitor):
    def __init__(self) -> None:
        self.out: List[dict] = []
        self.stack: List[str] = []

    def _add(self, node: ast.AST, kind: str, name: str, signature: str = "") -> None:
        start = min([d.lineno for d in getattr(node, "decorator_list", ()) if hasattr(d, "lineno")]
                    + ([node.lineno] if hasattr(node, "lineno") else [1]))
        self.out.append({
            "kind": kind,
            "name": name,
            "qualname": ".".join(self.stack + [name]),
            "line": start,
            "start": start,
            "end": getattr(node, "end_lineno", None) or start,
            "signature": signature,
        })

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
            except Exception:  # noqa: BLE001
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
            self._add(node, "import", ", ".join(a.name + (f" as {a.asname}" if a.asname else "")
                                                for a in node.names))

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if not self.stack:
            names = ", ".join(a.name + (f" as {a.asname}" if a.asname else "") for a in node.names)
            self._add(node, "import", f"{node.module or '.'}: {names}")


class CodeAccess:
    def __init__(self, roots: Dict[str, str], allowed_users: set):
        self.roots = roots
        self.allowed_users = allowed_users

    def _check(self, uid: str) -> Optional[str]:
        if uid not in self.allowed_users:
            return "доступ к коду не разрешён для этого пользователя"
        return None

    def _targets(self, pattern: str) -> Tuple[List[Tuple[str, str, str]], Optional[str]]:
        """Префикс именем корня сужает поиск; абсолютный путь внутри корня принимается как есть."""
        p = (pattern or "").strip().replace("\\", "/")
        if not p:
            return [], "пустой glob-шаблон"
        if os.path.isabs(p) or p.startswith(("/", "\\")):
            full = os.path.realpath(p)
            for name, base in sorted(self.roots.items()):
                try:
                    if os.path.commonpath([base, full]) == base:
                        return [(name, base, os.path.relpath(full, base).replace("\\", "/"))], None
                except ValueError:  # разные диски
                    continue
            return [], "абсолютный путь вне CODE_ROOTS"
        parts = p.split("/")
        if parts[0] in self.roots:
            return [(parts[0], self.roots[parts[0]], "/".join(parts[1:]) or "**/*")], None
        return [(name, base, p) for name, base in sorted(self.roots.items())], None

    def _iter_files(self, targets: List[Tuple[str, str, str]], files_limit: int) -> Tuple[List[dict], bool, int]:
        """Возвращает (файлы до лимита, признак усечения, всего совпало)."""
        seen: set = set()
        files: List[dict] = []
        for name, base, rel_pattern in targets:
            full_pattern = os.path.join(base, rel_pattern.replace("/", os.sep))
            for raw in glob.glob(full_pattern, recursive=True):
                if not os.path.isfile(raw):
                    continue
                full = os.path.realpath(raw)
                if os.path.commonpath([base, full]) != base:
                    continue
                rel = os.path.relpath(full, base).replace("\\", "/")
                if _denied(rel) or os.path.splitext(full)[1].lower() not in TEXT_EXT:
                    continue
                try:
                    size = os.path.getsize(full)
                except OSError:
                    continue
                if size > MAX_FILE_BYTES:
                    continue
                key = full.lower() if os.name == "nt" else full
                if key in seen:
                    continue
                seen.add(key)
                files.append({
                    "root": name,
                    "base": base,
                    "path": rel,
                    "abs_path": full,
                    "bytes": size,
                    "mtime": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(os.path.getmtime(full))),
                })
        files.sort(key=lambda f: (f["root"], f["path"].lower()))
        matched_total = len(files)
        if files_limit and matched_total > files_limit:
            return files[:files_limit], True, matched_total
        return files, False, matched_total

    @staticmethod
    def _read_text(path: str) -> str:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read()

    def _outline(self, path: str, rel: str) -> List[dict]:
        text = self._read_text(path)
        ext = os.path.splitext(rel)[1].lower()
        if ext == ".py":
            try:
                tree = ast.parse(text)
            except SyntaxError:
                pass
            else:
                visitor = _OutlineVisitor()
                visitor.visit(tree)
                return visitor.out
        out: List[dict] = []
        for n, line in enumerate(text.splitlines(), 1):
            if ext == ".md":
                m = _RE_MD.match(line)
                if m:
                    out.append({"kind": "heading", "name": m.group(2).strip(),
                                "qualname": m.group(2).strip(), "line": n, "start": n, "end": n,
                                "signature": "#" * len(m.group(1))})
            elif ext in (".js", ".jsx", ".ts", ".tsx"):
                for rx, kind in _RE_JS:
                    m = rx.match(line)
                    if m:
                        out.append({"kind": kind, "name": m.group(1), "qualname": m.group(1),
                                    "line": n, "start": n, "end": n, "signature": ""})
                        break
            elif _RE_SECTION.match(line):
                out.append({"kind": "section", "name": line.strip()[:80],
                            "qualname": line.strip()[:80], "line": n, "start": n, "end": n,
                            "signature": ""})
        return out

    @staticmethod
    def _symbol_span(outline: List[dict], symbol: str, total: int,
                     context: int) -> Tuple[Optional[int], Optional[int], Optional[dict]]:
        needle = (symbol or "").strip()
        if not needle:
            return None, None, None
        exact = [o for o in outline if o.get("name") == needle
                 or o.get("qualname", "").split(".")[-1] == needle]
        if not exact:
            exact = [o for o in outline if needle.lower() in o.get("name", "").lower()]
        if not exact:
            return None, None, None
        exact.sort(key=lambda o: (0 if o["kind"] in ("function", "class") else 1, o["start"]))
        found = exact[0]
        start = max(1, found["start"] - context)
        end = min(total, found["end"] + context)
        return start, end, found

    def glob_read(self, uid: str, pattern: str, content: bool = False, start: int = 1,
                  end: Optional[int] = None, symbol: str = "", outline: bool = True,
                  context: int = 2, limit: int = 20) -> Dict[str, Any]:
        if err := self._check(uid):
            return {"status": "error", "message": err}
        if not self.roots:
            return {"status": "error", "message": "CODE_ROOTS не настроен: добавьте NAME=/путь в .env и перезапустите"}
        targets, err = self._targets(pattern)
        if err:
            return {"status": "error", "message": err}
        files, truncated, matched_total = self._iter_files(targets, limit)
        items: List[dict] = []
        for f in files:
            text = self._read_text(f["abs_path"])
            lines = text.splitlines()
            want_outline = outline or bool(symbol)
            tree = self._outline(f["abs_path"], f["path"]) if want_outline else []
            item = dict(f)
            item["lines_total"] = len(lines)
            item["sha256"] = _sha256(f["abs_path"])
            if want_outline:
                item["outline"] = tree
            if symbol:
                a, b, found = self._symbol_span(tree, symbol, len(lines), context)
                item["symbol"] = symbol
                item["symbol_found"] = found is not None
                if found is not None:
                    item["symbol_kind"] = found["kind"]
                    item["symbol_qualname"] = found["qualname"]
                if a is not None and content:
                    item["from"], item["to"] = a, b
                    item["text"] = _numbered(lines, a, b)
            elif content:
                a = max(1, int(start))
                b = min(len(lines), int(end) if end else a + MAX_READ_LINES - 1)
                item["from"], item["to"] = a, b
                item["text"] = _numbered(lines, a, b) if lines else ""
            items.append(item)
        return {
            "status": "ok",
            "tool": "code_glob",
            "version": TOOL_VERSION,
            "audit": {
                "generated_at": _now(),
                "roots": {k: v for k, v in sorted(self.roots.items())},
                "pattern": pattern,
                "matched": len(files),
                "matched_total": matched_total,
                "returned": len(items),
                "truncated": truncated,
                "hash": "sha256",
                "max_file_bytes": MAX_FILE_BYTES,
            },
            "files": items,
        }

    def audit(self, uid: str, pattern: str, glob: str = "**/*", regex: bool = False,
              context: int = 1, symbols_only: bool = False, limit: int = 50,
              files_limit: int = 200, hashes: bool = True) -> Dict[str, Any]:
        if err := self._check(uid):
            return {"status": "error", "message": err}
        if not self.roots:
            return {"status": "error", "message": "CODE_ROOTS не настроен: добавьте NAME=/путь в .env и перезапустите"}
        if not pattern:
            return {"status": "error", "message": "пустой шаблон поиска"}
        targets, err = self._targets(glob)
        if err:
            return {"status": "error", "message": err}
        try:
            rx = re.compile(pattern, re.I) if regex else None
        except re.error as exc:
            return {"status": "error", "message": f"неверный regex: {exc}"}
        needle = pattern.lower()
        files, files_truncated, _ = self._iter_files(targets, files_limit)
        hits: List[dict] = []
        extra_hits = False

        def _add(hit: dict) -> None:
            """Собираем не больше limit хитов, но продолжаем поиск, чтобы знать о хвосте."""
            nonlocal extra_hits
            if len(hits) < limit:
                hits.append(hit)
            else:
                extra_hits = True

        for f in files:
            text = self._read_text(f["abs_path"])
            lines = text.splitlines()
            found: List[dict] = []
            if symbols_only:
                for o in self._outline(f["abs_path"], f["path"]):
                    name = o.get("qualname") or o.get("name") or ""
                    if (rx.search(name) if rx else needle in name.lower()):
                        a, b, _ = self._symbol_span([o], o["name"], len(lines), context)
                        found.append({
                            "root": f["root"], "path": f["path"], "abs_path": f["abs_path"],
                            "line": o["line"], "kind": o["kind"], "symbol": o["qualname"],
                            "match": (o["qualname"] + (" " + o["signature"] if o["signature"] else "")),
                            "before": lines[max(0, o["line"] - 1 - context):o["line"] - 1],
                            "after": lines[min(len(lines), o["end"]):min(len(lines), o["end"] + context)],
                            "from": a, "to": b,
                        })
            else:
                for n, line in enumerate(lines, 1):
                    if (rx.search(line) if rx else needle in line.lower()):
                        found.append({
                            "root": f["root"], "path": f["path"], "abs_path": f["abs_path"],
                            "line": n, "kind": "text", "match": line.strip()[:300],
                            "before": lines[max(0, n - 1 - context):n - 1],
                            "after": lines[min(len(lines), n):min(len(lines), n + context)],
                        })
            if not found:
                continue
            digest = _sha256(f["abs_path"]) if hashes else None
            for h in found:
                if digest is not None:
                    h["sha256"] = digest
                _add(h)
        hits_truncated = extra_hits
        return {
            "status": "ok",
            "tool": "code_audit",
            "version": TOOL_VERSION,
            "audit": {
                "generated_at": _now(),
                "roots": {k: v for k, v in sorted(self.roots.items())},
                "pattern": pattern,
                "glob": glob,
                "regex": bool(rx),
                "symbols_only": symbols_only,
                "files_scanned": len(files),
                "files_truncated": files_truncated,
                "hits": len(hits),
                "truncated": hits_truncated,
                "hash": "sha256" if hashes else None,
                "context": context,
            },
            "hits": hits,
        }
