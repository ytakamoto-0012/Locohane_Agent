"""自前の UI 実装（src/ui/native/）と、実装の選択（[ui].backend）のテスト。"""

from __future__ import annotations

import asyncio
import importlib
import uuid

import pytest
from socketio.exceptions import ConnectionRefusedError

from src.config import resolve_ui_backend
from src.ui.native import common, session, socket
from src.ui.native.context import init_ws_context
from src.ui.native.message import Message
from src.ui.native.step import Step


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
    for name in ("src.ui.native.message", "src.ui.native.step"):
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


def test_ui_backend_setting(tmp_path, monkeypatch):
    monkeypatch.delenv("UI_BACKEND", raising=False)
    ini = tmp_path / "config.ini"
    ini.write_text("[ui]\n", encoding="utf-8")
    assert resolve_ui_backend(ini) == "native"
    ini.write_text("[ui]\nbackend = Chainlit\n", encoding="utf-8")
    assert resolve_ui_backend(ini) == "chainlit"
    monkeypatch.setenv("UI_BACKEND", "native")
    assert resolve_ui_backend(ini) == "native"
    monkeypatch.setenv("UI_BACKEND", "other")
    with pytest.raises(ValueError):
        resolve_ui_backend(ini)
