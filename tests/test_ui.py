"""チャット画面とのやり取り（src/ui/）のテスト。"""

from __future__ import annotations

import asyncio
import importlib
import re
import uuid
from pathlib import Path

import pytest
from socketio.exceptions import ConnectionRefusedError

from src.ui import common, session, socket
from src.ui.context import init_ws_context
from src.ui.message import Message
from src.ui.step import Step


@pytest.fixture
def ui_session(tmp_path, monkeypatch):
    monkeypatch.setattr(session._config, "FILES_DIRECTORY", tmp_path / "files")

    async def emit(*_args):
        return None

    made = session.WebsocketSession(id=str(uuid.uuid4()), socket_id=str(uuid.uuid4()), emit=emit, emit_call=emit)
    yield made
    session.ws_sessions_id.pop(made.id, None)
    session.ws_sessions_sid.pop(made.socket_id, None)


@pytest.mark.parametrize("session_id", ["", "..", "../x", "a/b", "a\\b", "C:", "a" * 65, None, {"a": 1}])
def test_connect_refuses_session_ids_that_are_not_plain_names(session_id):
    # ID はファイル置き場のフォルダ名になり、終了時にそのフォルダを消す
    with pytest.raises(ConnectionRefusedError):
        asyncio.run(socket.connect("sid", {}, {"sessionId": session_id}))
    assert "sid" not in session.ws_sessions_sid


@pytest.mark.parametrize(("raw", "expected"), [('{"LOCOHANE_LANG": "en"}', {"LOCOHANE_LANG": "en"}), ("{", {}), ("[1]", {}), (None, {})])
def test_connect_keeps_the_values_sent_by_the_screen(monkeypatch, raw, expected):
    monkeypatch.setattr(socket, "require_login", lambda: False)
    made = str(uuid.uuid4())
    try:
        assert asyncio.run(socket.connect("sid-env", {}, {"sessionId": made, "userEnv": raw}))
        assert session.ws_sessions_id[made].user_env == expected
    finally:
        session.ws_sessions_id.pop(made, None)
        session.ws_sessions_sid.pop("sid-env", None)


def test_deleting_a_session_removes_only_its_own_files(ui_session):
    other = ui_session.files_dir.parent / "other"
    other.mkdir(parents=True)

    async def run():
        saved = await ui_session.persist_file(name="empty.txt", mime="text/plain", content=b"")
        assert ui_session.files[saved["id"]]["path"].is_file()
        await ui_session.delete()

    asyncio.run(run())
    assert not ui_session.files_dir.exists() and other.is_dir()
    assert ui_session.id not in session.ws_sessions_id


def test_message_from_background_work_is_not_put_under_a_finished_step(ui_session, monkeypatch):
    # 先に app.py を読み込んだテストがあると、会話の保存先が登録されている
    for name in ("src.ui.message", "src.ui.step"):
        monkeypatch.setattr(importlib.import_module(name), "get_data_layer", lambda: None)

    async def run():
        init_ws_context(ui_session)
        finished = asyncio.Event()

        async def background():
            inside = Message(content="during")
            await finished.wait()
            return inside, Message(content="after")

        async with Step(name="run", type="run") as step:
            task = asyncio.create_task(background())
            await asyncio.sleep(0)
        finished.set()
        inside, after = await task
        assert inside.parent_id == step.id
        assert after.parent_id is None

    asyncio.run(run())


def test_utc_now_always_increases():
    values = [common.utc_now() for _ in range(2000)]
    assert values == sorted(set(values))


def test_reconnecting_mid_turn_restores_the_screen(ui_session, monkeypatch):
    """応答の途中で繋ぎ直したら、処理中の表示・保存済みの会話・回答待ちの質問を画面へ戻す。"""
    events: list[str] = []

    async def emit(event, _data):
        events.append(event)

    class Layer:
        async def get_thread(self, thread_id):
            return {"id": thread_id, "steps": []}

    async def connected():
        events.append("on_connected")

    ui_session.emit = emit
    ui_session.has_first_interaction = ui_session.chat_started = True
    monkeypatch.setattr(socket, "get_data_layer", lambda: Layer())
    monkeypatch.setattr(socket.config.code, "on_connected", connected)
    monkeypatch.setattr(socket.config.code, "on_chat_resume", None)
    monkeypatch.setattr(socket.ask_reconnect, "notify_reconnected", lambda session: events.append("ask"))

    async def run():
        ui_session.current_task = asyncio.create_task(asyncio.sleep(60))
        ui_session.restore(new_socket_id="sid-reconnected")
        await socket.connection_successful("sid-reconnected")
        ui_session.current_task.cancel()

    try:
        asyncio.run(run())
    finally:
        session.ws_sessions_sid.pop("sid-reconnected", None)
    assert events == ["task_end", "clear_ask", "clear_call_fn", "task_start", "resume_thread", "on_connected", "ask"]


def test_resume_uses_the_shared_user_when_login_is_off(ui_session, monkeypatch):
    class Layer:
        async def get_thread(self, thread_id):
            return {"id": thread_id, "userIdentifier": "anonymous", "metadata": {}}

    monkeypatch.setattr(socket, "get_data_layer", lambda: Layer())
    ui_session.thread_id_to_resume = "t1"
    monkeypatch.setattr(socket, "require_login", lambda: True)
    assert asyncio.run(socket.resume_thread(ui_session)) is None
    monkeypatch.setattr(socket, "require_login", lambda: False)
    assert asyncio.run(socket.resume_thread(ui_session))["id"] == "t1"


def test_the_app_no_longer_needs_chainlit():
    root = Path(__file__).resolve().parent.parent
    files = [root / "app.py", *(root / "evals").glob("*.py")]
    for folder in ("src", "admin", "mcp_server"):
        files += (root / folder).rglob("*.py")
    pattern = re.compile(r"^\s*(import|from) chainlit\b", re.M)
    assert [f.name for f in files if pattern.search(f.read_text(encoding="utf-8-sig"))] == []
