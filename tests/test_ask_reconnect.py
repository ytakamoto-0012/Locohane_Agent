"""同じセッションの WebSocket 再接続後に、回答待ちの ask が新しい接続へ
送り直されることの回帰テスト（src/ask_reconnect.py 参照）。

背景（2026-10-16 ユーザー報告）: 質問のボタン・入力欄をしばらく放置すると
消えていた。再接続で clear_ask を送る一方、サーバー側の
sio.call は切断済みの古い sid 宛のまま待ち続け、二度と ask を送らなかったため。
"""

import asyncio

import pytest
from socketio.exceptions import TimeoutError as SocketIOTimeoutError

from src import ask_reconnect


class _FakeSession:
    """restore 後に emit/emit_call が新しい sid 宛へ差し替わるのを模したセッション。"""

    def __init__(self, session_id: str = "s1"):
        self.id = session_id
        self.sid = "sid-1"
        self.calls: list[tuple[str, str]] = []
        self.emitted: list[tuple[str, str, dict]] = []
        self.answers: dict[str, asyncio.Future] = {}

    async def emit_call(self, event, data, timeout):
        sid = self.sid
        self.calls.append((sid, event))
        fut = asyncio.get_running_loop().create_future()
        self.answers[sid] = fut
        try:
            return await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            # 本物の sio.call と同じ例外へ変換する。
            raise SocketIOTimeoutError() from None

    async def emit(self, event, data):
        self.emitted.append((self.sid, event, data))


async def _wait_calls(session: _FakeSession, n: int) -> None:
    for _ in range(100):
        if len(session.calls) >= n:
            return
        await asyncio.sleep(0)
    raise AssertionError(f"emit_call が {n} 回呼ばれませんでした: {session.calls}")


@pytest.mark.asyncio
async def test_ask_is_resent_to_new_socket_after_reconnect():
    session = _FakeSession()
    action = {"id": "a1", "name": "choice_0", "forId": "step1", "label": "はい"}
    ask_reconnect._sent_actions["a1"] = action
    data = {"msg": {"id": "step1"}, "spec": {"type": "action", "step_id": "step1", "keys": ["a1"]}}

    task = asyncio.create_task(ask_reconnect.ask(session, data, 1000))
    await _wait_calls(session, 1)

    # 再接続（restore で sid が変わり、connection_successful の後に通知される）。
    session.sid = "sid-2"
    ask_reconnect.notify_reconnected(session)
    await _wait_calls(session, 2)

    assert session.calls == [("sid-1", "ask"), ("sid-2", "ask")]
    # ボタンは重複しないよう remove してから送り直す。
    assert [(sid, ev) for sid, ev, _ in session.emitted] == [("sid-2", "remove_action"), ("sid-2", "action")]

    session.answers["sid-2"].set_result({"name": "choice_0", "label": "はい"})
    assert await task == {"name": "choice_0", "label": "はい"}
    assert "a1" not in ask_reconnect._sent_actions


@pytest.mark.asyncio
async def test_custom_element_is_resent_after_reconnect():
    session = _FakeSession()
    element = {"id": "e1", "type": "custom", "name": "MultiChoiceForm"}
    ask_reconnect._sent_custom_elements["e1"] = element
    data = {"msg": {"id": "step1"}, "spec": {"type": "element", "step_id": "step1", "element_id": "e1"}}

    task = asyncio.create_task(ask_reconnect.ask(session, data, 1000))
    await _wait_calls(session, 1)
    session.sid = "sid-2"
    ask_reconnect.notify_reconnected(session)
    await _wait_calls(session, 2)

    assert session.emitted == [("sid-2", "element", element)]
    session.answers["sid-2"].set_result({"submitted": True, "values": []})
    assert await task == {"submitted": True, "values": []}
    assert "e1" not in ask_reconnect._sent_custom_elements


@pytest.mark.asyncio
async def test_answer_without_reconnect_is_returned_as_is():
    session = _FakeSession()
    data = {"msg": {"id": "step1"}, "spec": {"type": "text", "step_id": "step1"}}

    task = asyncio.create_task(ask_reconnect.ask(session, data, 1000))
    await _wait_calls(session, 1)
    session.answers["sid-1"].set_result({"output": "回答"})

    assert await task == {"output": "回答"}
    assert session.calls == [("sid-1", "ask")]
    assert session.emitted == []


