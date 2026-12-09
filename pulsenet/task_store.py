# -*- coding: utf-8 -*-
"""Durable-план агента.

План из ``todo_write`` раньше жил внутри одного хода: следующий запрос начинал
с чистого листа, а перезапуск сервера терял всё. Здесь план хранится в SQLite
по ключу (uid, chat_id) и переживает ходы, рестарты и переключение устройств.

Таблица сознательно повторяет поля из брифа: task_id / chat_id / uid / goal /
plan / status / steps / artifacts / version / updated_at. ``steps`` — короткая
летопись ходов по задаче (до 50 записей), а не полная трасса: она нужна, чтобы
после рестарта было видно, что уже предпринималось.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
import uuid
from typing import List, Optional

MAX_STEPS = 50


class TaskStore:
    def __init__(self, path: str):
        self.path = os.path.abspath(path)
        parent = os.path.dirname(self.path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(self.path, check_same_thread=False, timeout=10)
        self._db.row_factory = sqlite3.Row
        with self._lock:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA busy_timeout=10000")
            self._db.executescript("""
                CREATE TABLE IF NOT EXISTS tasks (
                    task_id TEXT PRIMARY KEY,
                    uid TEXT NOT NULL,
                    chat_id TEXT NOT NULL,
                    goal TEXT NOT NULL DEFAULT '',
                    plan TEXT NOT NULL DEFAULT '[]',
                    status TEXT NOT NULL DEFAULT 'active',
                    steps TEXT NOT NULL DEFAULT '[]',
                    artifacts TEXT NOT NULL DEFAULT '[]',
                    version INTEGER NOT NULL DEFAULT 1,
                    created REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    UNIQUE(uid, chat_id)
                );
                CREATE INDEX IF NOT EXISTS idx_tasks_uid
                    ON tasks(uid, updated_at);
            """)
            self._db.commit()

    @staticmethod
    def _dump(obj) -> str:
        return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))

    @staticmethod
    def _load(raw: str, fallback):
        try:
            return json.loads(raw)
        except (TypeError, ValueError):
            return fallback

    def _row(self, row: sqlite3.Row) -> dict:
        return {
            "task_id": row["task_id"],
            "uid": row["uid"],
            "chat_id": row["chat_id"],
            "goal": row["goal"] or "",
            "plan": self._load(row["plan"], []),
            "status": row["status"] or "active",
            "steps": self._load(row["steps"], []),
            "artifacts": self._load(row["artifacts"], []),
            "version": int(row["version"] or 0),
            "created": float(row["created"] or 0.0),
            "updated_at": float(row["updated_at"] or 0.0),
        }

    def get(self, uid: str, chat_id: str) -> Optional[dict]:
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM tasks WHERE uid = ? AND chat_id = ?",
                (uid or "", chat_id or "")).fetchone()
            return self._row(row) if row else None

    def save(self, uid: str, chat_id: str, *, goal: str = "", plan: Optional[List[dict]] = None,
             status: Optional[str] = None, artifacts: Optional[List[dict]] = None) -> dict:
        """Создать или обновить задачу. Версия растёт на каждом изменении плана."""
        now = time.time()
        uid, chat_id = uid or "", chat_id or ""
        if status is None and plan is not None:
            status = "done" if plan and all(str(i.get("status") or "") == "done" for i in plan) else "active"
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM tasks WHERE uid = ? AND chat_id = ?", (uid, chat_id)).fetchone()
            if row is None:
                task_id = "t:" + uuid.uuid4().hex[:16]
                self._db.execute(
                    "INSERT INTO tasks(task_id, uid, chat_id, goal, plan, status, steps, artifacts, "
                    "version, created, updated_at) VALUES (?, ?, ?, ?, ?, ?, '[]', ?, 1, ?, ?)",
                    (task_id, uid, chat_id, goal or "",
                     self._dump(plan or []), status or "active",
                     self._dump(artifacts or []), now, now))
            else:
                old = self._row(row)
                self._db.execute(
                    "UPDATE tasks SET goal = ?, plan = ?, status = ?, artifacts = ?, "
                    "version = version + 1, updated_at = ? WHERE task_id = ?",
                    (goal if goal else old["goal"],
                     self._dump(plan if plan is not None else old["plan"]),
                     status or old["status"],
                     self._dump(artifacts if artifacts is not None else old["artifacts"]),
                     now, old["task_id"]))
            self._db.commit()
            row = self._db.execute(
                "SELECT * FROM tasks WHERE uid = ? AND chat_id = ?", (uid, chat_id)).fetchone()
            return self._row(row)

    def reset(self, uid: str, chat_id: str, *, goal: str = "") -> Optional[dict]:
        """Очистить маршрут/цель при смене траектории; артефакты и журнал шагов не удаляем."""
        uid, chat_id = uid or "", chat_id or ""
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM tasks WHERE uid = ? AND chat_id = ?", (uid, chat_id)).fetchone()
            if row is None:
                return None
            self._db.execute(
                "UPDATE tasks SET goal = ?, plan = '[]', status = 'active', "
                "version = version + 1, updated_at = ? WHERE task_id = ?",
                (goal or "", time.time(), row["task_id"]))
            self._db.commit()
            return self.get(uid, chat_id)

    def add_step(self, uid: str, chat_id: str, step: dict) -> Optional[dict]:
        """Дописать запись о ходе. Хранится только хвост, чтобы база не росла вечно."""
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM tasks WHERE uid = ? AND chat_id = ?",
                (uid or "", chat_id or "")).fetchone()
            if row is None:
                return None
            data = self._row(row)
            steps = (data["steps"] + [step])[-MAX_STEPS:]
            self._db.execute(
                "UPDATE tasks SET steps = ?, version = version + 1, updated_at = ? "
                "WHERE task_id = ?", (self._dump(steps), time.time(), data["task_id"]))
            self._db.commit()
            return data

    def close(self, uid: str, chat_id: str) -> Optional[dict]:
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM tasks WHERE uid = ? AND chat_id = ?",
                (uid or "", chat_id or "")).fetchone()
            if row is None:
                return None
            self._db.execute(
                "UPDATE tasks SET status = 'done', version = version + 1, updated_at = ? "
                "WHERE task_id = ?", (time.time(), row["task_id"]))
            self._db.commit()
            return self.get(uid, chat_id)

    def active(self, uid: str, limit: int = 20) -> List[dict]:
        """Незавершённые задачи пользователя, свежие сверху."""
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM tasks WHERE uid = ? AND status = 'active' "
                "ORDER BY updated_at DESC LIMIT ?", (uid or "", max(1, int(limit)))).fetchall()
            return [self._row(r) for r in rows]
