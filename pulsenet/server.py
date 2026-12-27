# -*- coding: utf-8 -*-
"""HTTP-сервер (stdlib). Маршруты:

  GET  /                       веб-интерфейс (web/index.html)
  GET  /ai, /ai.html           тот же интерфейс (старый адрес)
  GET  /static/...             статика интерфейса
  GET  /sw.js                  снятие регистрации устаревшего service worker
  GET  /health                 проверка работоспособности (без входа)
  GET  /login, /register,
       /forgot                  страница входа по email и паролю (без входа)
  GET  /auth/status            состояние сессии (без входа)
  POST /auth/register          регистрация: email + пароль → письмо с кодом
  POST /auth/register/confirm  подтверждение кода → вход
  POST /auth/code/resend       повторная отправка кода (verify/reset)
  POST /auth/login             вход по email и паролю
  POST /auth/logout            выход
  POST /auth/reset/request,
       /auth/reset/confirm     восстановление пароля по коду из письма
  GET  /api/status             бэкенд, память, журнал ошибок (требует входа)
  GET  /api/models             модели бэкенда
  POST /api/chat               чат, поток SSE: token | reasoning | step | tool | sources | image | trace | done | error
                               тело: {message, chat_id, web, model} — web разрешает веб-инструменты,
                               model выбирает модель для ответа (пусто — по умолчанию)
  GET  /api/chat/stream        продолжить поток после перезагрузки / с другого устройства
  GET  /api/chat/active        проверка: идёт ли в чате генерация
  GET  /api/chats              серверные чаты пользователя (rev, сессии, сообщения)
  PUT  /api/chats              слить состояние чатов из браузера
  DELETE /api/chats            удалить чат (?chat_id=…) или все чаты пользователя
  GET  /api/chats/events       SSE state-changed: чаты изменились на другом устройстве
  GET  /api/mcp/token          текущий MCP-токен пользователя
  POST /api/mcp/token          выпустить новый токен: старые подключения отключаются
  DELETE /api/mcp/token        отозвать все токены пользователя
  POST /api/chat/stop          остановить текущую генерацию
  GET  /api/tools              инструменты чата и команды (каталог)
  GET  /api/memory/facts       действующие факты
  GET  /api/memory/graph       карта нейронов: узлы, связи, рост по дням
  POST /api/memory/ingest      сохранить текст (синхронно, с экстракцией)
  POST /api/memory/search      поиск (recall)
  POST /api/memory/think       фаза 4: импульс по графу (query + goal) → мысль
  POST /api/memory/speak       голос графа: мысль → проверенная речь + фразы для TTS
  POST /api/memory/chain       диалогичная цепочка мысли: шаг → уточнение → продолжение
  POST /api/memory/confirm     подтвердить / опровергнуть факт
  POST /api/memory/retract     отозвать факт
  POST /api/memory/link        привязать написание к сущности
  POST /api/memory/supersede   явно вытеснить факт
  POST /api/memory/consolidate «Сон», сухой прогон: датасет без обучения
  POST /api/memory/distill     темпоральная дистилляция факта через LLM (пересборка по свежим данным)
  POST /api/chat/save-memory   загрузить чат документом в память с извлечением фактов (идемпотентно)
"""
from __future__ import annotations

import json
import mimetypes
import os
import queue
import re
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Dict, List
from urllib.parse import parse_qs, quote, unquote, urlparse

from .auth_config import AuthConfig
from .auth_routes import AuthAPI
from .auth_session import clear_cookie_header, make_session, session_cookie_header
from .auth_store import AuthStore
from .chat_store import ChatStore
from .settings_store import SettingsStore
from .user_files import UserFiles, UserFilesError, public_meta, safe_name
from .mailer import Mailer
from .unified_mcp.auth import TokenStore

WEB_DIR_DEFAULT = "web"
MAX_BODY = 20 * 1024 * 1024
# Маршруты, которые сами читают сырое тело (загрузка файла), а не JSON.
RAW_ROUTES = {("POST", "/api/files")}

mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("text/css", ".css")
mimetypes.add_type("application/json", ".json")
mimetypes.add_type("image/svg+xml", ".svg")
mimetypes.add_type("font/woff2", ".woff2")


class ChatJob:
    """Ответ ассистента, который продолжается даже без подключённого клиента."""

    def __init__(self, chat_id: str, message: str, web: bool = False, model: str = "",
                 uid: str = "", raw_chat_id: str = "", user_msg_id: str = "",
                 assistant_msg_id: str = "", voice: bool = False, voice_mode: bool = False,
                 files: List[dict] = None):
        self.chat_id = chat_id
        self.message = message
        self.created = time.time()
        self.finished = None
        self.web = web
        self.model = model
        # Вложения хода: только проверенные метаданные из UserFiles (id, name, size, kind).
        self.files = [public_meta(f) for f in (files or []) if isinstance(f, dict)]
        # Голосовой ход: краткий ответ и инструкция для озвучки (инструменты остаются).
        self.voice = voice
        self.voice_mode = voice_mode         # голосовой режим; voice отдельно включает краткий ответ
        # Для синхронизации чатов между устройствами: сервер сам дописывает
        # вопрос и готовый ответ, даже если браузер, который их отправил, закрылся.
        self.uid = uid
        self.raw_chat_id = raw_chat_id
        self.user_msg_id = user_msg_id
        self.assistant_msg_id = assistant_msg_id
        self.text = ""
        self.reasoning = ""
        self.reasoning_events = []       # куски <think> с позицией в тексте на момент появления
        self.answer = ""
        self.error = ""
        self.status = "running"          # running | done | stopped | error
        self.index_pending = 0
        self.events = []                 # tool / sources, с позицией в тексте (at)
        self.cancelled = threading.Event()
        self._lock = threading.Lock()
        self._cv = threading.Condition(self._lock)
        self._ver = 0                        # версия состояния для SSE без опроса каждые 50 мс

    def add_delta(self, kind, payload):
        with self._lock:
            if kind == "reasoning":
                self.reasoning += payload
                self.reasoning_events.append({"text": payload, "at": len(self.text)})
            elif kind in ("tool", "sources", "image", "todo", "trace", "step"):
                self.events.append({"kind": kind, "data": payload, "at": len(self.text)})
            elif kind == "finish":
                return                    # служебный маркер length/stop, не текст ответа
            else:
                self.text += payload
            self._ver += 1
            self._cv.notify_all()

    def complete(self, answer, index_pending, status):
        with self._lock:
            self.answer = answer
            self.index_pending = index_pending
            self.status = status
            self.finished = time.time()
            self._ver += 1
            self._cv.notify_all()

    def fail(self, error, index_pending):
        with self._lock:
            self.error = str(error)
            self.index_pending = index_pending
            self.status = "error"
            self.finished = time.time()
            self._ver += 1
            self._cv.notify_all()

    def version(self) -> int:
        with self._lock:
            return self._ver

    def wait_change(self, ver: int, timeout: float = 1.0) -> None:
        with self._cv:
            if self._ver == ver:
                self._cv.wait(timeout)

    def snapshot(self):
        with self._lock:
            return {
                "text": self.text,
                "reasoning": self.reasoning,
                "reasoning_events": list(self.reasoning_events),
                "events": list(self.events),
                "answer": self.answer,
                "error": self.error,
                "status": self.status,
                "index_pending": self.index_pending,
            }


