# -*- coding: utf-8 -*-
"""Долгоживущие MCP-сессии: переиспользование, переподключение после обрыва, откат."""
import json
import socket
import tempfile
import threading
import time
from types import SimpleNamespace

import pytest

from pulsenet import mcp_client
from pulsenet.mcp_client import MCPClient, MemoryUnavailable


class _Transport:
    """Замена streamablehttp_client: считает открытия транспорта через клиент."""
    client = None
    fail_open = False

    def __init__(self, url, headers=None):
        self.headers = headers

    async def __aenter__(self):
        if _Transport.fail_open:
            raise ConnectionError("connection refused")
        _Transport.client.connects_seen += 1
        return (None, None, None)

    async def __aexit__(self, *a):
        return False


class _Session:
    """Замена ClientSession. Сбои задаются списком: исключение или ответ."""
    script: list = []
    instances = 0

    def __init__(self, r, w):
        _Session.instances += 1

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def initialize(self):
        return None

    async def call_tool(self, tool, args):
        step = _Session.script.pop(0) if _Session.script else "ok"
        if isinstance(step, BaseException):
            raise step
        body = json.dumps({"status": "ok", "tool": tool, "args": args}, ensure_ascii=False)
        return SimpleNamespace(content=[SimpleNamespace(text=body)], isError=False)

    async def list_tools(self):
        return SimpleNamespace(tools=[SimpleNamespace(name="triplex_search", description="",
                                                       inputSchema={"type": "object"})])


@pytest.fixture
def fake(monkeypatch):
    _Session.script = []
    _Session.instances = 0
    _Transport.fail_open = False
    monkeypatch.setattr(mcp_client, "RETRY_DELAY", 0)
    monkeypatch.setattr(MCPClient, "_session", lambda self: (_Session, _Transport))

    def make(**kw):
        client = MCPClient("http://x/mcp", "tok", **kw)
        client.connects_seen = 0
        _Transport.client = client
        return client
    return make


def test_session_is_reused_between_calls(fake):
    client = fake(persist=True)
    for _ in range(3):
        assert client.call("triplex_stats")["tool"] == "triplex_stats"
    assert client.connects == 1                 # одно рукопожатие на три вызова
    assert _Session.instances == 1
    client.close()


def test_dead_session_is_replaced_for_read_tool(fake):
    client = fake(persist=True)
    client.call("triplex_stats")                # сессия открыта
    _Session.script = [ConnectionError("broken pipe")]
    out = client.call("triplex_search", {"query": "q"})   # чтение: повтор на новой сессии
    assert out["tool"] == "triplex_search"
    assert client.connects == 2
    client.close()


def test_write_tool_is_not_retried_but_next_call_reconnects(fake):
    client = fake(persist=True)
    client.call("triplex_stats")
    _Session.script = [ConnectionError("reset")]
    with pytest.raises(MemoryUnavailable):
        client.call("triplex_ingest", {"text": "t"})       # запись: одна попытка
    assert client.connects == 1
    assert client.call("triplex_stats")["tool"] == "triplex_stats"   # следующий вызов — новая сессия
    assert client.connects == 2
    client.close()


def test_server_answer_error_keeps_session(fake):
    from mcp.shared.exceptions import McpError
    from mcp.types import ErrorData

    client = fake(persist=True)
    client.call("triplex_stats")
    _Session.script = [McpError(ErrorData(code=-32602, message="bad args"))]
    with pytest.raises(MemoryUnavailable):
        client.call("triplex_ingest", {"text": "t"})
    assert client.connects == 1                 # ответ сервера — сессия не сбрасывается
    client.close()


def test_persist_off_opens_connection_per_call(fake):
    client = fake(persist=False)
    for _ in range(3):
        client.call("triplex_stats")
    assert client.connects == 3
    assert _Session.instances == 3


def test_outage_on_open_gives_memory_unavailable_and_cooldown(fake):
    client = fake(persist=True, cooldown=60)
    _Transport.fail_open = True
    with pytest.raises(MemoryUnavailable):
        client.call("triplex_ingest", {"text": "t"})
    _Transport.fail_open = False
    with pytest.raises(MemoryUnavailable, match="недавно не отвечал"):
        client.call("triplex_stats")
    client.close()


def test_list_tools_uses_shared_session(fake):
    client = fake(persist=True)
    client.call("triplex_stats")
    names = [t["name"] for t in client.list_tools()]
    assert names == ["triplex_search"]
    assert client.connects == 1
    client.close()


def test_concurrent_calls_share_one_session(fake):
    client = fake(persist=True)
    results, errors = [], []

    def worker(i):
        try:
            results.append(client.call("triplex_search", {"query": str(i)})["args"]["query"])
        except Exception as exc:               # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert not errors
    assert sorted(results) == sorted(str(i) for i in range(8))
    assert client.connects == 1                 # гонка открытий не плодит соединения
    client.close()


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def test_persistent_session_end_to_end_over_http():
    uvicorn = pytest.importorskip("uvicorn")
    pytest.importorskip("mcp.server.fastmcp")
    from pulsenet.unified_mcp.server import Settings, create_app

    cfg = Settings(data_dir=tempfile.mkdtemp(), owner_token="OWNERTOKEN", owner_id="owner",
                   admins={"owner"}, memory_scope="per_user")
    app = create_app(cfg)
    port = _free_port()
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    threading.Thread(target=srv.run, daemon=True).start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)
    client = MCPClient(f"http://127.0.0.1:{port}/mcp", "OWNERTOKEN", persist=True)
    try:
        for _ in range(3):
            stats = client.call("triplex_stats")
            assert isinstance(stats, dict)
        assert client.connects == 1
        names = {t["name"] for t in client.list_tools()}
        assert "triplex_search" in names and client.connects == 1
    finally:
        client.close()
        srv.should_exit = True
