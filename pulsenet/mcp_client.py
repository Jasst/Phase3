# -*- coding: utf-8 -*-
"""Клиент MCP-сервера памяти для чата и адаптер RemoteMemory.

Чат не открывает журнал сам: все операции с памятью идут через pulsenet-unified, который
единственный владеет журналом. RemoteMemory повторяет интерфейс TriplexMemory, поэтому остальной
код приложения не меняется.

Ошибки связи — MemoryUnavailable (память недоступна, чат продолжает работать без неё).
Отказ сервера по существу (например, неизвестный факт) — ValueError с текстом сервера.
"""
from __future__ import annotations

import asyncio
import contextvars
import json
import threading
import time
from typing import Any, Dict, List, Optional


class MemoryUnavailable(RuntimeError):
    """MCP-сервер памяти не отвечает или не принимает токен."""


def _http_detail(exc: BaseException) -> str:
    """Достать HTTP-причину из ExceptionGroup, который поднимает MCP-клиент.

    streamablehttp_client оборачивает ошибки запроса в anyio.TaskGroup, поэтому
    наружу видно только «unhandled errors in a TaskGroup». Без распаковки
    пользователь не отличит 401 (плохой токен) от обычного недоступного сервера.
    """
    try:
        from httpx import HTTPStatusError
    except ImportError:  # httpx — зависимость mcp, но клиент не должен падать без неё
        return ""
    seen: set[int] = set()
    stack = [exc]
    while stack:
        cur = stack.pop()
        if id(cur) in seen:
            continue
        seen.add(id(cur))
        if isinstance(cur, HTTPStatusError):
            code = cur.response.status_code
            if code in (401, 403):
                hint = "неверный или отозванный токен (PULSENET_CHAT_MCP_TOKEN)"
            elif code == 503:
                hint = "сервер памяти не настроен (нет PULSENET_MCP_TOKEN)"
            else:
                hint = f"HTTP {code}"
            return f"HTTP {code}: {hint}"
        stack.extend(getattr(cur, "exceptions", ()) or ())
        if cur.__cause__ is not None:
            stack.append(cur.__cause__)
        if cur.__context__ is not None:
            stack.append(cur.__context__)
    return ""


def _content_text(content) -> str:
    """Собрать текст из content blocks MCP. image_generate может вернуть image + text —
    брать content[0].text нельзя: у image-блока нет поля text."""
    parts: List[str] = []
    for block in (content or []):
        text = getattr(block, "text", None)
        if text is None and isinstance(block, dict):
            text = block.get("text")
        if isinstance(text, str):
            parts.append(text)
    return "\n".join(parts) if parts else "{}"


# Инструменты только для чтения: при сбое связи их можно повторить один раз.
# Записи (triplex_ingest и т. п.) не повторяем, чтобы не создать дубль.
READ_TOOLS = frozenset({"triplex_search", "triplex_think", "triplex_facts", "triplex_graph",
                        "triplex_associations", "triplex_stats", "activity_recent",
                        "pulsenet_guide", "whoami", "web_search", "web_fetch"})
RETRY_DELAY = 0.7


def _is_outage(exc: BaseException, detail: str) -> bool:
    """Сбой связи или сервера (а не отказ по существу и не таймаут долгой операции)."""
    return not isinstance(exc, TimeoutError) and "HTTP 40" not in detail


PERSIST_MAX = 16          # сколько пользовательских MCP-сессий держим открытыми одновременно


def _is_server_answer(exc: BaseException) -> bool:
    """Сервер ответил ошибкой JSON-RPC — сессия жива, переподключаться не нужно."""
    try:
        from mcp.shared.exceptions import McpError
    except ImportError:
        return False
    return isinstance(exc, McpError)


class _Conn:
    """Одна долгоживущая сессия: задача-держатель открывает транспорт и закрывает его сама."""

    def __init__(self, token: str):
        self.token = token
        self.session = None
        self.stop: Optional[asyncio.Event] = None
        self.task: Optional[asyncio.Task] = None
        self.closed = False


