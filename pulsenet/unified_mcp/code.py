# -*- coding: utf-8 -*-
"""Чтение кода для агентов: glob-доступ, дерево, аудит, ссылки и read-only git.

Инструменты:
  code_glob      — найти файлы по glob, вернуть полные пути, outline и нужный фрагмент;
  code_audit     — найти текст/regex/определения по файлам, вернуть полные пути,
                   контекст и SHA-256 founding-файлов для проверяемости;
  code_tree      — дерево каталогов внутри CODE_ROOTS с учётом запретов;
  code_references— где символ упоминается/вызывается (word boundary, с учётом регистра);
  code_git       — read-only git: log / diff / blame внутри корня репозитория.

Формат CODE_ROOTS: name=/абсолютный/путь;name2=/путь2. Все пути режутся по realpath:
выход за корень и симлинки наружу запрещены. Файлы с секретами (.env, ключи, токены)
не отдаются. Старые code_list/code_read/code_search удалены намеренно: они заставляли
агента делать несколько вызовов и не возвращали полный путь.
"""
from __future__ import annotations

import ast
import fnmatch
import glob
import hashlib
import os
import re
import subprocess
import threading
import time
from collections import OrderedDict
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

MAX_FILE_BYTES = 200_000
MAX_READ_LINES = 300
TOOL_VERSION = "2.3.0"
TREE_MAX_ITEMS = 2000
GIT_MAX_CHARS = 40_000

TEXT_EXT = {".py", ".pyi", ".js", ".ts", ".tsx", ".jsx", ".vue", ".md", ".txt", ".json",
            ".jsonl", ".yml", ".yaml", ".toml", ".ini", ".cfg", ".conf", ".html", ".css",
            ".svg", ".sh", ".bat", ".ps1", ".sql", ".rs", ".go", ".java", ".c", ".h",
            ".cpp", ".cc", ".hpp", ".cxx", ".mjs", ".cjs", ".mts", ".cts", ".example"}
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

