# -*- coding: utf-8 -*-
"""Файлы, прикреплённые пользователем к чату: изображения, код и текст.

Модель видит только ``id`` файла, а путь на диске строится здесь из проверенного
id и каталога пользователя. Поэтому инструменты чата не могут выйти за пределы
своих вложений, даже если модель попросит «../../secret».

Файлы дедуплицируются по содержимому (sha256[:32]): одинаковый скриншот,
приложенный дважды, хранится один раз. Метаданные лежат рядом с блобом в JSON.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import mimetypes
import os
import re
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

MAX_READ_CHARS = 60_000
PREVIEW_CHARS = 4_000
CONTEXT_BUDGET = 12_000
MAX_INLINE_BYTES = 4 * 1024 * 1024
COMPRESS_MIN_BYTES = 300_000
MAX_LIST = 200

_ID_RE = re.compile(r"^[a-f0-9]{32}$")
_UID_RE = re.compile(r"[^A-Za-z0-9_-]")

# Расширения, которые считаем текстом/кодом даже без BOM. Бинарность всё равно
# проверяется по содержимому (NUL-байты), расширение лишь помогает с именем.
TEXT_EXT = {
    ".txt", ".md", ".markdown", ".rst", ".log", ".csv", ".tsv", ".json", ".jsonl",
    ".py", ".pyi", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".css", ".scss",
    ".html", ".htm", ".xml", ".svg", ".yaml", ".yml", ".toml", ".ini", ".cfg",
    ".conf", ".env", ".sql", ".sh", ".bash", ".zsh", ".bat", ".cmd", ".ps1",
    ".rs", ".go", ".java", ".kt", ".kts", ".c", ".h", ".cc", ".cpp", ".hpp",
    ".cs", ".rb", ".php", ".swift", ".r", ".lua", ".pl", ".dart", ".vue", ".svelte",
    ".dockerfile", ".gitignore", ".editorconfig", ".srt", ".vtt", ".tex", ".proto",
}

_IMAGE_MAGIC = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
    (b"BM", "image/bmp"),
)


class UserFilesError(Exception):
    """Понятная пользователю и модели ошибка вложений."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _safe_uid(uid: str) -> str:
    clean = _UID_RE.sub("", str(uid or ""))[:64]
    return clean or "anon"


def safe_name(name: Any) -> str:
    base = os.path.basename(str(name or "file")).strip() or "file"
    base = re.sub(r'[\x00-\x1f\\/:*?"<>|]', "_", base)
    return base[:160]


def _ext(name: str) -> str:
    return os.path.splitext(name)[1].lower()


def is_text_bytes(raw: bytes) -> bool:
    """Текст определяем по отсутствию NUL в начале: так отсекаются бинарники."""
    return b"\x00" not in raw[:8192]


def decode_text(raw: bytes) -> str:
    """UTF-8 (с BOM), затем cp1251 — типичные кодировки русских текстов."""
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return raw.decode("utf-16")
        except UnicodeDecodeError:
            pass
    for enc in ("utf-8-sig", "cp1251"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def image_mime(raw: bytes) -> Optional[str]:
    """MIME по сигнатуре файла. SVG сюда не входит: это активный текст, не картинка."""
    for magic, mime in _IMAGE_MAGIC:
        if raw.startswith(magic):
            return mime
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    return None


def kind_of(name: str, raw: bytes) -> Tuple[str, str]:
    mime = image_mime(raw)
    if mime:
        return "image", mime
    guessed = mimetypes.guess_type(name)[0] or ""
    if is_text_bytes(raw) and (guessed.startswith("text/") or _ext(name) in TEXT_EXT):
        return "text", guessed if guessed.startswith("text/") else "text/plain"
    if is_text_bytes(raw):
        # Неизвестное расширение, но содержимое похоже на текст — не прячем от модели.
        return "text", guessed or "text/plain"
    return "binary", guessed or "application/octet-stream"


def public_meta(meta: Dict[str, Any]) -> Dict[str, Any]:
    """Безопасное подмножество метаданных для сообщений чата и ответов API."""
    if not isinstance(meta, dict):
        return {}
    return {
        "id": str(meta.get("id") or ""),
        "name": str(meta.get("name") or "file"),
        "size": int(meta.get("size") or 0),
        "mime": str(meta.get("mime") or "application/octet-stream"),
        "kind": str(meta.get("kind") or "binary"),
        "created": int(meta.get("created") or 0),
    }


def _fmt_size(n: int) -> str:
    n = int(n or 0)
    if n < 1024:
        return f"{n} Б"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} КБ"
    return f"{n / (1024 * 1024):.1f} МБ"


def _atomic_write(path: str, data: bytes) -> None:
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, path)