class _LoopThread:
    """Фоновый asyncio-цикл клиента. Вызовы приходят из рабочих потоков чата и
    выполняются здесь, поэтому сессии переживают отдельные вызовы."""

    def __init__(self):
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, name="mcp-client-loop",
                                       daemon=True)
        self.thread.start()

    def run(self, make_coro, timeout: float):
        fut = asyncio.run_coroutine_threadsafe(make_coro(), self.loop)
        try:
            return fut.result(timeout)
        except TimeoutError:
            fut.cancel()
            raise


class MCPClient:
    def __init__(self, url: str, token: str, timeout: float = 30.0, cooldown: float = 0.0,
                 ingest_timeout: Optional[float] = None, persist: bool = True):
        self.url = url
        self.token = token
        self.timeout = timeout
        # Экстракция фактов — самая долгая операция: локальная LLM пишет JSON в несколько
        # проходов. Общего таймаута в 30 с не хватает (боевой прогон с gemma-4-26b упирался
        # в TimeoutError, хотя сервер успешно досылал документ). Таймаут отделяется только
        # для ingest, остальные вызовы остаются быстрыми.
        self.ingest_timeout = max(float(timeout),
                                  float(ingest_timeout if ingest_timeout is not None else 180.0))
        # Пауза после сбоя связи: следующие вызовы сразу получают MemoryUnavailable, а не ждут
        # таймаут каждый. В одном ходе агента таких вызовов бывает несколько.
        self.cooldown = max(0.0, float(cooldown))
        self._down_until = 0.0
        # persist=True: одна сессия на ключ переиспользуется между вызовами (без повторного
        # initialize на каждый инструмент). persist=False — прежнее поведение: сессия на вызов.
        self.persist = bool(persist)
        self.connects = 0                       # сколько раз открыт транспорт (для диагностики)
        self._conns: Dict[str, _Conn] = {}
        self._conn_lock: Optional[asyncio.Lock] = None
        self._loop_thread: Optional[_LoopThread] = None
        self._loop_init = threading.Lock()
        # Один MCP-клиент, но ключ выбирается для каждого вызова и пользователя.
        # ContextVar предотвращает утечку ключа между конкурентными потоками чата.
        self._request_token = contextvars.ContextVar("mcp_request_token", default=None)

    def set_token(self, token: str):
        """Установить ключ текущего контекста; возвращает reset-токен."""
        return self._request_token.set((token or "").strip())

    def reset_token(self, reset) -> None:
        self._request_token.reset(reset)

    def _token(self) -> str:
        return self._request_token.get() or self.token

    def _session(self):
        from mcp import ClientSession
        from mcp.client.streamable_http import streamablehttp_client
        if not self._token():
            raise MemoryUnavailable("не задан MCP-ключ пользователя/PULSENET_CHAT_MCP_TOKEN (см. .env.example)")
        return ClientSession, streamablehttp_client

    def _check_cooldown(self) -> None:
        if self.cooldown and time.monotonic() < self._down_until:
            raise MemoryUnavailable(f"MCP-сервер недавно не отвечал ({self.url}); повторим позже")

    def _fail(self, exc: BaseException) -> MemoryUnavailable:
        detail = _http_detail(exc) or str(exc) or type(exc).__name__
        if self.cooldown and _is_outage(exc, detail):
            self._down_until = time.monotonic() + self.cooldown
        return MemoryUnavailable(f"MCP-сервер недоступен ({self.url}): {detail}")

    # ----- выполнение на фоновом цикле -----

    def _loop_thread_get(self) -> _LoopThread:
        with self._loop_init:
            if self._loop_thread is None:
                self._loop_thread = _LoopThread()
            return self._loop_thread

    async def _open(self, token: str, ClientSession, factory) -> _Conn:
        loop = asyncio.get_running_loop()
        ready = loop.create_future()
        conn = _Conn(token)

        async def hold():
            try:
                async with factory(self.url, headers={"Authorization": f"Bearer {token}"}) as (r, w, _):
                    async with ClientSession(r, w) as sess:
                        await sess.initialize()
                        conn.session = sess
                        conn.stop = asyncio.Event()
                        if not ready.done():
                            ready.set_result(None)
                        await conn.stop.wait()
            except Exception as exc:              # noqa: BLE001 — ошибка уходит тому, кто ждёт
                if not ready.done():
                    ready.set_exception(exc)
            finally:
                conn.closed = True

        conn.task = loop.create_task(hold())
        self.connects += 1
        try:
            await asyncio.wait_for(ready, self.timeout)
        except BaseException:
            conn.task.cancel()
            raise
        return conn

    async def _session_for(self, token: str, ClientSession, factory) -> _Conn:
        if self._conn_lock is None:
            self._conn_lock = asyncio.Lock()
        conn = self._conns.get(token)
        if conn is not None and not conn.closed:
            return conn
        async with self._conn_lock:
            conn = self._conns.get(token)
            if conn is not None and not conn.closed:
                return conn
            self._conns.pop(token, None)
            conn = await self._open(token, ClientSession, factory)
            self._conns[token] = conn
            while len(self._conns) > PERSIST_MAX:          # самую давнюю сессию закрываем
                self._drop_conn(next(iter(self._conns)))
            return conn

    def _drop_conn(self, token: str, conn: Optional[_Conn] = None) -> None:
        current = self._conns.get(token)
        if current is None or (conn is not None and current is not conn):
            return
        del self._conns[token]
        current.closed = True
        if current.stop is not None:
            current.stop.set()                  # держатель выйдет из контекста и закроет транспорт
        elif current.task is not None:
            current.task.cancel()

    async def _invoke(self, token: str, ClientSession, factory, op, timeout: float):
        conn = await self._session_for(token, ClientSession, factory)
        try:
            return await asyncio.wait_for(op(conn.session), timeout)
        except TimeoutError:
            # Долгий вызов мог оставить сессию в незавершённом запросе: следующий
            # вызов встал бы за ним в очередь и тоже упал по таймауту навсегда.
            # Закрываем соединение, чтобы следующий вызов открыл свежую сессию.
            self._drop_conn(token, conn)
            raise
        except Exception as exc:                # noqa: BLE001
            if not _is_server_answer(exc):
                self._drop_conn(token, conn)    # обрыв связи: следующий вызов откроет заново
            raise

    def _exec(self, op, timeout: float):
        """Выполнить op(session) и вернуть результат. Режим persist — общая сессия,
        иначе — одноразовое соединение, как раньше."""
        ClientSession, factory = self._session()
        token = self._token()
        if not self.persist:
            async def once():
                async with factory(self.url, headers={"Authorization": f"Bearer {token}"}) as (r, w, _):
                    async with ClientSession(r, w) as sess:
                        await sess.initialize()
                        return await op(sess)
            self.connects += 1
            return asyncio.run(asyncio.wait_for(once(), timeout))
        lt = self._loop_thread_get()
        return lt.run(lambda: self._invoke(token, ClientSession, factory, op, timeout),
                      timeout + self.timeout + 5)

    def close(self) -> None:
        """Закрыть все открытые сессии (при остановке приложения)."""
        if self._loop_thread is None:
            return

        async def stop_all():
            for token in list(self._conns):
                self._drop_conn(token)

        try:
            self._loop_thread.run(stop_all, 10)
        except Exception:                       # noqa: BLE001 — при остановке не падаем
            pass

    # ----- публичные вызовы -----

    def list_tools(self) -> List[dict]:
        """Каталог инструментов MCP-сервера. Раньше чат его не запрашивал — отсюда и
        «я текстовая нейросеть»: модель видела только 4 захардкоженных имени."""
        self._session()
        self._check_cooldown()
        try:
            res = self._exec(lambda sess: sess.list_tools(), self.timeout)
        except Exception as exc:                # noqa: BLE001
            raise self._fail(exc) from exc
        return [{
            "name": t.name,
            "description": getattr(t, "description", "") or "",
            "inputSchema": getattr(t, "inputSchema", None) or {"type": "object", "properties": {}},
        } for t in (res.tools or [])]

    def call(self, tool: str, args: Optional[Dict[str, Any]] = None,
             timeout: Optional[float] = None) -> dict:
        self._session()
        self._check_cooldown()
        attempts = 2 if tool in READ_TOOLS else 1
        for attempt in range(attempts):
            try:
                res = self._exec(lambda sess: sess.call_tool(tool, args or {}),
                                 timeout or self.timeout)
                break
            except Exception as exc:            # noqa: BLE001
                detail = _http_detail(exc) or str(exc) or type(exc).__name__
                if attempt + 1 < attempts and _is_outage(exc, detail):
                    time.sleep(RETRY_DELAY)
                    continue
                raise self._fail(exc) from exc
        text = _content_text(res.content)
        if getattr(res, "isError", False):
            raise MemoryUnavailable(text[:300])
        try:
            data = json.loads(text)
        except ValueError as exc:
            raise MemoryUnavailable("ответ MCP-сервера не является JSON") from exc
        if isinstance(data, dict) and data.get("status") == "error":
            raise ValueError(str(data.get("message", "ошибка памяти")))
        return data


