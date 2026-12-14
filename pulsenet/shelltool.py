# -*- coding: utf-8 -*-
"""Ограниченный запуск shell-команд для агента.

Команда выполняется только для явно разрешённых пользователей приложения
(`SHELL_ACCESS_USERS`) и только когда `SHELL_ENABLED=1`. Рабочая директория
ограничена workspace/разрешёнными корнями; вывод обрезается.
"""
from __future__ import annotations

import os
import subprocess
import time
from typing import Dict, List, Optional, Tuple


MAX_OUTPUT = 12_000
DEFAULT_TIMEOUT = 60
MAX_TIMEOUT = 180


class ShellError(Exception):
    pass


def _split_csv(value: str) -> List[str]:
    return [x.strip() for x in str(value or "").replace(";", ",").split(",") if x.strip()]


def _norm(path: str) -> str:
    return os.path.normcase(os.path.realpath(path))


def _inside(path: str, root: str) -> bool:
    try:
        return os.path.commonpath([_norm(path), _norm(root)]) == _norm(root)
    except ValueError:
        return False


class ShellRunner:
    def __init__(self, workspace: str, roots: Optional[Dict[str, str]] = None,
                 env: Optional[dict] = None):
        env = env or {}
        self.workspace = os.path.realpath(workspace)
        self.roots = dict(roots or {})
        self.enabled = str(env.get("SHELL_ENABLED", "0") or "0").strip().lower() in {
            "1", "true", "yes", "on"}
        self.allowed_users = set(_split_csv(env.get("SHELL_ACCESS_USERS", "")))
        try:
            self.timeout = max(5, min(int(env.get("SHELL_TIMEOUT_SEC", DEFAULT_TIMEOUT)), MAX_TIMEOUT))
        except (TypeError, ValueError):
            self.timeout = DEFAULT_TIMEOUT
        try:
            self.max_output = max(1000, min(int(env.get("SHELL_MAX_OUTPUT", MAX_OUTPUT)), 100_000))
        except (TypeError, ValueError):
            self.max_output = MAX_OUTPUT

    def allowed_for(self, uid: str) -> bool:
        uid = str(uid or "").strip()
        return self.enabled and bool(uid) and uid in self.allowed_users

    def _allowed_roots(self) -> List[str]:
        roots = [self.workspace]
        roots.extend(os.path.realpath(p) for p in self.roots.values() if p)
        # unique, keep order
        out = []
        seen = set()
        for r in roots:
            k = _norm(r)
            if k in seen:
                continue
            seen.add(k)
            out.append(r)
        return out

    def resolve_cwd(self, cwd: str = "") -> str:
        cwd = str(cwd or "").strip()
        path = os.path.realpath(cwd) if cwd else self.workspace
        if not os.path.isdir(path):
            raise ShellError(f"Рабочая директория не найдена: {cwd or self.workspace}")
        for root in self._allowed_roots():
            if _inside(path, root):
                return path
        raise ShellError("Рабочая директория вне разрешённых корней")

    def run(self, command: str, uid: str, cwd: str = "",
            timeout_sec: Optional[int] = None) -> dict:
        if not self.enabled:
            raise ShellError("Shell отключён (SHELL_ENABLED=0)")
        uid = str(uid or "").strip()
        if not uid or uid not in self.allowed_users:
            raise ShellError("Shell недоступен для этого пользователя")
        command = str(command or "").strip()
        if not command:
            raise ShellError("Пустая команда")
        if len(command) > 4000:
            raise ShellError("Команда слишком длинная")
        workdir = self.resolve_cwd(cwd)
        timeout = self.timeout
        if timeout_sec is not None:
            try:
                timeout = max(5, min(int(timeout_sec), MAX_TIMEOUT))
            except (TypeError, ValueError):
                timeout = self.timeout
        started = time.time()
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", command],
                cwd=workdir,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                env={**os.environ},
            )
        except subprocess.TimeoutExpired as exc:
            out = (exc.stdout or "") if isinstance(exc.stdout, str) else (exc.stdout or b"").decode("utf-8", "replace")
            err = (exc.stderr or "") if isinstance(exc.stderr, str) else (exc.stderr or b"").decode("utf-8", "replace")
            return {
                "ok": False, "exit_code": None, "timeout": True,
                "cwd": workdir, "duration_ms": int((time.time() - started) * 1000),
                "stdout": self._clip(out), "stderr": self._clip(err),
                "error": f"Команда превысила таймаут {timeout} с",
            }
        except Exception as exc:  # noqa: BLE001
            raise ShellError(f"Не удалось запустить команду: {exc}") from exc
        stdout = self._clip(proc.stdout or "")
        stderr = self._clip(proc.stderr or "")
        return {
            "ok": proc.returncode == 0,
            "exit_code": proc.returncode,
            "timeout": False,
            "cwd": workdir,
            "duration_ms": int((time.time() - started) * 1000),
            "stdout": stdout,
            "stderr": stderr,
            "truncated": len(proc.stdout or "") > self.max_output or len(proc.stderr or "") > self.max_output,
        }

    def _clip(self, text: str) -> str:
        text = str(text or "")
        if len(text) <= self.max_output:
            return text
        return text[:self.max_output] + f"\n… (вывод обрезан до {self.max_output} символов)"
