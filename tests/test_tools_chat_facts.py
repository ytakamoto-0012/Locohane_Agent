"""利用者が書いたことを調べる _chat_facts と、thread_store.get_user_texts のテスト。"""

import pytest

from src import thread_store
from src.tools import _chat_facts


def test_numbers_in() -> None:
    assert _chat_facts.numbers_in(["幅４０mm、奥行3.8cm", "合計 1,234 個で 40"]) == ["40", "3.8", "1234"]


@pytest.mark.asyncio
async def test_user_env(monkeypatch) -> None:
    given: dict = {}
    monkeypatch.setattr(_chat_facts.cl, "user_session", given)
    monkeypatch.setattr("src.ui.data.get_data_layer", lambda: None)
    assert await _chat_facts.user_env() == {}  # 調べられないときは渡さない（スクリプトは確かめずに進む）
    given[_chat_facts.USER_TEXTS_KEY] = ["モデルを作って"]
    assert await _chat_facts.user_env() == {"AGENT_USER_NUMBERS": "", "AGENT_USER_TEXT": "モデルを作って"}


@pytest.mark.asyncio
async def test_get_user_texts(tmp_path) -> None:
    conn = await thread_store.init_db(tmp_path / "t.sqlite")
    try:
        await thread_store.upsert_thread_stub(conn, "t1", "u")
        for i, (kind, text) in enumerate([("user_message", "作って"), ("assistant_message", "幅40で作ります"), ("user_message", "幅は33")]):
            await thread_store.upsert_step_row(
                conn, {"id": f"s{i}", "threadId": "t1", "type": kind, "output": text, "createdAt": f"2020-01-01T00:00:0{i}Z"}
            )
        await thread_store.add_viewer_ai_log(conn, "t1", {"kind": "user", "text": "高さを20に"})
        await thread_store.add_viewer_ai_log(conn, "t1", {"kind": "user", "text": "任せた指示 99", "from": "agent"})
        assert await thread_store.get_user_texts(conn, "t1") == ["作って", "幅は33", "高さを20に"]
    finally:
        await conn.close()
