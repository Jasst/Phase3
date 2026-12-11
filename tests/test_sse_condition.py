# -*- coding: utf-8 -*-
"""SSE ChatJob просыпается по изменению, а не опрашивается каждые 50 мс."""
from __future__ import annotations

import threading
import time

from pulsenet.server import ChatJob


def test_wait_change_returns_when_delta_arrives():
    job = ChatJob("c", "m")
    ver = job.version()
    done = threading.Event()

    def waiter():
        job.wait_change(ver, timeout=1.0)
        done.set()

    thread = threading.Thread(target=waiter, daemon=True)
    thread.start()
    job.add_delta("token", "привет")
    assert done.wait(0.5)
    thread.join(0.5)
    assert job.version() == ver + 1


def test_wait_change_checks_version_to_avoid_lost_wakeup():
    job = ChatJob("c", "m")
    ver = job.version()
    job.add_delta("token", "x")          # событие между version() и wait_change
    started = time.monotonic()
    job.wait_change(ver, timeout=1.0)   # не должно ждать таймаут
    assert time.monotonic() - started < 0.2


def test_wait_change_times_out_without_changes():
    job = ChatJob("c", "m")
    ver = job.version()
    started = time.monotonic()
    job.wait_change(ver, timeout=0.01)
    assert time.monotonic() - started >= 0.01
    assert job.version() == ver


def test_service_finish_marker_does_not_bump_version():
    job = ChatJob("c", "m")
    ver = job.version()
    job.add_delta("finish", "stop")
    assert job.version() == ver


def test_complete_and_fail_notify_all_waiters():
    job = ChatJob("c", "m")
    ver = job.version()
    awakened = []
    barrier = threading.Barrier(3)

    def waiter():
        barrier.wait(timeout=0.5)
        job.wait_change(ver, timeout=1.0)
        awakened.append(1)

    threads = [threading.Thread(target=waiter, daemon=True) for _ in range(2)]
    for thread in threads:
        thread.start()
    barrier.wait(timeout=0.5)
    job.complete("answer", 0, "done")
    for thread in threads:
        thread.join(0.5)
    assert len(awakened) == 2

    failed = ChatJob("c", "m")
    ver = failed.version()
    event = threading.Event()

    def failed_waiter():
        failed.wait_change(ver, timeout=1.0)
        event.set()

    thread = threading.Thread(target=failed_waiter, daemon=True)
    thread.start()
    failed.fail("error", 0)
    assert event.wait(0.5)
    thread.join(0.5)


def test_stream_job_waits_on_change_instead_of_sleeping():
    job = ChatJob("c", "m")
    waits = []

    def wait_change(ver, timeout=1.0):
        waits.append((ver, timeout))
        job.complete("", 0, "done")

    job.wait_change = wait_change

    class Output:
        def __init__(self):
            self.data = []

        def write(self, data):
            self.data.append(data)

        def flush(self):
            pass

    output = Output()
    handler = object.__new__(__import__("pulsenet.server", fromlist=["Handler"]).Handler)
    handler.wfile = output
    handler.sse = lambda payload: output.data.append(str(payload))
    handler.send_response = lambda *_args: None
    handler.send_header = lambda *_args: None
    handler.end_headers = lambda: None
    handler.stream_job(job)
    assert waits == [(0, 1.0)]


def test_stream_job_done_answer_is_authoritative_even_when_empty():
    job = ChatJob("c", "m")
    job.add_delta("token", "Сохранил заметку.")   # уже показанный черновик
    job.complete("", 0, "done")                    # авторитетный итог пуст/отменён
    events = []

    class Output:
        def write(self, _data):
            pass

        def flush(self):
            pass

    handler = object.__new__(__import__("pulsenet.server", fromlist=["Handler"]).Handler)
    handler.wfile = Output()
    handler.sse = events.append
    handler.send_response = lambda *_args: None
    handler.send_header = lambda *_args: None
    handler.end_headers = lambda: None
    handler.stream_job(job)

    done = next(ev["done"] for ev in events if isinstance(ev, dict) and ev.get("done"))
    assert done["answer"] == ""                    # нельзя вернуть обрывочный черновик