class ChatNotifier:
    """Оповещение браузеров об изменении серверного состояния чатов (SSE)."""

    def __init__(self):
        self._lock = threading.Lock()
        self._subs = {}

    def subscribe(self, uid: str) -> queue.Queue:
        q = queue.Queue()
        with self._lock:
            self._subs.setdefault(uid, []).append(q)
        return q

    def unsubscribe(self, uid: str, q: queue.Queue) -> None:
        with self._lock:
            subs = self._subs.get(uid, [])
            if q in subs:
                subs.remove(q)

    def notify(self, uid: str) -> None:
        with self._lock:
            for q in list(self._subs.get(uid, [])):
                q.put(time.time())


class ChatJobs:
    """Один фоновый ответ на чат; SSE-клиенты могут подключаться и отключаться."""

    def __init__(self, app, store: ChatStore = None, notifier: ChatNotifier = None):
        self.app = app
        self.store = store
        self.notifier = notifier
        self._lock = threading.Lock()
        self._jobs = {}
        env = getattr(app, "env", {}) or {}
        try:
            self.ttl = max(60.0, float(env.get("PULSENET_JOB_TTL", 3600)))
        except (TypeError, ValueError):
            self.ttl = 3600.0
        try:
            self.max_jobs = max(16, int(float(env.get("PULSENET_JOB_MAX", 500))))
        except (TypeError, ValueError):
            self.max_jobs = 500

    def _evict_locked(self) -> None:
        """Убрать завершённые задания по TTL и не дать словарю расти без предела."""
        now = time.time()
        stuck = max(self.ttl * 6, 6 * 3600.0)   # зависшая генерация не должна жить вечно
        for cid, job in list(self._jobs.items()):
            if job.snapshot()["status"] == "running":
                if now - job.created > stuck:
                    self._jobs.pop(cid, None)
            elif now - (job.finished or job.created) > self.ttl:
                self._jobs.pop(cid, None)
        if len(self._jobs) <= self.max_jobs:
            return

        def rank(kv):
            job = kv[1]
            return (job.snapshot()["status"] == "running", job.finished or job.created)

        for cid, _ in sorted(self._jobs.items(), key=rank):
            if len(self._jobs) <= self.max_jobs:
                break
            self._jobs.pop(cid, None)

    def start(self, chat_id: str, message: str, web: bool = False, model: str = "",
              uid: str = "", raw_chat_id: str = "", user_msg_id: str = "",
              assistant_msg_id: str = "", voice: bool = False, voice_mode: bool = False,
              files: List[dict] = None):
        with self._lock:
            self._evict_locked()
            current = self._jobs.get(chat_id)
            if current is not None and current.snapshot()["status"] == "running":
                return current, False
            job = ChatJob(chat_id, message, web=web, model=model, uid=uid,
                          raw_chat_id=raw_chat_id, user_msg_id=user_msg_id,
                          assistant_msg_id=assistant_msg_id, voice=voice, voice_mode=voice_mode,
                          files=files)
            self._jobs[chat_id] = job
        threading.Thread(target=self._run, args=(job,), daemon=True).start()
        return job, True

    def _persist(self, job: ChatJob, messages: list, title: str = "") -> None:
        if self.store is None or not job.uid or not job.raw_chat_id:
            return
        try:
            self.store.append(job.uid, job.raw_chat_id, messages, title=title)
            if self.notifier is not None:
                self.notifier.notify(job.uid)
        except Exception as exc:                  # noqa: BLE001 — чат не должен падать из-за синхронизации
            self.app.log_error("синхронизация чата", exc)

    def _run(self, job):
        if job.user_msg_id:
            user_msg = {"id": job.user_msg_id, "role": "user", "text": job.message,
                        "time": time.time()}
            if job.files:
                user_msg["files"] = list(job.files)
            self._persist(job, [user_msg], title=job.message[:48] or job.files[0]["name"][:48])
        try:
            answer = self.app.chat(job.message, job.chat_id, job.add_delta,
                                   cancelled=job.cancelled.is_set, web=job.web, model=job.model,
                                   uid=job.uid, voice=job.voice, voice_mode=job.voice_mode,
                                   files=list(job.files))
            job.complete(answer, self.app.index_pending(),
                         "stopped" if job.cancelled.is_set() else "done")
        except Exception as exc:                  # noqa: BLE001
            self.app.log_error("чат", exc)
            job.fail(exc, self.app.index_pending())
        if job.assistant_msg_id:
            snap = job.snapshot()
            tools = [ev["data"] for ev in snap["events"] if ev["kind"] == "tool"]
            sources, images = [], []
            # План и трасса: последнее состояние. Полная лента шагов — отдельным массивом:
            # start/end одного шага склеиваются по id, чтобы не терять детали при реаттаче.
            todos = next((ev["data"] for ev in reversed(snap["events"]) if ev["kind"] == "todo"), [])
            trace = next((ev["data"] for ev in reversed(snap["events"]) if ev["kind"] == "trace"), None)
            steps: List[dict] = []
            step_index: Dict[str, dict] = {}
            for ev in snap["events"]:
                if ev["kind"] == "sources" and isinstance(ev["data"], list):
                    sources.extend(ev["data"])
                elif ev["kind"] == "image" and isinstance(ev["data"], dict):
                    images.append(ev["data"])
                elif ev["kind"] == "step" and isinstance(ev["data"], dict):
                    data = ev["data"]
                    sid = str(data.get("id") or "")
                    existing = step_index.get(sid) if sid else None
                    if existing is not None and data.get("phase") != "start":
                        existing.update(data)
                    else:
                        item = dict(data)
                        steps.append(item)
                        if sid:
                            step_index[sid] = item
            msg = {"id": job.assistant_msg_id, "role": "assistant",
                   "text": snap["answer"] if snap.get("answer") is not None else snap["text"], "reasoning": snap["reasoning"],
                   "time": time.time(), "tools": tools, "sources": sources, "images": images,
                   "todos": todos or [], "trace": trace, "steps": steps,
                   "indexPending": snap["index_pending"]}
            if snap["error"]:
                msg["error"] = snap["error"]
            if snap["status"] == "stopped":
                msg["note"] = "Остановлено"
            self._persist(job, [msg])

    def get(self, chat_id: str):
        with self._lock:
            self._evict_locked()
            return self._jobs.get(chat_id)

    def stop(self, chat_id: str) -> bool:
        job = self.get(chat_id)
        if job is not None and job.snapshot()["status"] == "running":
            job.cancelled.set()
            return True
        return False


