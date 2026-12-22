"""UIボタン（作業フォルダ選択・Plan Modeバッジ）を押しただけでは会話を作らず、
その後の最初の発言で会話に名前が付くことの回帰テスト。

背景（2026-08-19 ユーザー報告）: ボタンを押した時点を「最初の発言」とみなすと、
一度もチャットしていないのに "pick_work_dir" という名前の会話が左サイドバーに現れる。
"""

import asyncio
import uuid

import httpx
import pytest

from src import thread_store
from src.ui import data, server
from src.ui.context import init_ws_context
from src.ui.session import WebsocketSession, ws_sessions_id, ws_sessions_sid


@pytest.mark.asyncio
async def test_button_click_does_not_start_a_thread_and_first_message_names_it(tmp_path, monkeypatch) -> None:
    conn = await thread_store.init_db(tmp_path / "chat_threads.sqlite")
    layer = thread_store.ChatThreadDataLayer(conn, tmp_path / "elements")
    monkeypatch.setattr(data, "_data_layer", layer)
    monkeypatch.setattr(data, "_data_layer_initialized", True)
    monkeypatch.setattr(server.config.code, "password_auth_callback", None)
    emitted: list[str] = []

    async def emit(event, _data):
        emitted.append(event)

    async def clicked(action):
        return {"clicked": action.payload["n"]}

    monkeypatch.setitem(server.config.code.action_callbacks, "pick_work_dir", clicked)
    session = WebsocketSession(id=str(uuid.uuid4()), socket_id=str(uuid.uuid4()), emit=emit, emit_call=emit, thread_id="t1")
    try:
        transport = httpx.ASGITransport(app=server.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            action = {"name": "pick_work_dir", "payload": {"n": 1}}
            res = await client.post("/project/action", json={"sessionId": session.id, "action": action})
        assert res.json() == {"success": True, "response": {"clicked": 1}}
        assert session.has_first_interaction is False and emitted == []
        assert await thread_store.get_thread_detail(conn, "t1") is None

        message = {
            "id": str(uuid.uuid4()),
            "threadId": "t1",
            "name": "あなた",
            "type": "user_message",
            "output": "annual_schedule.xlsx を作って",
            "createdAt": "2026-08-19T00:00:00",
            "metadata": {},
        }
        await init_ws_context(session).emitter.process_message({"message": message, "fileReferences": None})
        for _ in range(100):  # 保存は裏で進む
            detail = await thread_store.get_thread_detail(conn, "t1")
            if detail and detail["name"]:
                break
            await asyncio.sleep(0.02)
        assert detail["name"] == "annual_schedule.xlsx を作って"
        assert session.has_first_interaction is True and "first_interaction" in emitted
    finally:
        ws_sessions_id.pop(session.id, None)
        ws_sessions_sid.pop(session.socket_id, None)
        await conn.close()
