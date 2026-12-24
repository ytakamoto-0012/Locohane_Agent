"""チャット画面とのやり取り（src/ui/）のテスト。"""

from __future__ import annotations

import asyncio
import importlib
import re
import types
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


@pytest.fixture
def connected(monkeypatch):
    """ログイン無しで接続し、sio が送った (イベント名, 宛先) を記録する。"""
    sent: list[tuple[str, str]] = []

    async def emit(event, _data, to):
        sent.append((event, to))

    monkeypatch.setattr(socket.sio, "emit", emit)
    monkeypatch.setattr(socket, "require_login", lambda: False)
    monkeypatch.setattr(socket, "get_data_layer", lambda: None)
    for name in ("on_connected", "on_chat_start", "on_chat_resume"):
        monkeypatch.setattr(socket.config.code, name, None)
    session_id = str(uuid.uuid4())

    async def connect(sid, **auth):
        await socket.connect(sid, {}, {"sessionId": session_id, **auth})
        return session.ws_sessions_id[session_id]

    connect.sent = sent
    yield connect
    session.ws_sessions_id.pop(session_id, None)
    for sid in ("sid-1", "sid-2"):
        session.ws_sessions_sid.pop(sid, None)


@pytest.mark.parametrize("thread_id", ["..", "../x", "a/b", "C:"])
def test_unsafe_thread_ids_are_reported_as_not_found_and_never_used(connected, monkeypatch, thread_id):
    # 会話の ID は画像などの置き場のフォルダ名になる
    async def resume(_thread):
        raise AssertionError("must not resume")

    monkeypatch.setattr(socket.config.code, "on_chat_resume", resume)

    async def run():
        made = await connected("sid-1", threadId=thread_id)
        assert made.thread_id != thread_id
        await socket.connection_successful("sid-1")
        assert made.thread_id != thread_id and made.thread_id_to_resume is None

    asyncio.run(run())
    assert "resume_thread_error" in [event for event, _ in connected.sent]


def test_a_thread_that_cannot_be_opened_is_not_reused_for_the_new_chat(connected, monkeypatch):
    class Layer:
        async def get_thread(self, thread_id):
            return {"id": thread_id, "userIdentifier": "someone-else", "metadata": {}}

    async def resume(_thread):
        raise AssertionError("must not resume")

    monkeypatch.setattr(socket, "get_data_layer", lambda: Layer())
    monkeypatch.setattr(socket.config.code, "on_chat_resume", resume)

    async def run():
        made = await connected("sid-1", threadId="someones-thread")
        await socket.connection_successful("sid-1")
        assert made.thread_id != "someones-thread" and not made.has_first_interaction

    asyncio.run(run())


def test_events_after_a_mid_turn_reconnect_go_to_the_new_connection(connected):
    """app.py は生成中だけ session.emit を包み、終わると元に戻す。元の emit も新しい接続へ送ること。"""

    async def run():
        made = await connected("sid-1")
        original = made.emit
        made.emit = lambda event, data: original(event, data)
        await connected("sid-2")
        await made.emit("during", {})
        made.emit = original
        await made.emit("after", {})

    asyncio.run(run())
    assert connected.sent == [("during", "sid-2"), ("after", "sid-2")]


def test_reconnecting_after_a_new_sign_in_uses_the_new_token(connected, monkeypatch):
    user = types.SimpleNamespace(identifier="user_a")
    tokens = iter(["old", "new"])

    async def authenticate(_environ):
        return user, next(tokens)

    monkeypatch.setattr(socket, "require_login", lambda: True)
    monkeypatch.setattr(socket, "_authenticate", authenticate)

    async def run():
        await connected("sid-1")
        assert (await connected("sid-2")).token == "new"

    asyncio.run(run())


def test_reconnecting_mid_turn_does_not_open_the_thread_again(connected, monkeypatch):
    # on_chat_resume は計画・作業フォルダなど、動いているターンが使っている値を作り直す
    resumed: list[str] = []

    class Layer:
        async def get_thread(self, thread_id):
            return {"id": thread_id, "userIdentifier": "anonymous", "metadata": {}, "steps": []}

    async def resume(thread):
        resumed.append(thread["id"])

    monkeypatch.setattr(socket, "get_data_layer", lambda: Layer())
    monkeypatch.setattr(socket.config.code, "on_chat_resume", resume)

    async def run():
        made = await connected("sid-1", threadId="t1")
        await socket.connection_successful("sid-1")
        made.has_first_interaction = True
        made.current_task = asyncio.create_task(asyncio.sleep(60))
        connected.sent.clear()
        await connected("sid-2")
        await socket.connection_successful("sid-2")
        made.current_task.cancel()

    asyncio.run(run())
    assert resumed == ["t1"]
    assert "resume_thread" in [event for event, _ in connected.sent]


def test_a_second_message_does_not_end_the_turn_that_is_still_running(connected, monkeypatch):
    async def run():
        made = await connected("sid-1")
        first = asyncio.create_task(asyncio.sleep(60))
        made.current_task = first
        monkeypatch.setattr(socket.config.code, "on_message", None)
        for name in ("src.ui.message", "src.ui.step", "src.ui.emitter"):
            monkeypatch.setattr(importlib.import_module(name), "get_data_layer", lambda: None)
        await socket.message("sid-1", {"message": {"id": str(uuid.uuid4()), "type": "user_message", "name": "u", "output": "x"}})
        second = made.current_task
        await second
        assert made.current_task is first
        assert "task_end" not in [event for event, _ in connected.sent]
        first.cancel()

    asyncio.run(run())