class Handler(BaseHTTPRequestHandler):
    app = None
    jobs = None
    web_dir = WEB_DIR_DEFAULT
    auth_api = None
    auth_cfg = None
    token_store = None          # TokenStore для UI-ротации токена пользователя
    chat_store = None           # серверные чаты (источник истины для всех устройств)
    chat_notifier = None
    user = None                # строка users или None (проверено в dispatch)
    uid = None                 # 'u<N>' для изоляции чатов; None в локальном режиме
    server_version = "pulsenet/2.2"

    def log_message(self, fmt, *args):
        pass

    # ----- помощники -----

    def send_json(self, obj, status=200, headers=None):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for key, value in {**getattr(self, "_extra_headers", {}), **(headers or {})}.items():
            self.send_header(key, str(value))
        self.end_headers()
        self.wfile.write(data)

    def send_bytes(self, data: bytes, content_type: str, headers=None):
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for key, value in {**getattr(self, "_extra_headers", {}), **(headers or {})}.items():
            self.send_header(key, str(value))
        self.end_headers()
        self.wfile.write(data)

    def send_redirect(self, location):
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        for key, value in getattr(self, "_extra_headers", {}).items():
            self.send_header(key, str(value))
        self.end_headers()

    def storage_uid(self) -> str:
        """Ключ пользователя для серверных чатов и MCP-токена.

        В локальном режиме (AUTH_DISABLED=1) сессии нет, поэтому используем
        стабильный LOCAL_USER_ID — чтобы чаты не «терялись» между перезапусками.
        """
        if getattr(self, "uid", None):
            return self.uid
        cfg = getattr(self, "auth_cfg", None)
        return (cfg.local_user_id if cfg else "local_user") or "local_user"

    def notify_chats(self, uid: str = None) -> None:
        if self.chat_notifier is not None:
            self.chat_notifier.notify(uid or self.storage_uid())

    def client_ip(self) -> str:
        real = self.headers.get("X-Real-IP", "").strip()
        if real:
            return real
        forwarded = self.headers.get("X-Forwarded-For", "").split(",")[0].strip()
        return forwarded or (self.client_address[0] if self.client_address else "unknown")

    def issue_session(self, uid, version):
        cfg = self.auth_cfg
        cookie = make_session(int(uid), int(version), cfg.secret_key, cfg.session_lifetime)
        self._extra_headers["Set-Cookie"] = session_cookie_header(cookie, cfg)

    def clear_session(self):
        self._extra_headers["Set-Cookie"] = clear_cookie_header(self.auth_cfg)

    def read_raw(self) -> bytes:
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0:
            return b""
        if n > MAX_BODY:
            raise ValueError("тело запроса слишком большое")
        return self.rfile.read(n)

    def read_json(self) -> dict:
        raw = self.read_raw()
        if not raw:
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
        except ValueError:
            raise ValueError("тело запроса — некорректный JSON")
        if not isinstance(data, dict):
            raise ValueError("тело запроса — объект JSON")
        return data

    def send_file(self, path):
        if not os.path.isfile(path):
            return self.send_json({"error": "not_found"}, 404)
        ctype = mimetypes.guess_type(path)[0] or "application/octet-stream"
        with open(path, "rb") as f:
            data = f.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype + ("; charset=utf-8" if ctype.startswith("text/") else ""))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        for key, value in getattr(self, "_extra_headers", {}).items():
            self.send_header(key, str(value))
        self.end_headers()
        self.wfile.write(data)

    def sse(self, obj):
        self.wfile.write(("data: " + json.dumps(obj, ensure_ascii=False) + "\n\n").encode("utf-8"))
        self.wfile.flush()

    def sse_event(self, name: str, obj) -> None:
        self.wfile.write(("event: " + name + "\ndata: "
                          + json.dumps(obj, ensure_ascii=False) + "\n\n").encode("utf-8"))
        self.wfile.flush()

    def send_static(self, rel):
        root = os.path.abspath(os.path.join(self.web_dir, "static"))
        parts = [p for p in rel.replace("\\", "/").split("/") if p]
        path = os.path.abspath(os.path.join(root, *parts))
        try:
            inside = os.path.commonpath([root, path]) == root
        except ValueError:
            inside = False
        if not inside or not os.path.isfile(path):
            return self.send_json({"error": "not_found"}, 404)
        return self.send_file(path)

    def stream_job(self, job):
        """Отдаёт накопленный ответ и следит за ним, пока он не завершится.

        Токены и события (tool, sources) идут в порядке появления: событие показывается там,
        где в тексте оно произошло (поле at)."""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        text_pos = 0
        reason_pos = 0
        event_pos = 0
        last_ping = time.monotonic()
        try:
            while True:
                ver = job.version()
                snap = job.snapshot()
                text = snap["text"]
                emitted = False

                def emit_until(pos):
                    nonlocal text_pos, emitted
                    if pos > text_pos:
                        self.sse({"token": text[text_pos:pos]})
                        text_pos = pos
                        emitted = True

                # Рассуждения и события (step, tool, …) имеют позицию в тексте.
                # Объединяем их в один timeline: <think> уходит ДО токенов, которые
                # модель выдала после него, а не в конце всего ответа.
                events = snap["events"]
                reasons = snap["reasoning_events"]
                while event_pos < len(events) or reason_pos < len(reasons):
                    ev_at = events[event_pos]["at"] if event_pos < len(events) else float("inf")
                    rs_at = reasons[reason_pos]["at"] if reason_pos < len(reasons) else float("inf")
                    if ev_at <= rs_at:
                        emit_until(ev_at)
                        ev = events[event_pos]
                        self.sse({ev["kind"]: ev["data"]})
                        event_pos += 1
                        emitted = True
                    else:
                        emit_until(rs_at)
                        self.sse({"reasoning": reasons[reason_pos]["text"]})
                        reason_pos += 1
                        emitted = True
                emit_until(len(text))
                now = time.monotonic()
                if emitted:
                    last_ping = now
                elif now - last_ping >= 10:
                    # Долгий инструмент (image_generate до 300 с) не шлёт событий.
                    # Комментарий держит SSE-соединение живым и не мешает клиентам.
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                    last_ping = now
                if snap["status"] != "running":
                    if snap["error"]:
                        self.sse({"error": snap["error"]})
                    self.sse({"done": {
                        "answer": (snap["answer"] if snap.get("answer") is not None
                                   else text.strip()),
                        "index_pending": snap["index_pending"],
                        "status": snap["status"],
                    }})
                    break
                job.wait_change(ver, 1.0)
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
        except ConnectionError:
            # Клиент ушёл (перезагрузка/закрытие вкладки). Ответ продолжается в фоне.
            return

    # ----- маршрутизация -----

    def dispatch(self, method):
        url = urlparse(self.path)
        path, query = url.path, parse_qs(url.query)
        self._extra_headers = {}
        self.user = None
        self.uid = None
        cfg = self.auth_cfg
        auth_on = bool(cfg and cfg.enabled and self.auth_api is not None)
        if auth_on:
            self.user = self.auth_api.current_user(self)
            if self.user is not None:
                self.uid = f"u{self.user['id']}"   # изоляция чатов/сессий памяти по пользователю

        try:
            # Публичное: проверка работоспособности и статика (нужна странице входа).
            if method == "GET" and path == "/health":
                return self.send_json({"ok": True})
            if method == "GET" and path == "/sw.js":
                return self.send_file(os.path.join(self.web_dir, "sw.js"))
            if method == "GET" and path.startswith("/static/"):
                return self.send_static(path[len("/static/"):])

            # Публичный API авторизации.
            if path.startswith("/auth/"):
                body = self.read_json() if method == "POST" else {}
                return self.auth_api.dispatch(self, path, body)

            # Страница входа.
            if method == "GET" and path in ("/login", "/register", "/forgot"):
                if auth_on and self.user is not None:
                    return self.send_redirect("/")
                return self.send_file(os.path.join(self.web_dir, "auth.html"))

            # Всё остальное требует активной сессии.
            if auth_on and self.user is None:
                if method == "GET" and path in ("/", "/ai", "/ai.html"):
                    return self.send_redirect("/login")
                if path.startswith("/api/") or method != "GET":
                    return self.send_json({"error": "unauthorized"}, 401)
                return self.send_redirect("/login")

            if method == "GET" and path in ("/", "/ai", "/ai.html"):
                return self.send_file(os.path.join(self.web_dir, "index.html"))
            handler = ROUTES.get((method, path))
            if handler is None:
                return self.send_json({"error": "not_found"}, 404)
            if (method, path) in RAW_ROUTES:
                return handler(self, None, query)
            body = self.read_json() if method in ("POST", "PUT", "DELETE") else {}
            handler(self, body, query)
        except ValueError as exc:
            self.send_json({"error": str(exc)}, 400)
        except ConnectionError:
            return
        except KeyError as exc:
            self.send_json({"error": f"не найдено: {exc}"}, 404)
        except Exception as exc:                  # noqa: BLE001
            self.app.log_error(f"{method} {path}", exc)
            try:
                self.send_json({"error": f"внутренняя ошибка: {exc}"}, 500)
            except ConnectionError:
                pass

    def do_GET(self):
        self._safe("GET")

    def do_POST(self):
        self._safe("POST")

    def do_DELETE(self):
        self._safe("DELETE")

    def do_PUT(self):
        self._safe("PUT")

    def _safe(self, method):
        try:
            self.dispatch(method)
        except ConnectionError:
            pass