class RemoteMemory:
    """Тот же интерфейс, что у TriplexMemory, но данные — на MCP-сервере."""

    backend = "mcp"

    def __init__(self, client: MCPClient):
        self.client = client

    def recall(self, query: str, as_of: Optional[str] = None, k_facts: int = 8,
               include_archived: bool = False, activate: bool = True,
               remember_thought: bool = True, goal: str = "", steps: int = 3,
               scope: str = "", adaptive: bool = True,
               parent_thought_id: Optional[str] = None,
               k_chunks: Optional[int] = None, coarse: Optional[int] = None,
               depth: Optional[int] = None, min_confidence: Optional[float] = None,
               open_questions_limit: Optional[int] = None,
               budget_facts_chars: Optional[int] = None,
               budget_chunks_chars: Optional[int] = None,
               memory: Optional[str] = None) -> dict:
        args: Dict[str, Any] = {"query": query, "k": int(k_facts),
                                "include_archived": bool(include_archived),
                                "activate": bool(activate),
                                "remember_thought": bool(remember_thought),
                                "goal": goal, "adaptive": bool(adaptive)}
        # Не отправляем inert keys: передаём только то, что понимает triplex_search/mem.recall.
        if scope:
            args["scope"] = scope
        if k_chunks is not None:
            args["k_chunks"] = int(k_chunks)
        if coarse is not None:
            args["coarse"] = int(coarse)
        if depth is not None:
            args["depth"] = int(depth)
        if min_confidence is not None:
            args["min_confidence"] = float(min_confidence)
        if open_questions_limit is not None:
            args["open_questions_limit"] = int(open_questions_limit)
        if budget_facts_chars is not None:
            args["budget_facts_chars"] = int(budget_facts_chars)
        if budget_chunks_chars is not None:
            args["budget_chunks_chars"] = int(budget_chunks_chars)
        if memory:
            args["memory"] = memory
        if as_of:
            args["as_of"] = as_of
        if parent_thought_id:
            args["parent_thought_id"] = parent_thought_id
        return self.client.call("triplex_search", args)

    def think(self, query: str, goal: str = "", k: int = 8, steps: int = 3,
              as_of: Optional[str] = None, scope: str = "",
              parent_thought_id: Optional[str] = None, adaptive: bool = True) -> dict:
        args: Dict[str, Any] = {"query": query, "goal": goal, "k": int(k), "steps": int(steps),
                                "adaptive": bool(adaptive)}
        if as_of:
            args["as_of"] = as_of
        if parent_thought_id:
            args["parent_thought_id"] = parent_thought_id
        return self.client.call("triplex_think", args)

    def feedback(self, fact_ids: Optional[List[str]] = None, valence: Optional[float] = None,
                 thought_id: Optional[str] = None, verdicts: Optional[List[dict]] = None,
                 overall_valence: Optional[float] = None, outcome: str = "",
                 scope: Optional[str] = None) -> dict:
        args: Dict[str, Any] = {}
        if fact_ids is not None:
            args["fact_ids"] = list(fact_ids)
        if valence is not None:
            args["valence"] = float(valence)
        if thought_id:
            args["thought_id"] = thought_id
        if verdicts is not None:
            args["verdicts"] = verdicts
        if overall_valence is not None:
            args["overall_valence"] = float(overall_valence)
        if outcome:
            args["outcome"] = outcome
        if scope is not None:
            args["scope"] = scope
        return self.client.call("triplex_feedback", args)

    def impulses(self, limit: int = 5, min_count: int = 1) -> dict:
        """Автономные мысли из журнала MCP-сервера: те же кандидаты, что и локальный дистиллят."""
        return self.client.call("triplex_impulses",
                                {"limit": int(limit), "min_count": int(min_count)})

    def ingest(self, text: str, session_id: str = "", role: str = "user",
               recorded_at: Optional[str] = None, model: str = "") -> dict:
        # Обычные сообщения сохраняются с серверным временем. А «чат → память»
        # передаёт стабильное recorded_at: иначе каждый повтор создавал бы новый doc_id.
        # model — модель текущего ответа: факты извлекаются ею же, а не TRIPLEX_LLM_MODEL из .env.
        args = {"text": text, "session_id": session_id, "role": role}
        if recorded_at:
            args["recorded_at"] = recorded_at
        if model:
            args["model"] = model
        return self.client.call("triplex_ingest", args,
                                timeout=getattr(self.client, "ingest_timeout", None))

    def associations(self, fact_ids, limit: int = 8) -> List[dict]:
        """Соседи сущностей фокуса: тот же контракт, что у TriplexMemory.associations."""
        ids = [str(x) for x in (fact_ids or []) if str(x)]
        if not ids:
            return []
        out = self.client.call("triplex_associations",
                               {"fact_ids": ids, "limit": int(limit)})
        return out.get("associations", []) if isinstance(out, dict) else []

    def stats(self) -> dict:
        return self.client.call("triplex_stats").get("memory", {})

    def graph(self, max_edges: int = 200, scope: str = "") -> dict:
        return self.client.call("triplex_graph", {"max_edges": int(max_edges)})

    def list_facts(self, limit: int = 50) -> List[dict]:
        return self.client.call("triplex_facts", {"limit": int(limit)}).get("facts", [])

    def confirm(self, fact_id: str, yes: bool) -> dict:
        return self.client.call("triplex_confirm", {"fact_id": fact_id, "yes": bool(yes)})

    def retract(self, fact_id: str) -> dict:
        return self.client.call("triplex_retract", {"fact_id": fact_id})

    def merge_alias(self, entity_id: str, alias: str) -> dict:
        return self.client.call("triplex_link", {"entity_id": entity_id, "alias": alias})

    def supersede(self, old_fact_id: str, s_name: str, r: str, o_name: str, valid_from: str,
                  source: dict, confidence: float = 0.8, functional: bool = False) -> dict:
        return self.client.call("triplex_supersede", {
            "old_fact_id": old_fact_id, "s": s_name, "r": r, "o": o_name, "valid_from": valid_from,
            "doc_id": source["doc_id"], "span": source["span"],
            "confidence": confidence, "functional": functional,
        })