def test_writes_for_the_same_step_run_in_the_order_they_were_made():
    done: list[str] = []

    async def write(name, seconds):
        await asyncio.sleep(seconds)
        done.append(name)
        if name == "create":
            raise RuntimeError("the next write still runs")

    async def run():
        common.spawn_in_order("s1", write("create", 0.05))
        other = common.spawn_in_order("s2", write("other", 0))
        last = common.spawn_in_order("s1", write("delete", 0))
        await asyncio.wait([other, last])

    asyncio.run(run())
    assert done == ["other", "create", "delete"]
    assert not common._last_write


def test_the_upload_limit_is_told_to_the_screen_and_enforced(monkeypatch):
    """上限を超える添付は画面が送る前に断れるよう上限を渡し、送られてきてもサーバーが断る。"""
    from fastapi import HTTPException

    from src.ui import server

    monkeypatch.setattr(server, "get_data_layer", lambda: None)
    monkeypatch.setattr(server.config.upload, "max_size_mb", 1)
    assert asyncio.run(server.project_settings(None))["maxUploadMb"] == 1

    limit = 1024 * 1024
    server._check_upload(types.SimpleNamespace(size=limit, filename="a.gz", content_type="application/gzip"))
    with pytest.raises(HTTPException, match="File size too large"):
        server._check_upload(types.SimpleNamespace(size=limit + 1, filename="a.gz", content_type="application/gzip"))


async def _run_ask(emitter, monkeypatch, answer):
    """質問を 1 つ出し、画面へ送ったイベントの名前を返す。answer は画面からの返事。"""
    sent: list[str] = []

    async def emit(event, *_args):
        sent.append(event)

    monkeypatch.setattr(emitter.session, "emit", emit)
    monkeypatch.setattr(emitter.session, "emit_call", answer)
    spec = types.SimpleNamespace(type="action", timeout=5, to_dict=lambda: {}, step_id="q")
    task = asyncio.create_task(emitter.send_ask_user({"id": "q"}, spec))
    await asyncio.sleep(0.05)
    return task, sent


def test_a_withdrawn_question_leaves_the_screen(ui_session, monkeypatch):
    async def never(*_args):
        await asyncio.sleep(60)

    async def run():
        emitter = init_ws_context(ui_session).emitter
        task, sent = await _run_ask(emitter, monkeypatch, never)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return sent

    sent = asyncio.run(run())
    assert "clear_ask" in sent
    # この画面のターンは動いていない。「処理中」に戻すと、解く処理が無い
    assert "task_start" not in sent


def test_stop_reaches_every_overlapping_turn(ui_session):
    async def run():
        first, second, third = (asyncio.create_task(asyncio.sleep(60)) for _ in range(3))
        for task in (first, second, third):
            ui_session.begin_turn(task)
        assert ui_session.current_task is third
        assert ui_session.end_turn(third) and ui_session.current_task is second
        assert ui_session.end_turn(first) and ui_session.current_task is second
        assert not ui_session.end_turn(second)
        for task in (first, second, third):
            task.cancel()

    asyncio.run(run())


def test_the_end_hook_runs_only_when_the_session_is_removed(connected, monkeypatch):
    ended: list[str] = []

    async def on_end():
        ended.append("end")

    monkeypatch.setattr(socket.config.code, "on_chat_end", on_end)
    monkeypatch.setattr(socket, "_delete_later", lambda _sid: asyncio.sleep(0))

    async def run():
        made = await connected("sid-1")
        await socket.disconnect("sid-1")
        assert ended == [] and session.ws_sessions_id[made.id] is made
        await connected("sid-2")
        await socket.clear_session("sid-2")
        await socket.disconnect("sid-2")
        assert ended == ["end"] and made.id not in session.ws_sessions_id

    asyncio.run(run())


def test_someone_elses_thread_looks_like_a_missing_one(connected, monkeypatch):
    class Layer:
        async def get_thread_author(self, thread_id):
            if thread_id == "missing":
                raise ValueError("not found")
            return "user_b" if thread_id == "theirs" else "user_a"

    async def authenticate(_environ):
        return types.SimpleNamespace(identifier="user_a"), "token"

    monkeypatch.setattr(socket, "require_login", lambda: True)
    monkeypatch.setattr(socket, "_authenticate", authenticate)
    monkeypatch.setattr(socket, "get_data_layer", lambda: Layer())

    async def run():
        user = types.SimpleNamespace(identifier="user_a")
        assert await socket._is_someone_elses_thread("theirs", user)
        assert not await socket._is_someone_elses_thread("mine", user)
        assert not await socket._is_someone_elses_thread("missing", user)
        made = await connected("sid-1", threadId="theirs")
        assert made.thread_id != "theirs"

    asyncio.run(run())


def test_removing_an_element_waits_for_its_save(ui_session, monkeypatch):
    done: list[str] = []

    class Layer:
        async def create_element(self, _element):
            await asyncio.sleep(0.05)
            done.append("create")

        async def delete_element(self, _id, _thread_id=None):
            done.append("delete")

    module = importlib.import_module("src.ui.element")
    monkeypatch.setattr(module, "get_data_layer", lambda: Layer())

    async def run():
        init_ws_context(ui_session)
        element = module.CustomElement(name="X", props={})
        await element.send(for_id="m")
        await element.remove()

    asyncio.run(run())
    assert done == ["create", "delete"]