# ----- обработчики API -----

def _status(h, _b, _q):
    h.send_json(h.app.status())


def _scope_id(h, value: str) -> str:
    """Ключ чата/сессии памяти с префиксом пользователя (при включённом входе)."""
    uid = getattr(h, "uid", None)
    return f"{uid}:{value}" if uid else value


def _models(h, _b, _q):
    try:
        models = h.app.backend.list_models()
    except Exception as exc:                  # noqa: BLE001
        h.app.log_error("список моделей", exc)
        models = []
    h.send_json({"models": models, "default": h.app.default_rel()})


def _chat(h, b, _q):
    uid = h.storage_uid() if hasattr(h, "storage_uid") else ""
    store = getattr(h.app, "user_files", None)
    # Клиент присылает только id; имя, размер и тип берём из своего хранилища,
    # иначе чужой id или подделанный kind попали бы в промпт и в интерфейс.
    files: List[dict] = []
    seen = set()
    raw_files = b.get("files")
    if isinstance(raw_files, list) and store is not None:
        for item in raw_files[:12]:
            fid = str(item.get("id") or "") if isinstance(item, dict) else str(item or "")
            if not fid or fid in seen:
                continue
            try:
                meta = store.get(uid, fid)
            except UserFilesError:
                meta = None
            if meta is not None:
                files.append(meta)
                seen.add(fid)
    message = (b.get("message") or "").strip()
    if not message and not files:
        raise ValueError("пустое сообщение")
    raw_chat_id = str(b.get("chat_id") or "default")
    chat_id = _scope_id(h, raw_chat_id)
    job, created = h.jobs.start(
        chat_id, message, web=bool(b.get("web")), model=str(b.get("model") or "").strip(),
        uid=uid, raw_chat_id=raw_chat_id,
        user_msg_id=str(b.get("user_msg_id") or ""),
        assistant_msg_id=str(b.get("assistant_msg_id") or ""),
        voice=bool(b.get("voice")), voice_mode=bool(b.get("voice_mode")),
        files=files)
    if not created and job.message != message:
        return h.send_json({"error": "в этом чате ещё генерируется ответ"}, 409)
    h.stream_job(job)


def _chat_stream(h, _b, q):
    chat_id = _scope_id(h, str((q.get("chat_id") or ["default"])[0]))
    job = h.jobs.get(chat_id)
    if job is None:
        return h.send_json({"error": "нет активного ответа"}, 404)
    h.stream_job(job)


def _chat_active(h, _b, q):
    """Есть ли в чате активная генерация — другое устройство может к ней подключиться.

    Вместе с флагом отдаём id исходных сообщений: подключающийся клиент должен
    дописывать ответ в уже существующий объект, а не создавать новую копию с новым id.
    """
    raw = str((q.get("chat_id") or ["default"])[0])
    job = h.jobs.get(_scope_id(h, raw))
    snap = job.snapshot() if job is not None else None
    active = snap is not None and snap["status"] == "running"
    info = {"active": active, "chat_id": raw}
    if active:
        info["user_msg_id"] = job.user_msg_id
        info["assistant_msg_id"] = job.assistant_msg_id
    h.send_json(info)


def _chats_get(h, _b, q):
    if h.chat_store is None:
        return h.send_json({"error": "серверное хранилище чатов недоступно"}, 503)
    rev = int((q.get("rev") or ["0"])[0] or 0)
    snap = h.chat_store.snapshot(h.storage_uid())
    if rev and snap["rev"] == rev:
        return h.send_json({"unchanged": True, "rev": snap["rev"]})
    h.send_json(snap)


def _chats_put(h, b, _q):
    if h.chat_store is None:
        return h.send_json({"error": "серверное хранилище чатов недоступно"}, 503)
    rev = h.chat_store.merge(h.storage_uid(), b.get("sessions"), b.get("messages"), b.get("deleted"))
    h.notify_chats()
    h.send_json({"rev": rev})


def _chats_delete(h, b, q):
    if h.chat_store is None:
        return h.send_json({"error": "серверное хранилище чатов недоступно"}, 503)
    uid = h.storage_uid()
    chat_id = str((q.get("chat_id") or [str(b.get("chat_id") or "")])[0])
    rev = h.chat_store.delete(uid, chat_id) if chat_id else h.chat_store.clear(uid)
    h.notify_chats(uid)
    h.send_json({"rev": rev})


def _chats_events(h, _b, _q):
    """SSE: уведомление других устройств об изменении серверных чатов."""
    uid = h.storage_uid()
    h.send_response(200)
    h.send_header("Content-Type", "text/event-stream; charset=utf-8")
    h.send_header("Cache-Control", "no-cache")
    h.send_header("X-Accel-Buffering", "no")
    h.end_headers()
    h.wfile.write(b"retry: 5000\n\n")
    h.wfile.flush()
    q = h.chat_notifier.subscribe(uid) if h.chat_notifier is not None else None
    try:
        while True:
            if q is None:
                h.wfile.write(b": hb\n\n")
                h.wfile.flush()
                time.sleep(20)
                continue
            try:
                q.get(timeout=20)
                rev = h.chat_store.revision(uid) if h.chat_store else 1
                h.sse_event("state-changed", {"rev": rev})
            except queue.Empty:
                h.wfile.write(b": hb\n\n")
                h.wfile.flush()
    except (ConnectionError, BrokenPipeError, OSError):
        return
    finally:
        if h.chat_notifier is not None and q is not None:
            h.chat_notifier.unsubscribe(uid, q)


def _mcp_token_status(h, _b, _q):
    store = h.token_store
    if store is None:
        return h.send_json({"error": "MCP-сервер недоступен"}, 503)
    uid = h.storage_uid()
    info = store.active(uid) or {"user_id": uid, "fingerprint": "", "created": None,
                                 "token": "", "owner": False, "displayable": False}
    info["active"] = bool(info.get("fingerprint"))
    info["can_rotate"] = not info.get("owner", False)
    if info.get("owner"):
        info["hint"] = "Токен владельца задаётся в .env (PULSENET_MCP_TOKEN) и меняется перезапуском."
    else:
        info["hint"] = ("Токен внешнего ИИ под вашим аккаунтом. "
                        "Новый токен отключает прежние подключения.")
    h.send_json(info)