_JS_EXT = {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts"}
_C_EXT = {".c", ".h", ".cpp", ".cc", ".hpp", ".cxx"}
_C_RESERVED = {"if", "for", "while", "switch", "catch", "return", "sizeof", "else", "do",
               "try", "case", "new", "delete", "throw"}
_EXT_DEFS = {
    ".js": (
        (re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s*\*?\s*([A-Za-z_$][\w$]*)\s*\("), "function"),
        (re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:abstract\s+)?class\s+([A-Za-z_$][\w$]*)"), "class"),
        (re.compile(r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*=>"), "function"),
        (re.compile(r"^\s{2,}(?:(?:public|private|protected|static|async|get|set|readonly)\s+)*([A-Za-z_$][\w$]*)\s*\([^)]*\)\s*\{"), "method"),
    ),
    ".go": (
        (re.compile(r"^func\s+(?:\([^)]*\)\s*)?([A-Za-z_]\w*)\s*\("), "function"),
        (re.compile(r"^type\s+([A-Za-z_]\w*)\s+(?:struct|interface)\b"), "class"),
    ),
    ".rs": (
        (re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:unsafe\s+)?fn\s+([A-Za-z_]\w*)"), "function"),
        (re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:struct|enum|trait|impl)\s+([A-Za-z_]\w*)"), "class"),
    ),
    ".java": (
        (re.compile(r"^\s*(?:(?:public|private|protected|static|final|abstract|synchronized)\s+)*(?:class|interface|enum|record)\s+([A-Za-z_]\w*)"), "class"),
        (re.compile(r"^\s{2,}(?:(?:public|private|protected|static|final|abstract|synchronized)\s+)+[\w<>\[\],\s?]+\s+([A-Za-z_]\w*)\s*\([^;]*\)\s*\{"), "method"),
    ),
    ".c": (
        (re.compile(r"^\s*(?:class|struct|enum(?:\s+class)?)\s+([A-Za-z_]\w*)"), "class"),
        (re.compile(r"^\s{0,8}(?:(?:inline|static|virtual|constexpr|explicit|extern|unsigned|signed|const|struct|enum|long|short)\s+)*[\w:*&<>]+(?:\s*[*&]+\s*|\s+)([A-Za-z_]\w*)\s*\([^;]*\)\s*(?:const\s*)?(?:noexcept\s*)?\{"), "function"),
    ),
}
_EXT_DEFS[".pyi"] = ()
_QUOTED = re.compile(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|`[^`]*`')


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


# ---------- Кэш outline/хешей по (mtime_ns, size) ----------

_CACHE: "OrderedDict[tuple, Any]" = OrderedDict()
_CACHE_MAX = 2048
_CACHE_LOCK = threading.RLock()


def _cache_key(kind: str, path: str) -> Tuple[str, str, int, int]:
    st = os.stat(path)
    return (kind, os.path.realpath(path), st.st_mtime_ns, st.st_size)


def _cache_get(key: tuple):
    with _CACHE_LOCK:
        if key in _CACHE:
            _CACHE.move_to_end(key)
            return _CACHE[key]
    return None


def _cache_put(key: tuple, value) -> None:
    with _CACHE_LOCK:
        _CACHE[key] = value
        _CACHE.move_to_end(key)
        while len(_CACHE) > _CACHE_MAX:
            _CACHE.popitem(last=False)


def _sha256_cached(path: str) -> str:
    try:
        key = _cache_key("sha", path)
    except OSError:
        return _sha256(path)
    hit = _cache_get(key)
    if hit is not None:
        return hit
    digest = _sha256(path)
    _cache_put(key, digest)
    return digest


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


def _strip_code_noise(line: str) -> str:
    return _QUOTED.sub("", line).split("//", 1)[0]


def _block_end(lines: List[str], start_idx: int) -> int:
    """1-based конец блока по балансу фигурных скобок от start_idx (0-based)."""
    depth = 0
    opened = False
    limit = min(len(lines), start_idx + 5000)
    for i in range(start_idx, limit):
        for ch in _strip_code_noise(lines[i]):
            if ch == "{":
                depth += 1
                opened = True
            elif ch == "}" and opened:
                depth -= 1
                if depth == 0:
                    return i + 1
    return start_idx + 1


def _regex_outline(ext: str, lines: List[str]) -> List[dict]:
    patterns = _EXT_DEFS.get(ext)
    if not patterns:
        return []
    out: List[dict] = []
    seen_names: set = set()
    for i, line in enumerate(lines):
        if not line.strip() or line.lstrip().startswith(("//", "*", "/*", "#")):
            continue
        for rx, kind in patterns:
            m = rx.match(line)
            if not m:
                continue
            name = m.group(1)
            if ext in _C_EXT and name in _C_RESERVED:
                continue
            key = (i, name)
            if key in seen_names:
                break
            seen_names.add(key)
            end = _block_end(lines, i)
            out.append({"kind": kind, "name": name, "qualname": name, "line": i + 1,
                        "start": i + 1, "end": max(i + 1, end), "signature": ""})
            break
    return out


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

    def _iter_files(self, targets: List[Tuple[str, str, str]], files_limit: int,
                    exclude: Optional[List[str]] = None,
                    sort: str = "path") -> Tuple[List[dict], bool, int]:
        """Возвращает (файлы до лимита, признак усечения, всего совпало)."""
        seen: set = set()
        files: List[dict] = []
        excl = [str(x).strip().replace("\\", "/") for x in (exclude or []) if str(x).strip()]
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
                if excl and any(fnmatch.fnmatch(rel, pat) or fnmatch.fnmatch(rel, pat.strip("/") + "/**")
                                or fnmatch.fnmatch(os.path.basename(rel), pat) for pat in excl):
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
                try:
                    mtime = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(os.path.getmtime(full)))
                except OSError:
                    mtime = ""
                files.append({
                    "root": name,
                    "base": base,
                    "path": rel,
                    "abs_path": full,
                    "bytes": size,
                    "mtime": mtime,
                })
        mode = (sort or "path").strip().lower()
        if mode == "mtime":
            files.sort(key=lambda f: (f.get("mtime", ""), f["path"].lower()), reverse=True)
        elif mode == "size":
            files.sort(key=lambda f: (f.get("bytes", 0), f["path"].lower()), reverse=True)
        else:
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
        try:
            key = _cache_key("outline", path)
        except OSError:
            return []
        hit = _cache_get(key)
        if hit is not None:
            return hit
        text = self._read_text(path)
        ext = os.path.splitext(rel)[1].lower()
        out: List[dict] = []
        if ext in (".py", ".pyi"):
            try:
                tree = ast.parse(text)
            except SyntaxError:
                tree = None
            if tree is not None:
                visitor = _OutlineVisitor()
                visitor.visit(tree)
                out = visitor.out
                _cache_put(key, out)
                return out
        lines = text.splitlines()
        if ext in _JS_EXT:
            out = _regex_outline(".js", lines)
        elif ext in _EXT_DEFS:
            out = _regex_outline(ext, lines)
        elif ext == ".md":
            for n, line in enumerate(lines, 1):
                m = _RE_MD.match(line)
                if m:
                    out.append({"kind": "heading", "name": m.group(2).strip(),
                                "qualname": m.group(2).strip(), "line": n, "start": n, "end": n,
                                "signature": "#" * len(m.group(1))})
        elif ext not in _JS_EXT:
            for n, line in enumerate(lines, 1):
                if _RE_SECTION.match(line):
                    out.append({"kind": "section", "name": line.strip()[:80],
                                "qualname": line.strip()[:80], "line": n, "start": n, "end": n,
                                "signature": ""})
        _cache_put(key, out)
        return out

    @staticmethod
    def _symbol_spans(outline: List[dict], symbol: str, total: int,
                      context: int) -> List[dict]:
        needle = (symbol or "").strip()
        if not needle:
            return []
        if "." in needle:
            exact = [o for o in outline if o.get("qualname") == needle
                     or o.get("qualname", "").endswith("." + needle)]
        else:
            exact = [o for o in outline if o.get("name") == needle
                     or o.get("qualname", "").split(".")[-1] == needle]
        if not exact:
            exact = [o for o in outline if needle.lower() in o.get("name", "").lower()]
        if not exact:
            return []
        exact.sort(key=lambda o: (0 if o["kind"] in ("function", "class", "method") else 1,
                                  o["start"]))
        spans: List[dict] = []
        seen: set = set()
        for found in exact:
            key = (found.get("qualname"), found.get("start"))
            if key in seen:
                continue
            seen.add(key)
            a = max(1, found["start"] - context)
            b = min(total, (found.get("end") or found["start"]) + context)
            spans.append({"from": a, "to": b, "qualname": found.get("qualname", found["name"]),
                          "kind": found["kind"], "start": found["start"],
                          "end": found.get("end", found["start"]),
                          "signature": found.get("signature", "")})
        return spans

    @staticmethod
    def _symbol_span(outline: List[dict], symbol: str, total: int,
                     context: int) -> Tuple[Optional[int], Optional[int], Optional[dict]]:
        """Обратная совместимость: первый найденный span."""
        needle = (symbol or "").strip()
        if not needle:
            return None, None, None
        spans = CodeAccess._symbol_spans(outline, symbol, total, context)
        if not spans:
            return None, None, None
        first = spans[0]
        found = next((o for o in outline if o.get("start") == first["start"]
                      and o.get("qualname") == first["qualname"]), None)
        return first["from"], first["to"], found

    def glob_read(self, uid: str, pattern: str, content: bool = False, start: int = 1,
                  end: Optional[int] = None, symbol: str = "", outline: bool = True,
                  context: int = 2, limit: int = 20,
                  exclude: Optional[List[str]] = None, sort: str = "path",
                  all_matches: bool = False, outline_depth: int = 0) -> Dict[str, Any]:
        if err := self._check(uid):
            return {"status": "error", "message": err}
        if not self.roots:
            return {"status": "error", "message": "CODE_ROOTS не настроен: добавьте NAME=/путь в .env и перезапустите"}
        targets, err = self._targets(pattern)
        if err:
            return {"status": "error", "message": err}
        files, truncated, matched_total = self._iter_files(targets, limit, exclude=exclude, sort=sort)
        items: List[dict] = []
        for f in files:
            text = self._read_text(f["abs_path"])
            lines = text.splitlines()
            want_outline = outline or bool(symbol)
            tree = self._outline(f["abs_path"], f["path"]) if want_outline else []
            if want_outline and outline_depth and outline_depth > 0:
                tree = [o for o in tree
                        if str(o.get("qualname", o.get("name", ""))).count(".") + 1 <= outline_depth]
            item = dict(f)
            item["lines_total"] = len(lines)
            item["sha256"] = _sha256_cached(f["abs_path"])
            if want_outline:
                item["outline"] = tree
            if symbol:
                spans = self._symbol_spans(tree if not outline_depth else
                                           self._outline(f["abs_path"], f["path"]),
                                           symbol, len(lines), context)
                item["symbol"] = symbol
                item["symbol_found"] = bool(spans)
                if spans:
                    first = spans[0]
                    item["symbol_kind"] = first["kind"]
                    item["symbol_qualname"] = first["qualname"]
                    item["from"], item["to"] = first["from"], first["to"]
                    if content:
                        if all_matches:
                            item["symbol_matches"] = [
                                {**{k: v for k, v in s.items() if k not in ("from", "to")},
                                 "from": s["from"], "to": s["to"],
                                 "text": _numbered(lines, s["from"], s["to"])}
                                for s in spans]
                        item["text"] = _numbered(lines, first["from"], first["to"])
                elif content and all_matches:
                    item["symbol_matches"] = []
            elif content:
                a = max(1, int(start))
                b = min(len(lines), int(end) if end else a + MAX_READ_LINES - 1)
                item["from"], item["to"] = a, b
                item["text"] = _numbered(lines, a, b) if lines else ""
            items.append(item)
        extensions: Dict[str, int] = {}
        for f in files:
            ext = os.path.splitext(f["path"])[1].lower() or "(none)"
            extensions[ext] = extensions.get(ext, 0) + 1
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
                "bytes_total": sum(int(f.get("bytes") or 0) for f in files),
                "extensions": dict(sorted(extensions.items())),
                "hash": "sha256",
                "max_file_bytes": MAX_FILE_BYTES,
            },
            "files": items,
        }

    def audit(self, uid: str, pattern: str, glob: str = "**/*", regex: bool = False,
              context: int = 1, symbols_only: bool = False, limit: int = 50,
              files_limit: int = 200, hashes: bool = True,
              case_sensitive: bool = False, whole_word: bool = False,
              fixed_string: bool = False, max_hits_per_file: int = 0,
              count_only: bool = False, sort: str = "path") -> Dict[str, Any]:
        if err := self._check(uid):
            return {"status": "error", "message": err}
        if not self.roots:
            return {"status": "error", "message": "CODE_ROOTS не настроен: добавьте NAME=/путь в .env и перезапустите"}
        if not pattern:
            return {"status": "error", "message": "пустой шаблон поиска"}
        targets, err = self._targets(glob)
        if err:
            return {"status": "error", "message": err}
        flags = 0 if case_sensitive else re.I
        rx = None
        word_rx = None
        try:
            if regex and not fixed_string:
                expr = pattern
                if whole_word:
                    expr = f"(?<!\\w)(?:{expr})(?!\\w)"
                rx = re.compile(expr, flags)
            elif whole_word:
                word_rx = re.compile(f"(?<!\\w){re.escape(pattern)}(?!\\w)", flags)
        except re.error as exc:
            return {"status": "error", "message": f"неверный regex: {exc}"}
        needle = pattern if case_sensitive else pattern.lower()

        def matches(text: str) -> bool:
            if rx is not None:
                return bool(rx.search(text))
            if word_rx is not None:
                return bool(word_rx.search(text))
            return (pattern in text) if case_sensitive else (needle in text.lower())

        files, files_truncated, _ = self._iter_files(targets, files_limit)
        counts: List[dict] = []
        total_count = 0
        extra_hits = False
        per_file: List[Tuple[dict, List[dict]]] = []
        mode = (sort or "path").strip().lower()
        if mode not in ("path", "relevance"):
            mode = "path"

        for f in files:
            text = self._read_text(f["abs_path"])
            lines = text.splitlines()
            found: List[dict] = []
            if symbols_only:
                for o in self._outline(f["abs_path"], f["path"]):
                    name = o.get("qualname") or o.get("name") or ""
                    if matches(name):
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
                    if matches(line):
                        found.append({
                            "root": f["root"], "path": f["path"], "abs_path": f["abs_path"],
                            "line": n, "kind": "text", "match": line.strip()[:300],
                            "before": lines[max(0, n - 1 - context):n - 1],
                            "after": lines[min(len(lines), n):min(len(lines), n + context)],
                        })
            if not found:
                continue
            digest = _sha256_cached(f["abs_path"]) if hashes else None
            if count_only:
                total_count += len(found)
                row = {"root": f["root"], "path": f["path"], "abs_path": f["abs_path"],
                       "count": len(found)}
                if digest is not None:
                    row["sha256"] = digest
                counts.append(row)
                continue
            if max_hits_per_file and len(found) > max_hits_per_file:
                found = found[:max_hits_per_file]
                extra_hits = True
            for h in found:
                if digest is not None:
                    h["sha256"] = digest
            per_file.append((f, found))

        # relevance: сначала файлы с большим числом совпадений, затем более близкие к корню.
        # Это не оценка важности, а порядок чтения: агенту чаще нужен плотный файл, а не
        # первый по алфавиту. Исходный порядок path сохраняется по умолчанию.
        def _rank(item: Tuple[dict, List[dict]]) -> tuple:
            f, found = item
            return (-len(found), f["path"].count("/"), f["path"].lower())

        if count_only and mode == "relevance":
            counts.sort(key=lambda row: (-int(row.get("count") or 0),
                                         row["path"].count("/"), row["path"].lower()))
        if mode == "relevance":
            per_file.sort(key=_rank)
        hits: List[dict] = []
        matches_total = 0
        for _f, found in per_file:
            matches_total += len(found)
            for h in found:
                if len(hits) < limit:
                    hits.append(h)
                else:
                    extra_hits = True
        audit = {
            "generated_at": _now(),
            "roots": {k: v for k, v in sorted(self.roots.items())},
            "pattern": pattern,
            "glob": glob,
            "regex": bool(rx),
            "case_sensitive": bool(case_sensitive),
            "whole_word": bool(whole_word),
            "fixed_string": bool(fixed_string),
            "symbols_only": symbols_only,
            "files_scanned": len(files),
            "files_truncated": files_truncated,
            "hits": total_count if count_only else len(hits),
            "matches_total": total_count if count_only else matches_total,
            "truncated": False if count_only else extra_hits,
            "max_hits_per_file": max_hits_per_file,
            "sort": mode,
            "hash": "sha256" if hashes else None,
            "context": context,
        }
        result: Dict[str, Any] = {
            "status": "ok",
            "tool": "code_audit",
            "version": TOOL_VERSION,
            "audit": audit,
            "hits": [],
        }
        if count_only:
            result["counts"] = counts
        else:
            result["hits"] = hits
        return result

    def references(self, uid: str, symbol: str, glob: str = "**/*", context: int = 1,
                   limit: int = 50, files_limit: int = 200) -> Dict[str, Any]:
        if not (symbol or "").strip():
            return {"status": "error", "message": "нужно имя символа для code_references"}
        name = symbol.strip()
        res = self.audit(uid, name, glob=glob, regex=False, context=context,
                         symbols_only=False, limit=limit, files_limit=files_limit,
                         hashes=True, case_sensitive=True, whole_word=True)
        if res.get("status") == "ok":
            res["tool"] = "code_references"
            res["symbol"] = name
            res["audit"]["symbol"] = name
            # Отделяем определение от использований: агенту не нужно вручную сверять
            # строки с outline. Это подсказка по разметке, а не вывод о связях.
            outlines: Dict[str, Dict[int, dict]] = {}
            definitions: List[dict] = []
            usage_count = 0
            for h in res.get("hits") or []:
                path = str(h.get("abs_path") or "")
                rel = str(h.get("path") or "")
                if path not in outlines:
                    by_line: Dict[int, dict] = {}
                    for o in self._outline(path, rel):
                        if o.get("kind") in ("function", "class", "method", "const"):
                            by_line.setdefault(int(o.get("line") or 0), o)
                    outlines[path] = by_line
                o = outlines[path].get(int(h.get("line") or 0))
                if o is not None:
                    h["is_definition"] = True
                    h["definition_kind"] = o.get("kind")
                    h["symbol"] = o.get("qualname") or o.get("name") or name
                    definitions.append(h)
                else:
                    h["is_definition"] = False
                    usage_count += 1
            res["definitions"] = definitions
            res["definition_count"] = len(definitions)
            res["usage_count"] = usage_count
        return res

    # ---------- дерево ----------

    def _tree_targets(self, path: str) -> Tuple[List[Tuple[str, str, str]], Optional[str]]:
        p = (path or "").strip().replace("\\", "/")
        if os.path.isabs(p) or p.startswith(("/", "\\")):
            full = os.path.realpath(p)
            for name, base in sorted(self.roots.items()):
                try:
                    if os.path.commonpath([base, full]) == base:
                        rel = os.path.relpath(full, base).replace("\\", "/")
                        if rel == ".":
                            rel = ""
                        if _denied(rel):
                            return [], "путь закрыт"
                        return [(name, base, rel)], None
                except ValueError:
                    continue
            return [], "абсолютный путь вне CODE_ROOTS"
        parts = p.split("/") if p else []
        if parts and parts[0] in self.roots:
            name = parts[0]
            base = self.roots[name]
            rel = "/".join(parts[1:])
            if _denied(rel):
                return [], "путь закрыт"
            return [(name, base, rel)], None
        if not p:
            return [(name, base, "") for name, base in sorted(self.roots.items())], None
        found: List[Tuple[str, str, str]] = []
        for name, base in sorted(self.roots.items()):
            full = os.path.realpath(os.path.join(base, p.replace("/", os.sep)))
            try:
                if os.path.commonpath([base, full]) != base or not os.path.exists(full):
                    continue
            except ValueError:
                continue
            rel = os.path.relpath(full, base).replace("\\", "/")
            if rel == ".":
                rel = ""
            if _denied(rel):
                return [], "путь закрыт"
            found.append((name, base, rel))
        if found:
            return found, None
        return [], "путь не найден внутри CODE_ROOTS"

    def tree(self, uid: str, path: str = "", depth: int = 2, limit: int = 200) -> Dict[str, Any]:
        if err := self._check(uid):
            return {"status": "error", "message": err}
        if not self.roots:
            return {"status": "error", "message": "CODE_ROOTS не настроен: добавьте NAME=/путь в .env и перезапустите"}
        targets, err = self._tree_targets(path)
        if err:
            return {"status": "error", "message": err}
        try:
            depth = max(1, min(10, int(depth)))
            limit = max(1, min(TREE_MAX_ITEMS, int(limit)))
        except (TypeError, ValueError):
            return {"status": "error", "message": "depth и limit должны быть целыми"}
        entries: List[dict] = []
        truncated = False
        for name, base, rel in targets:
            start_dir = os.path.realpath(os.path.join(base, rel.replace("/", os.sep))) if rel else base
            if not os.path.isdir(start_dir):
                continue

            def walk(current: str, level: int) -> None:
                nonlocal truncated
                try:
                    with os.scandir(current) as it:
                        items = sorted(it, key=lambda e: (not e.is_dir(follow_symlinks=False),
                                                          e.name.lower()))
                except OSError:
                    return
                for entry in items:
                    if len(entries) >= limit:
                        truncated = True
                        return
                    full = os.path.realpath(entry.path)
                    try:
                        if os.path.commonpath([base, full]) != base:
                            continue
                    except ValueError:
                        continue
                    rel_e = os.path.relpath(full, base).replace("\\", "/")
                    if _denied(rel_e):
                        continue
                    try:
                        is_dir = entry.is_dir(follow_symlinks=False)
                        size = 0 if is_dir else entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
                    ext = os.path.splitext(full)[1].lower()
                    row = {
                        "root": name,
                        "name": entry.name,
                        "path": rel_e,
                        "abs_path": full,
                        "type": "dir" if is_dir else "file",
                        "size": size,
                        "depth": level,
                    }
                    if not is_dir:
                        row["text"] = ext in TEXT_EXT and size <= MAX_FILE_BYTES
                    entries.append(row)
                    if is_dir and level + 1 < depth:
                        walk(full, level + 1)
                        if len(entries) >= limit:
                            truncated = True
                            return

            walk(start_dir, 0)
            if len(entries) >= limit:
                break
        return {
            "status": "ok",
            "tool": "code_tree",
            "version": TOOL_VERSION,
            "audit": {
                "generated_at": _now(),
                "roots": {k: v for k, v in sorted(self.roots.items())},
                "path": path,
                "depth": depth,
                "returned": len(entries),
                "truncated": truncated,
            },
            "entries": entries,
        }

    # ---------- read-only git ----------

    @staticmethod
    def _git_run(args: List[str], cwd: str, timeout: int = 15) -> Tuple[int, str, str]:
        env = dict(os.environ)
        env.update({"GIT_PAGER": "cat", "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C.UTF-8"})
        try:
            proc = subprocess.run(["git", "-C", cwd] + args, capture_output=True,
                                  text=True, encoding="utf-8", errors="replace",
                                  timeout=timeout, env=env)
            return proc.returncode, proc.stdout or "", proc.stderr or ""
        except FileNotFoundError:
            return 127, "", "git не установлен"
        except subprocess.TimeoutExpired:
            return 124, "", "git: превышен таймаут"

    def _git_context(self, path: str) -> Tuple[Optional[dict], Optional[str]]:
        target = (path or "").strip()
        if target == "":
            if not self.roots:
                return None, "CODE_ROOTS не настроен"
            name = sorted(self.roots)[0]
            base = self.roots[name]
            rel = ""
        else:
            targets, err = self._tree_targets(target)
            if err:
                return None, err
            name, base, rel = targets[0]
        full = os.path.realpath(os.path.join(base, rel.replace("/", os.sep))) if rel else base
        start_dir = full if os.path.isdir(full) else os.path.dirname(full)
        while start_dir and not os.path.isdir(start_dir):
            parent = os.path.dirname(start_dir)
            if parent == start_dir:
                break
            start_dir = parent
        rc, out, err = self._git_run(["rev-parse", "--show-toplevel"], start_dir)
        if rc != 0:
            return None, "это не git-репозиторий или git недоступен: " + (err.strip() or out.strip())
        repo = os.path.realpath(out.strip())
        inside_root = False
        for root_base in self.roots.values():
            try:
                if os.path.commonpath([root_base, repo]) == root_base:
                    inside_root = True
                    break
            except ValueError:
                continue
        if not inside_root:
            return None, "git-корень вне CODE_ROOTS: читать историю за пределами корня нельзя"
        rel_repo = os.path.relpath(full, repo).replace("\\", "/") if full != repo else ""
        if rel_repo.startswith(".."):
            rel_repo = ""
        return {"repo": repo, "full": full, "rel": rel_repo, "name": name, "base": base}, None

    def git(self, uid: str, action: str = "log", path: str = "", limit: int = 20,
            ref: str = "", staged: bool = False, start: int = 1, end: int = 0) -> Dict[str, Any]:
        if err := self._check(uid):
            return {"status": "error", "message": err}
        if not self.roots:
            return {"status": "error", "message": "CODE_ROOTS не настроен: добавьте NAME=/путь в .env и перезапустите"}
        act = (action or "log").strip().lower()
        if act not in ("log", "diff", "blame", "status"):
            return {"status": "error", "message": "action: log | diff | blame | status"}
        try:
            limit = max(1, min(200, int(limit or 20)))
        except (TypeError, ValueError):
            return {"status": "error", "message": "limit должен быть целым"}
        ref = (ref or "").strip()
        if ref and (ref.startswith("-") or not re.fullmatch(r"[A-Za-z0-9_./~^@{}=:,-]+", ref)):
            return {"status": "error", "message": "недопустимая ссылка ref"}
        info, err = self._git_context(path)
        if err:
            return {"status": "error", "message": err}
        assert info is not None
        repo, rel_repo = info["repo"], info["rel"]
        result: Dict[str, Any] = {"status": "ok", "tool": "code_git", "action": act,
                                  "repo": repo, "path": rel_repo,
                                  "roots": {k: v for k, v in sorted(self.roots.items())}}
        if act == "status":
            args = ["status", "--short", "--branch"]
            if rel_repo:
                args += ["--", rel_repo]
            rc, out, errout = self._git_run(args, repo)
            if rc != 0:
                return {"status": "error", "message": errout.strip() or "git status не удался"}
            raw_lines = [ln.rstrip() for ln in out.splitlines() if ln.strip()]
            changed = [ln for ln in raw_lines if not ln.startswith("##")]
            result["branch"] = raw_lines[0][3:].strip() if raw_lines and raw_lines[0].startswith("##") else ""
            result["entries"] = [ln[:500] for ln in changed[:limit]]
            result["count"] = len(changed)
            result["clean"] = not changed
            result["truncated"] = len(changed) > limit
            return result
        if act == "log":
            args = ["log", f"-n{limit}", "--date=iso-strict",
                    "--pretty=format:%h%x1f%ad%x1f%an%x1f%s"]
            if ref:
                args.append(ref)
            args += ["--", rel_repo] if rel_repo else []
            rc, out, errout = self._git_run(args, repo)
            if rc != 0:
                return {"status": "error", "message": errout.strip() or "git log не удался"}
            commits = []
            for line in out.splitlines():
                parts = line.split("\x1f")
                if len(parts) >= 4:
                    commits.append({"hash": parts[0], "date": parts[1], "author": parts[2],
                                    "subject": parts[3]})
            result["commits"] = commits
            result["count"] = len(commits)
            return result
        if act == "diff":
            if not rel_repo and not ref and not staged:
                return {"status": "error", "message": "для diff укажите path, ref или staged=true"}
            args = ["diff", "--no-color", "--stat", "--patch"]
            if staged:
                args.append("--staged")
            if ref:
                args.append(ref)
            if rel_repo:
                args += ["--", rel_repo]
            rc, out, errout = self._git_run(args, repo)
            if rc != 0:
                return {"status": "error", "message": errout.strip() or "git diff не удался"}
            truncated = len(out) > GIT_MAX_CHARS
            result["diff"] = out[:GIT_MAX_CHARS]
            result["truncated"] = truncated
            result["lines"] = len(out.splitlines())
            return result
        # blame
        if not rel_repo or not os.path.isfile(info["full"]):
            return {"status": "error", "message": "для blame нужен существующий файл внутри CODE_ROOTS"}
        args = ["blame", "--date=short"]
        if start or end:
            s_ = max(1, int(start or 1))
            e_ = int(end or 0)
            if e_ and e_ < s_:
                return {"status": "error", "message": "end должен быть >= start"}
            args += ["-L", f"{s_},{e_ or (s_ + limit - 1)}"]
        args += ["--", rel_repo]
        rc, out, errout = self._git_run(args, repo)
        if rc != 0:
            return {"status": "error", "message": errout.strip() or "git blame не удался"}
        lines = out.splitlines()
        truncated = len(lines) > limit
        result["lines"] = [ln[:500] for ln in lines[:limit]]
        result["truncated"] = truncated
        return result