class UserFiles:
    """Пользовательское хранилище вложений. Один экземпляр на приложение."""

    def __init__(self, root: str, env: Optional[dict] = None):
        self.root = os.path.abspath(root)
        os.makedirs(self.root, exist_ok=True)
        env = env or {}
        try:
            max_mb = float(env.get("USER_FILES_MAX_MB", "10") or 10)
        except (TypeError, ValueError):
            max_mb = 10.0
        self.max_bytes = int(max(1.0, min(50.0, max_mb)) * 1024 * 1024)
        self._lock = threading.RLock()

    # ----- пути -----

    def _dir(self, uid: str) -> str:
        d = os.path.join(self.root, _safe_uid(uid))
        os.makedirs(d, exist_ok=True)
        return d

    @staticmethod
    def _check_id(fid: Any) -> str:
        if not isinstance(fid, str) or not _ID_RE.match(fid):
            raise UserFilesError("Некорректный id файла")
        return fid

    # ----- запись и метаданные -----

    def save(self, uid: str, name: str, raw: bytes) -> Dict[str, Any]:
        if not raw:
            raise UserFilesError("Пустой файл")
        if len(raw) > self.max_bytes:
            raise UserFilesError(
                f"Файл больше {self.max_bytes // (1024 * 1024)} МБ", 413)
        name = safe_name(name)
        fid = hashlib.sha256(raw).hexdigest()[:32]
        kind, mime = kind_of(name, raw)
        d = self._dir(uid)
        blob = os.path.join(d, fid)
        meta_path = os.path.join(d, fid + ".json")
        with self._lock:
            if not os.path.isfile(blob):
                _atomic_write(blob, raw)
            old = self.get(uid, fid)
            meta = {
                "id": fid,
                "name": name,
                "size": len(raw),
                "mime": mime,
                "kind": kind,
                "created": int((old or {}).get("created") or time.time()),
            }
            _atomic_write(meta_path, json.dumps(meta, ensure_ascii=False).encode("utf-8"))
        return meta

    def get(self, uid: str, fid: str) -> Optional[Dict[str, Any]]:
        fid = self._check_id(fid)
        path = os.path.join(self._dir(uid), fid + ".json")
        if not os.path.isfile(path):
            return None
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return None
        return public_meta(data) if isinstance(data, dict) else None

    def read_bytes(self, uid: str, fid: str) -> Tuple[Dict[str, Any], bytes]:
        meta = self.get(uid, fid)
        if meta is None:
            raise UserFilesError("Файл не найден", 404)
        path = os.path.join(self._dir(uid), meta["id"])
        if not os.path.isfile(path):
            raise UserFilesError("Файл не найден", 404)
        with open(path, "rb") as f:
            return meta, f.read()

    def list(self, uid: str, limit: int = MAX_LIST) -> List[Dict[str, Any]]:
        d = self._dir(uid)
        out: List[Dict[str, Any]] = []
        try:
            names = os.listdir(d)
        except OSError:
            return out
        for name in names:
            if not name.endswith(".json"):
                continue
            try:
                with open(os.path.join(d, name), "r", encoding="utf-8") as f:
                    data = json.load(f)
            except (OSError, ValueError):
                continue
            if isinstance(data, dict) and data.get("id"):
                out.append(public_meta(data))
        out.sort(key=lambda m: m.get("created", 0), reverse=True)
        return out[:max(1, min(int(limit), MAX_LIST))]

    def delete(self, uid: str, fid: str) -> None:
        meta = self.get(uid, fid)
        if meta is None:
            raise UserFilesError("Файл не найден", 404)
        d = self._dir(uid)
        with self._lock:
            for path in (os.path.join(d, meta["id"]), os.path.join(d, meta["id"] + ".json")):
                try:
                    os.remove(path)
                except FileNotFoundError:
                    pass

    # ----- чтение текста и поиск -----

    def _text(self, uid: str, fid: str) -> Tuple[Dict[str, Any], str]:
        meta, raw = self.read_bytes(uid, fid)
        if meta.get("kind") != "text":
            raise UserFilesError(
                f"«{meta.get('name')}» — не текстовый файл (тип: {meta.get('kind')})")
        return meta, decode_text(raw)

    def read_text(self, uid: str, fid: str, offset: int = 0,
                  limit: int = 8000) -> Dict[str, Any]:
        meta, text = self._text(uid, fid)
        limit = max(200, min(int(limit), MAX_READ_CHARS))
        offset = max(0, min(int(offset), len(text)))
        chunk = text[offset:offset + limit]
        end = offset + len(chunk)
        return {
            "id": meta["id"], "name": meta["name"],
            "total_chars": len(text), "total_lines": text.count("\n") + 1,
            "offset": offset, "next_offset": end if end < len(text) else None,
            "text": chunk,
        }

    def search_text(self, uid: str, fid: str, pattern: str, context: int = 2,
                    max_matches: int = 30, regex: bool = True) -> Dict[str, Any]:
        meta, text = self._text(uid, fid)
        pattern = str(pattern or "").strip()
        if not pattern:
            raise UserFilesError("Пустой шаблон поиска")
        if len(pattern) > 200:
            raise UserFilesError("Шаблон слишком длинный (макс. 200 символов)")
        try:
            rx = re.compile(pattern if regex else re.escape(pattern), re.IGNORECASE)
        except re.error as exc:
            raise UserFilesError(f"Некорректное регулярное выражение: {exc}")
        context = max(0, min(int(context), 10))
        max_matches = max(1, min(int(max_matches), 100))
        lines = text.splitlines()
        matches: List[Dict[str, Any]] = []
        for i, line in enumerate(lines):
            if len(line) > 5000:            # защита от катастрофического regex на длинной строке
                continue
            if rx.search(line):
                lo, hi = max(0, i - context), min(len(lines), i + context + 1)
                matches.append({
                    "line": i + 1,
                    "text": line[:400],
                    "context": [f"{j + 1}: {lines[j][:400]}" for j in range(lo, hi)],
                })
                if len(matches) >= max_matches:
                    break
        return {"id": meta["id"], "name": meta["name"], "pattern": pattern,
                "matches": matches, "truncated": len(matches) >= max_matches}

    # ----- контекст для модели -----

    def context_block(self, uid: str, meta: Dict[str, Any],
                      preview_chars: int = PREVIEW_CHARS) -> str:
        """Кусок промпта: метаданные, превью текста и id для attach_read/attach_search."""
        meta = public_meta(meta)
        if not meta.get("id"):
            return ""
        head = (f"[{meta['name']} · id={meta['id']} · {_fmt_size(meta['size'])} · "
                f"{meta['kind']}]")
        if meta["kind"] == "text":
            try:
                _m, raw = self.read_bytes(uid, meta["id"])
                text = decode_text(raw)
            except UserFilesError:
                return head
            if len(text) > preview_chars:
                body = (text[:preview_chars]
                        + f"\n… (показано {preview_chars} из {len(text)} символов; "
                          f"продолжение — attach_read file_id={meta['id']})")
            else:
                body = text
            return f"{head}\n```\n{body}\n```"
        if meta["kind"] == "image":
            return f"{head} — изображение; подробности и пиксели доступны только vision-модели"
        return f"{head} — бинарный файл: доступны только метаданные"

    def image_data_url(self, uid: str, fid: str, max_side: int = 1400,
                       quality: int = 85) -> str:
        """Data URL для vision-модели. Крупные картинки уменьшаем через Pillow.

        Без Pillow небольшие изображения отправляются как есть, а слишком большие
        пропускаются: лучше честно сказать модели об этом, чем раздуть запрос.
        """
        meta, raw = self.read_bytes(uid, fid)
        if meta.get("kind") != "image":
            return ""
        mime = meta.get("mime") or "image/png"
        if len(raw) <= COMPRESS_MIN_BYTES:
            return f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"
        try:
            from PIL import Image, ImageOps
        except ImportError:
            if len(raw) <= MAX_INLINE_BYTES:
                return f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"
            return ""
        try:
            with Image.open(io.BytesIO(raw)) as src:
                im = ImageOps.exif_transpose(src)
                if getattr(im, "is_animated", False):
                    im.seek(0)
                im = im.convert("RGBA") if im.mode == "P" else im
                if im.mode not in ("RGB", "RGBA"):
                    im = im.convert("RGB")
                w, h = im.size
                scale = min(1.0, max_side / max(w, h))
                if scale < 1.0:
                    im = im.resize((max(1, round(w * scale)), max(1, round(h * scale))),
                                   Image.LANCZOS)
                buf = io.BytesIO()
                if im.mode == "RGBA":
                    im.save(buf, "PNG", optimize=True)
                    out_mime = "image/png"
                else:
                    im.save(buf, "JPEG", quality=max(40, min(int(quality), 95)),
                            optimize=True, progressive=True)
                    out_mime = "image/jpeg"
            data = buf.getvalue()
            if len(data) >= len(raw) and len(raw) <= MAX_INLINE_BYTES:
                return f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"
            return f"data:{out_mime};base64,{base64.b64encode(data).decode('ascii')}"
        except Exception:                    # noqa: BLE001 — сжатие не должно ломать ход
            if len(raw) <= MAX_INLINE_BYTES:
                return f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"
            return ""