def _mcp_token_rotate(h, _b, _q):
    store = h.token_store
    if store is None:
        return h.send_json({"error": "MCP-сервер недоступен"}, 503)
    uid = h.storage_uid()
    try:
        token = store.rotate(uid)
    except ValueError as exc:
        return h.send_json({"error": str(exc)}, 400)
    info = store.active(uid) or {}
    h.send_json({"ok": True, "token": token, "user_id": uid,
                 "fingerprint": info.get("fingerprint", ""),
                 "hint": "Старый токен отозван: подключённые внешние ИИ нужно обновить."})


def _mcp_token_revoke(h, _b, _q):
    store = h.token_store
    if store is None:
        return h.send_json({"error": "MCP-сервер недоступен"}, 503)
    uid = h.storage_uid()
    try:
        revoked = store.revoke_user(uid)
    except ValueError as exc:
        return h.send_json({"error": str(exc)}, 400)
    h.send_json({"ok": True, "revoked": revoked})


def _stop(h, b, _q):
    chat_id = str(b.get("chat_id") or "").strip()
    if chat_id:
        if h.jobs.stop(_scope_id(h, chat_id)):
            return h.send_json({"status": "stopping"})
        return h.send_json({"status": "idle"})
    h.app.stop()
    h.send_json({"status": "stopping"})


def _facts(h, _b, q):
    limit = int((q.get("limit") or ["50"])[0])
    h.send_json({"facts": h.app.memory.list_facts(max(1, min(limit, 500)))})


def _ingest(h, b, _q):
    text = (b.get("text") or "").strip()
    if not text:
        raise ValueError("пустой текст")
    h.send_json(h.app.ingest(text, session_id=_scope_id(h, str(b.get("session_id") or "web")),
                             role=str(b.get("role") or "user"), recorded_at=b.get("recorded_at"),
                             model=str(b.get("model") or "")))


def _graph(h, _b, q):
    limit = int((q.get("limit") or ["200"])[0])
    h.send_json(h.app.graph(max_edges=max(10, min(limit, 1000)),
                            scope="web:" + (getattr(h, "uid", None) or "")))


def _tools(h, _b, _q):
    h.send_json(h.app.describe_tools())


def _search(h, b, _q):
    """Поиск из панели «Поиск»: можно запросить путь мысли и отозванные факты."""
    query = (b.get("query") or "").strip()
    if not query:
        raise ValueError("пустой запрос")
    h.send_json(h.app.memory.recall(
        query, as_of=b.get("as_of"), k_facts=int(b.get("k", 8)),
        include_archived=bool(b.get("include_archived", False)),
        activate=bool(b.get("activate", False)),
        remember_thought=bool(b.get("remember_thought", True)),
        goal=str(b.get("goal") or ""), steps=int(b.get("steps", 3))))


def _think(h, b, _q):
    """Фаза 4: пустить активационный поток и вернуть Thought для графа и агента."""
    query = (b.get("query") or "").strip()
    if not query:
        raise ValueError("пустой запрос")
    mem = h.app.memory
    result = mem.think(
        query,
        goal=str(b.get("goal") or ""),
        as_of=b.get("as_of"),
        k=int(b.get("k", 8)),
        steps=int(b.get("steps", 3)),
        scope="web:" + (getattr(h, "uid", None) or ""),
    )
    h.send_json(result)


def _speak(h, b, _q):
    """Голос графа: мысль → проверенный текст и фразы для последующей озвучки."""
    query = (b.get("query") or "").strip()
    if not query:
        raise ValueError("пустой запрос")
    handler = getattr(h.app, "speak_thought", None)
    if not callable(handler):
        return h.send_json({"error": "voice недоступен"}, 503)
    h.send_json(handler(
        query,
        goal=str(b.get("goal") or ""),
        model=str(b.get("model") or ""),
        scope="web:" + (getattr(h, "uid", None) or ""),
        k=int(b.get("k", 8)),
        steps=int(b.get("steps", 3)),
        min_confirmed=int(b.get("min_confirmed", 0)),
    ))


def _chain(h, b, _q):
    """Цепочка мысли: action=start|next|status, шаг за шагом с уточнениями."""
    action = str(b.get("action") or "").strip().lower()
    uid = getattr(h, "uid", None) or ""
    model = str(b.get("model") or "")
    if action == "status":
        return h.send_json(h.app.chain_status(uid))
    if action == "next" or (not str(b.get("query") or "").strip()
                            and str(b.get("reply") or "").strip()):
        out = h.app.chain_next(uid=uid, reply=str(b.get("reply") or ""), model=model)
    else:
        out = h.app.chain_start(str(b.get("query") or ""), goal=str(b.get("goal") or ""),
                                uid=uid, model=model)
    h.send_json(out)


def _confirm(h, b, _q):
    h.send_json(h.app.memory.confirm(str(b.get("fact_id", "")), bool(b.get("yes"))))


def _retract(h, b, _q):
    fact_id = str(b.get("fact_id", ""))
    h.app.memory.retract(fact_id)                 # локально возвращает Fact, по MCP — dict: нужен только факт
    h.send_json({"status": "ok", "retracted": fact_id})


def _link(h, b, _q):
    h.send_json(h.app.memory.merge_alias(str(b.get("entity_id", "")), str(b.get("alias", ""))))


def _supersede(h, b, _q):
    h.send_json(h.app.memory.supersede(
        str(b.get("old_fact_id", "")), str(b.get("s", "")), str(b.get("r", "")), str(b.get("o", "")),
        valid_from=str(b.get("valid_from", "")),
        source=b.get("source") or {"doc_id": str(b.get("doc_id", "manual")), "span": [0, 0]},
        confidence=float(b.get("confidence", 0.8)), functional=bool(b.get("functional", False))))


def _consolidate(h, _b, _q):
    h.send_json(h.app.consolidate_dry_run())


def _distill(h, b, _q):
    h.send_json(h.app.distill_fact(str(b.get("fact_id", "")), model=str(b.get("model") or "")))


def _dedupe(h, b, _q):
    h.send_json(h.app.dedupe_facts(model=str(b.get("model") or ""),
                                  fact_ids=b.get("fact_ids"), limit=int(b.get("limit", 150))))


def _recombine(h, b, _q):
    h.send_json(h.app.recombine_facts(b.get("fact_ids") or [], model=str(b.get("model") or ""),
                                     apply=bool(b.get("apply", False))))


def _edit_fact(h, b, _q):
    h.send_json(h.app.edit_fact(str(b.get("fact_id", "")), s=str(b.get("s") or ""),
                               r=str(b.get("r") or ""), o=str(b.get("o") or ""),
                               confidence=b.get("confidence", 0.8),
                               reason=str(b.get("reason") or ""), model=str(b.get("model") or "")))


def _forget(h, b, _q):
    h.send_json(h.app.forget_facts(fact_ids=b.get("fact_ids"), node_id=str(b.get("node_id") or "")))


