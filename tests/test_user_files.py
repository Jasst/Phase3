# -*- coding: utf-8 -*-
"""Вложения чата: хранение, промпт-контекст и инструменты attach_*."""
import json

from pulsenet.user_files import UserFiles, public_meta
from pulsenet.tools import ChatTools


def test_user_files_save_list_read_search_and_delete(tmp_path):
    store = UserFiles(str(tmp_path / "files"), {"USER_FILES_MAX_MB": "1"})
    meta = store.save("u1", "hello.py", b"print('hi')\n# TODO\n")
    assert meta["id"]
    assert meta["kind"] == "text"
    assert meta["name"] == "hello.py"

    listed = store.list("u1")
    assert [m["id"] for m in listed] == [meta["id"]]

    got, raw = store.read_bytes("u1", meta["id"])
    assert got["name"] == "hello.py"
    assert b"print" in raw

    text = store.read_text("u1", meta["id"], offset=0, limit=200)
    assert "print('hi')" in text["text"]
    assert text["total_lines"] >= 2

    found = store.search_text("u1", meta["id"], "TODO")
    assert found["matches"]
    assert found["matches"][0]["line"] == 2

    block = store.context_block("u1", meta)
    assert "hello.py" in block
    assert "id=" + meta["id"] in block
    assert "print('hi')" in block

    store.delete("u1", meta["id"])
    assert store.list("u1") == []


def test_user_files_detects_image_and_isolates_users(tmp_path):
    store = UserFiles(str(tmp_path / "files"))
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 32
    a = store.save("alice", "shot.png", png)
    b = store.save("bob", "shot.png", png)
    assert a["kind"] == "image"
    assert b["kind"] == "image"
    # одинаковое содержимое => одинаковый id, но хранилища пользователей раздельные
    assert a["id"] == b["id"]
    assert store.list("alice")[0]["id"] == a["id"]
    assert store.list("bob")[0]["id"] == b["id"]
    assert store.get("alice", b["id"]) is not None
    store.delete("alice", a["id"])
    assert store.get("alice", a["id"]) is None
    assert store.get("bob", b["id"]) is not None


def test_attach_tools_read_and_search(tmp_path):
    store = UserFiles(str(tmp_path / "files"))
    meta = store.save("u1", "notes.txt", "Первая строка\nВторая строка\nТретья".encode("utf-8"))
    tools = ChatTools(recall=lambda q, k=5: [], remember=lambda t: {"status": "ok"},
                      attach_store=store, attach_uid="u1", attach_files=[public_meta(meta)])

    names = tools.available(web=False, memory=False)
    assert "attach_list" in names
    assert "attach_read" in names
    assert "attach_search" in names

    out = tools.run("attach_read", {"file_id": meta["id"], "offset": 0, "limit": 200})
    assert out.ok
    assert "Первая строка" in out.text

    found = tools.run("attach_search", {"file_id": meta["id"], "pattern": "Вторая"})
    assert found.ok
    assert "Вторая строка" in found.text

    listed = tools.run("attach_list", {})
    assert listed.ok
    assert meta["id"] in listed.text