@pytest.mark.asyncio
async def test_reconnect_of_other_session_does_not_resend():
    session = _FakeSession("s1")
    other = _FakeSession("s2")
    data = {"msg": {"id": "step1"}, "spec": {"type": "text", "step_id": "step1"}}

    task = asyncio.create_task(ask_reconnect.ask(session, data, 1000))
    await _wait_calls(session, 1)
    ask_reconnect.notify_reconnected(other)
    await asyncio.sleep(0.01)

    assert session.calls == [("sid-1", "ask")]
    session.answers["sid-1"].set_result({"output": "回答"})
    assert await task == {"output": "回答"}


@pytest.mark.asyncio
async def test_timeout_spans_reconnects():
    session = _FakeSession()
    data = {"msg": {"id": "step1"}, "spec": {"type": "text", "step_id": "step1"}}

    task = asyncio.create_task(ask_reconnect.ask(session, data, 0.2))
    await _wait_calls(session, 1)
    session.sid = "sid-2"
    ask_reconnect.notify_reconnected(session)

    with pytest.raises(SocketIOTimeoutError):
        await asyncio.wait_for(task, 2)


@pytest.mark.asyncio
async def test_cancel_cancels_pending_call():
    session = _FakeSession()
    data = {"msg": {"id": "step1"}, "spec": {"type": "text", "step_id": "step1"}}

    task = asyncio.create_task(ask_reconnect.ask(session, data, 1000))
    await _wait_calls(session, 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert session.answers["sid-1"].cancelled()


@pytest.mark.asyncio
async def test_sent_buttons_and_forms_are_tracked_until_removed(monkeypatch):
    """画面へ送ったボタンとフォームが、再接続時の送り直しの対象になる。"""
    from src.ui import Action
    from src.ui.context import Context, context_var

    session = _FakeSession()
    token = context_var.set(Context(session))
    try:
        action = Action(name="choice_0", payload={}, id="tracked")
        await action.send(for_id="step1")
        assert ask_reconnect._sent_actions["tracked"]["forId"] == "step1"
        await action.remove()
        assert "tracked" not in ask_reconnect._sent_actions

        emitter = Context(session).emitter
        await emitter.send_element({"id": "form1", "type": "custom"})
        await emitter.send_element({"id": "image1", "type": "image"})
        assert "form1" in ask_reconnect._sent_custom_elements and "image1" not in ask_reconnect._sent_custom_elements
    finally:
        ask_reconnect._sent_custom_elements.pop("form1", None)
        context_var.reset(token)


@pytest.mark.asyncio
async def test_answer_from_a_revoked_sign_in_is_ignored(monkeypatch):
    """ダッシュボードで削除・パスワード変更したユーザーの開いたままのタブからの答えは捨てる（答えなし）。"""
    revoked = {"value": False}
    monkeypatch.setattr(ask_reconnect, "_revoked_check", lambda session: revoked["value"])
    data = {"msg": {"id": "step1"}, "spec": {"type": "text", "step_id": "step1"}}

    session = _FakeSession()
    task = asyncio.create_task(ask_reconnect.ask(session, data, 1000))
    await _wait_calls(session, 1)
    session.answers["sid-1"].set_result({"output": "ok"})
    assert await task == {"output": "ok"}

    revoked["value"] = True
    session = _FakeSession("s2")
    task = asyncio.create_task(ask_reconnect.ask(session, data, 1000))
    await _wait_calls(session, 1)
    session.answers["sid-1"].set_result({"output": "approve"})
    assert await task is None


@pytest.mark.asyncio
async def test_a_failing_revoked_check_keeps_the_answer(monkeypatch):
    def broken(session):
        raise RuntimeError("boom")

    monkeypatch.setattr(ask_reconnect, "_revoked_check", broken)
    session = _FakeSession()
    task = asyncio.create_task(ask_reconnect.ask(session, {"spec": {"type": "text"}}, 1000))
    await _wait_calls(session, 1)
    session.answers["sid-1"].set_result("ok")
    assert await task == "ok"