def _chat_save_memory(h, b, _q):
    """Сохранить весь чат одним документом: из него извлекаются факты с дедупликацией.

    Повторный вызов того же снимка не создаёт копию: recorded_at выводится из
    времени последнего сообщения, а DocStore хеширует [recorded_at, session, role, text].
    """
    raw_chat_id = str(b.get("chat_id") or "").strip()
    uid = h.storage_uid() if hasattr(h, "storage_uid") else ""
    # Браузер присылает то, что видит пользователь; серверный снимок — запасной
    # вариант (например, при вызове команды с другого устройства).
    items = b.get("messages") or []
    if not items and h.chat_store is not None and raw_chat_id:
        items = h.chat_store.chat_messages(uid, raw_chat_id)
    lines, latest = [], 0.0
    for m in items:
        if not isinstance(m, dict):
            continue
        role = str(m.get("role") or "")
        text = str(m.get("text") or "").strip()
        if not text or role == "system":
            continue
        try:
            t = float(m.get("time") or 0)
        except (TypeError, ValueError):
            t = 0.0
        if t > 1e12:                       # браузер присылает миллисекунды
            t /= 1000.0
        latest = max(latest, t)
        who = "Пользователь" if role == "user" else "Ассистент"
        lines.append(f"{who}: {text}")
    if not lines:
        raise ValueError("в чате нет сообщений для сохранения")
    text = "\n\n".join(lines)
    recorded = (datetime.fromtimestamp(latest, timezone.utc).isoformat(timespec="microseconds")
                if latest else None)
    out = h.app.ingest(text, session_id=_scope_id(h, raw_chat_id or "chat"),
                       role="chat", recorded_at=recorded,
                       model=str(b.get("model") or ""))
    out["messages"] = len(lines)
    out["chars"] = len(text)
    h.send_json(out)


_SETTING_BOOLS = ("compact", "autoScroll", "enterSends", "showReasoning", "webSearch",
                  "voiceAutoSpeak", "voiceBargeIn", "ttsFinalOnly", "voiceBrief")
_SETTING_STRINGS = ("fontSize", "model", "ttsVoice", "voiceSttSource", "voiceLang",
                    "voiceBargeInMode", "voiceModel")
_SETTING_NUMBERS = ("voiceVadThreshold", "voicePauseMs")


def _clean_settings(b, check_voice=None):
    """Не доверяем телу запроса: храним только известные поля и разумные значения."""
    out = {}
    for key in _SETTING_BOOLS:
        if key in b:
            out[key] = bool(b[key])
    for key in _SETTING_STRINGS:
        if key in b:
            out[key] = str(b.get(key) or "")[:200]
    for key in _SETTING_NUMBERS:
        if key in b:
            try:
                out[key] = float(b[key])
            except (TypeError, ValueError):
                continue
    if "fontSize" in out and out["fontSize"] not in ("s", "m", "l"):
        out["fontSize"] = "m"
    if "voiceSttSource" in out and out["voiceSttSource"] not in ("auto", "server", "browser"):
        out.pop("voiceSttSource")
    if "voiceLang" in out and out["voiceLang"] not in ("ru", "en"):
        out.pop("voiceLang")
    if "voiceBargeInMode" in out and out["voiceBargeInMode"] not in ("cut", "finish", "duck"):
        out.pop("voiceBargeInMode")
    if "voiceVadThreshold" in out:
        out["voiceVadThreshold"] = round(max(0.005, min(0.2, out["voiceVadThreshold"])), 3)
    if "voicePauseMs" in out:
        out["voicePauseMs"] = int(max(500, min(5000, out["voicePauseMs"])))
    if out.get("ttsVoice"):
        out["ttsVoice"] = out["ttsVoice"][:200]
        # Голос проверяет движок: Silero и Piper знают список заранее
        if check_voice is not None:
            try:
                out["ttsVoice"] = check_voice(out["ttsVoice"])
            except ValueError:
                out["ttsVoice"] = ""
    if "updatedAt" in b:
        try:
            out["updatedAt"] = int(b["updatedAt"])
        except (TypeError, ValueError):
            pass
    return out


def _settings_get(h, _b, _q):
    if h.settings_store is None:
        return h.send_json({"error": "серверное хранилище настроек недоступно"}, 503)
    h.send_json(h.settings_store.get(h.storage_uid()))


def _settings_put(h, b, _q):
    if h.settings_store is None:
        return h.send_json({"error": "серверное хранилище настроек недоступно"}, 503)
    data, updated = h.settings_store.put(h.storage_uid(), _clean_settings(b, h.app.tts.normalize_speaker))
    h.send_json({"settings": data, "updated": updated, "updatedAt": data.get("updatedAt", 0)})


def _tts_status(h, _b, q):
    params = q or {}
    # ?retry=1 — пользователь нажал «Озвучить»: пробуем ещё раз после исправления окружения
    if str(params.get("retry", [""])[0]).lower() in ("1", "true", "yes"):
        h.app.tts.reset_error()
    # ?warm=1 — интерфейс включает голосовой режим: грузим модель в фоне,
    # чтобы первая озвученная фраза не ждала веса.
    if str(params.get("warm", [""])[0]).lower() in ("1", "true", "yes"):
        warm = getattr(h.app.tts, "warmup", None)
        if callable(warm):
            warm()
    h.send_json(h.app.tts.status())


_TTS_CACHE = None
_TTS_CACHE_LOCK = threading.Lock()


def _tts_cache():
    """Кэш WAV создаётся при первом обращении: не тянет numpy при старте сервера."""
    global _TTS_CACHE
    if _TTS_CACHE is None:
        with _TTS_CACHE_LOCK:
            if _TTS_CACHE is None:
                from .tts import TTSCache
                _TTS_CACHE = TTSCache()
    return _TTS_CACHE


def _tts_cache_key(tts, text: str, speaker) -> tuple:
    """Ключ учитывает движок и голос: смена настроек не отдаёт чужой звук."""
    engine = str(getattr(tts, "engine", "") or "")
    model = str(getattr(tts, "model_path", "") or getattr(tts, "model_name", "") or "")
    sample = str(getattr(tts, "speaker_wav", "") or "")
    return (engine, model, sample, str(speaker or ""), text)


def _tts_segments(h, b, _q):
    """Текст ответа → список фраз для поочерёдной озвучки (очистка markdown и кода — на сервере)."""
    from .tts import split_segments
    h.send_json({"segments": split_segments(str(b.get("text") or ""))})


def _tts_speak(h, b, _q):
    """Одна фраза → WAV. Голос передаётся в запросе, ошибки — 503 с понятной причиной."""
    from .tts import TTSError
    text = str(b.get("text") or "").strip()
    if not text:
        raise ValueError("пустой текст для озвучки")
    raw = b.get("speaker")
    speaker = h.app.tts.normalize_speaker(raw) if raw not in (None, "") else None
    cache = _tts_cache()
    key = _tts_cache_key(h.app.tts, text, speaker)
    data = cache.get(key) if getattr(h.app.tts, "enabled", False) else None
    if data is None:
        try:
            data = h.app.tts.synth(text, speaker)
        except TTSError as exc:
            return h.send_json({"error": "tts_unavailable", "message": str(exc)}, 503)
        if getattr(h.app.tts, "enabled", False):
            cache.put(key, data)
    h.send_bytes(data, "audio/wav")


def _stt_status(h, _b, q):
    params = q or {}
    if str((params.get("retry", [""])[0])).lower() in ("1", "true", "yes"):
        h.app.stt.reset_error()
    # ?warm=1 — интерфейс включил голосовой режим: грузим модель в фоне,
    # пока браузер просит микрофон и калибрует порог.
    if str((params.get("warm", [""])[0])).lower() in ("1", "true", "yes"):
        warm = getattr(h.app.stt, "warmup", None)
        if callable(warm):
            warm()
    h.send_json(h.app.stt.status())


def _stt_transcribe(h, b, _q):
    """Base64 WAV от браузера → текст. Движок и модель выбирает сервер, не клиент."""
    import base64
    from .stt import STTError
    raw = str(b.get("audio") or "").strip()
    if not raw:
        raise ValueError("нужен audio (base64 WAV)")
    try:
        data = base64.b64decode(raw, validate=True)
    except (ValueError, TypeError):
        raise ValueError("audio: ожидается base64") from None
    try:
        out = h.app.stt.transcribe(data, lang=str(b.get("lang") or ""))
    except STTError as exc:
        return h.send_json({"error": "stt_unavailable", "message": str(exc)}, 503)
    h.send_json(out)


def _tasks(h, _b, q):
    """Незавершённые durable-задачи; ?chat_id=... — конкретный чат, ?limit=N."""
    handler = getattr(h.app, "list_tasks", None)
    if not callable(handler):
        return h.send_json({"tasks": []})
    uid = h.storage_uid() if hasattr(h, "storage_uid") else ""
    params = q if isinstance(q, dict) else {}
    raw_chat = (params.get("chat_id") or [None])[0]
    chat_id = None if raw_chat is None else _scope_id(h, str(raw_chat))
    try:
        limit = max(1, min(100, int((params.get("limit") or [20])[0])))
    except (TypeError, ValueError):
        limit = 20
    return h.send_json({"tasks": handler(uid, chat_id=chat_id, limit=limit)})


def _selfdev_summary(h, _b, _q):
    """Сводка S-слоя: эпизоды, калибровка, навыки и их ворота."""
    handler = getattr(h.app, "selfdev_summary", None)
    if not callable(handler):
        return h.send_json({"error": "selfdev недоступен"}, 503)
    uid = h.storage_uid() if hasattr(h, "storage_uid") else ""
    h.send_json(handler(uid))


def _selfdev_signal(h, b, _q):
    """Внешний сигнал: пользователь подтвердил/отклонил эпизод или навык."""
    handler = getattr(h.app, "selfdev_signal", None)
    if not callable(handler):
        return h.send_json({"error": "selfdev недоступен"}, 503)
    uid = h.storage_uid() if hasattr(h, "storage_uid") else ""
    h.send_json(handler(uid, episode_id=str(b.get("episode_id") or ""),
                        skill=str(b.get("skill") or ""), ok=bool(b.get("ok", True)),
                        source=str(b.get("source") or "user"), note=str(b.get("note") or ""),
                        partial=bool(b.get("partial", False))))


def _selfdev_promote(h, b, _q):
    """Продвинуть навык. Ворота серверные: интерфейс не может их обойти."""
    name = str(b.get("skill") or "").strip()
    if not name:
        return h.send_json({"error": "нужен skill"}, 400)
    handler = getattr(h.app, "promote_skill", None)
    if not callable(handler):
        return h.send_json({"error": "selfdev недоступен"}, 503)
    uid = h.storage_uid() if hasattr(h, "storage_uid") else ""
    h.send_json(handler(uid, name))


def _selfdev_demote(h, b, _q):
    """Понизить навык с указанием причины (причина видна в реестре)."""
    name = str(b.get("skill") or "").strip()
    if not name:
        return h.send_json({"error": "нужен skill"}, 400)
    handler = getattr(h.app, "demote_skill", None)
    if not callable(handler):
        return h.send_json({"error": "selfdev недоступен"}, 503)
    uid = h.storage_uid() if hasattr(h, "storage_uid") else ""
    h.send_json(handler(uid, name, str(b.get("reason") or "понижен вручную")))


def _selfdev_rollback(h, b, _q):
    """Откатить навык к прежней версии из .history."""
    name = str(b.get("skill") or "").strip()
    if not name:
        return h.send_json({"error": "нужен skill"}, 400)
    handler = getattr(h.app, "rollback_skill", None)
    if not callable(handler):
        return h.send_json({"error": "selfdev недоступен"}, 503)
    uid = h.storage_uid() if hasattr(h, "storage_uid") else ""
    try:
        version = int(b.get("version", -1))
    except (TypeError, ValueError):
        version = -1
    h.send_json(handler(uid, name, version))


def _selfdev_revise(h, b, _q):
    """Предложить новую версию навыка (ждёт ворот на новых применениях)."""
    name = str(b.get("skill") or "").strip()
    body = str(b.get("body") or "").strip()
    if not name or not body:
        return h.send_json({"error": "нужны skill и body"}, 400)
    handler = getattr(h.app, "revise_skill", None)
    if not callable(handler):
        return h.send_json({"error": "selfdev недоступен"}, 503)
    uid = h.storage_uid() if hasattr(h, "storage_uid") else ""
    h.send_json(handler(uid, name, body, str(b.get("description") or ""),
                        str(b.get("reason") or "")))


def _selfdev_revision_promote(h, b, _q):
    name = str(b.get("skill") or "").strip()
    if not name:
        return h.send_json({"error": "нужен skill"}, 400)
    handler = getattr(h.app, "promote_skill_pending", None)
    if not callable(handler):
        return h.send_json({"error": "selfdev недоступен"}, 503)
    uid = h.storage_uid() if hasattr(h, "storage_uid") else ""
    h.send_json(handler(uid, name))


def _selfdev_revision_discard(h, b, _q):
    name = str(b.get("skill") or "").strip()
    if not name:
        return h.send_json({"error": "нужен skill"}, 400)
    handler = getattr(h.app, "discard_skill_pending", None)
    if not callable(handler):
        return h.send_json({"error": "selfdev недоступен"}, 503)
    uid = h.storage_uid() if hasattr(h, "storage_uid") else ""
    h.send_json(handler(uid, name))


def _consensus(h, b, _q):
    """M3: адвокат → критик → арбитр. Дороже обычного ответа, поэтому явный вызов."""
    question = str(b.get("question") or "").strip()
    if not question:
        return h.send_json({"error": "нужен question"}, 400)
    handler = getattr(h.app, "debate", None)
    if not callable(handler):
        return h.send_json({"error": "консилиум недоступен"}, 503)
    h.send_json(handler(question, model=str(b.get("model") or ""),
                        uid=h.storage_uid() if hasattr(h, "storage_uid") else ""))


def _content_disposition(kind: str, name: str) -> str:
    """RFC 5987: кириллическое имя не ломает HTTP-заголовок (он только latin-1)."""
    name = safe_name(name)
    fallback = re.sub(r"[^\x20-\x7e]", "_", name).replace('"', "'") or "file"
    return f"{kind}; filename=\"{fallback}\"; filename*=UTF-8''{quote(name, safe='')}"


def _files_upload(h, _b, _q):
    store = getattr(h.app, "user_files", None)
    if store is None:
        return h.send_json({"error": "хранилище файлов недоступно"}, 503)
    try:
        raw = h.read_raw()
    except ValueError as exc:
        return h.send_json({"error": str(exc)}, 413)
    name = unquote(h.headers.get("X-Filename") or "") or "file"
    try:
        meta = store.save(h.storage_uid(), name, raw)
    except UserFilesError as exc:
        return h.send_json({"error": str(exc)}, exc.status)
    h.send_json({"file": meta})


def _files_get(h, _b, q):
    store = getattr(h.app, "user_files", None)
    if store is None:
        return h.send_json({"error": "хранилище файлов недоступно"}, 503)
    uid = h.storage_uid()
    fid = str((q.get("id") or [""])[0]).strip()
    if not fid:
        h.send_json({"files": store.list(uid)})
        return
    try:
        meta, raw = store.read_bytes(uid, fid)
    except UserFilesError as exc:
        return h.send_json({"error": str(exc)}, exc.status)
    raw_text = str((q.get("raw") or [""])[0]).lower() in ("1", "true", "yes")
    if meta["kind"] == "image":
        disposition = "inline"
        ctype = meta.get("mime") or "application/octet-stream"
    elif raw_text and meta["kind"] == "text":
        disposition = "inline"
        ctype = "text/plain; charset=utf-8"
    else:
        disposition = "attachment"
        ctype = meta.get("mime") or "application/octet-stream"
    headers = {
        "Content-Disposition": _content_disposition(disposition, meta.get("name") or "file"),
        "X-Content-Type-Options": "nosniff",
    }
    if disposition == "inline" and meta["kind"] == "text":
        headers["Content-Security-Policy"] = "default-src 'none'"
    h.send_bytes(raw, ctype, headers)


def _files_delete(h, _b, q):
    store = getattr(h.app, "user_files", None)
    if store is None:
        return h.send_json({"error": "хранилище файлов недоступно"}, 503)
    fid = str((q.get("id") or [""])[0]).strip()
    if not fid:
        return h.send_json({"error": "нужен id файла"}, 400)
    try:
        store.delete(h.storage_uid(), fid)
    except UserFilesError as exc:
        return h.send_json({"error": str(exc)}, exc.status)
    h.send_json({"ok": True})


ROUTES = {
    ("GET", "/api/settings"): _settings_get,
    ("PUT", "/api/settings"): _settings_put,
    ("GET", "/api/tts/status"): _tts_status,
    ("POST", "/api/tts/segments"): _tts_segments,
    ("POST", "/api/tts"): _tts_speak,
    ("GET", "/api/stt/status"): _stt_status,
    ("POST", "/api/stt"): _stt_transcribe,
    ("GET", "/api/status"): _status,
    ("GET", "/api/models"): _models,
    ("GET", "/api/tools"): _tools,
    ("GET", "/api/memory/facts"): _facts,
    ("GET", "/api/memory/graph"): _graph,
    ("POST", "/api/chat"): _chat,
    ("GET", "/api/chat/stream"): _chat_stream,
    ("GET", "/api/chat/active"): _chat_active,
    ("POST", "/api/chat/stop"): _stop,
    ("POST", "/api/chat/save-memory"): _chat_save_memory,
    ("GET", "/api/chats"): _chats_get,
    ("PUT", "/api/chats"): _chats_put,
    ("DELETE", "/api/chats"): _chats_delete,
    ("GET", "/api/chats/events"): _chats_events,
    ("GET", "/api/mcp/token"): _mcp_token_status,
    ("POST", "/api/mcp/token"): _mcp_token_rotate,
    ("DELETE", "/api/mcp/token"): _mcp_token_revoke,
    ("POST", "/api/memory/ingest"): _ingest,
    ("POST", "/api/memory/search"): _search,
    ("POST", "/api/memory/think"): _think,
    ("POST", "/api/memory/speak"): _speak,
    ("POST", "/api/memory/chain"): _chain,
    ("POST", "/api/memory/confirm"): _confirm,
    ("POST", "/api/memory/retract"): _retract,
    ("POST", "/api/memory/link"): _link,
    ("POST", "/api/memory/supersede"): _supersede,
    ("POST", "/api/memory/consolidate"): _consolidate,
    ("POST", "/api/memory/distill"): _distill,
    ("POST", "/api/memory/dedupe"): _dedupe,
    ("POST", "/api/memory/recombine"): _recombine,
    ("POST", "/api/memory/edit"): _edit_fact,
    ("POST", "/api/memory/forget"): _forget,
    ("GET", "/api/tasks"): _tasks,
    ("GET", "/api/selfdev/summary"): _selfdev_summary,
    ("POST", "/api/selfdev/signal"): _selfdev_signal,
    ("POST", "/api/selfdev/promote"): _selfdev_promote,
    ("POST", "/api/selfdev/demote"): _selfdev_demote,
    ("POST", "/api/selfdev/rollback"): _selfdev_rollback,
    ("POST", "/api/selfdev/revise"): _selfdev_revise,
    ("POST", "/api/selfdev/revision/promote"): _selfdev_revision_promote,
    ("POST", "/api/selfdev/revision/discard"): _selfdev_revision_discard,
    ("POST", "/api/consensus"): _consensus,
    ("GET", "/api/files"): _files_get,
    ("POST", "/api/files"): _files_upload,
    ("DELETE", "/api/files"): _files_delete,
}


def make_server(app, host="127.0.0.1", port=8000, web_dir=WEB_DIR_DEFAULT, auth=None):
    class _H(Handler):
        pass
    env = getattr(app, "env", None) or os.environ
    data_dir = getattr(app, "data_dir", "data")
    _H.app = app
    _H.web_dir = web_dir

    # Серверные чаты и токены: каталог данных MCP берём из той же переменной, что
    # и unified_mcp — иначе веб будет читать не ту базу токенов.
    chat_store = ChatStore(os.path.join(data_dir, "chats.sqlite"))
    settings_store = SettingsStore(os.path.join(data_dir, "settings.sqlite"))
    if getattr(app, "user_files", None) is None:
        app.user_files = UserFiles(os.path.join(data_dir, "user_files"), env)
    mcp_dir = (env.get("PULSENET_DATA_DIR")
               or os.path.join(os.path.dirname(os.path.abspath(data_dir)), "data_unified"))
    os.makedirs(mcp_dir, exist_ok=True)
    token_store = TokenStore(
        os.path.join(mcp_dir, "tokens.sqlite"),
        env.get("PULSENET_MCP_TOKEN", ""), env.get("MCP_OWNER_ID", "owner"),
        secret=env.get("MCP_TOKEN_SECRET", ""),
        key_path=env.get("MCP_TOKEN_KEY_PATH") or os.path.join(mcp_dir, "mcp_token.key"))
    notifier = ChatNotifier()
    _H.chat_store = chat_store
    _H.settings_store = settings_store
    _H.token_store = token_store
    app.token_store = token_store
    app.chat_store = chat_store
    _H.chat_notifier = notifier
    _H.jobs = ChatJobs(app, store=chat_store, notifier=notifier)

    if auth is None:
        cfg = AuthConfig.from_env(env, data_dir=data_dir)
        store = AuthStore(cfg.db_path, cfg.secret_key)
        if cfg.enabled:
            store.init_db()
        auth = AuthAPI(cfg, store, Mailer(cfg))
    _H.auth_api = auth
    _H.auth_cfg = auth.cfg
    srv = ThreadingHTTPServer((host, port), _H)
    srv.daemon_threads = True
    return srv


def serve_forever(app, host, port, web_dir=WEB_DIR_DEFAULT):
    srv = make_server(app, host, port, web_dir)
    print(f"pulsenet: http://{host}:{srv.server_address[1]}/  (бэкенд: {app.backend.name}, память: "
          f"{'вкл' if app.memory_enabled else 'выкл'})")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        # Ctrl+C должен гасить не только HTTP-сокет: генерация, локальный llama-server
        # и отдельный процесс эмбеддингов иначе остаются живыми после выхода.
        app.stop()
        stop_backend = getattr(app.backend, "stop", None)
        if callable(stop_backend):
            try:
                stop_backend()
            except Exception:                      # noqa: BLE001 — уборка не должна ломать выход
                pass
        if getattr(app, "embed_server", None):
            try:
                app.embed_server.stop()
            except Exception:                      # noqa: BLE001
                pass
        srv.server_close()
