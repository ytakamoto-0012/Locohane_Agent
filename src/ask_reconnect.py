"""ask系プロンプト（approve_plan/AskUserQuestion/ask_user_choice の
Ask*Message）を、同じセッションの WebSocket 再接続後も出し直す処理。src/ui が使う。

背景（2026-10-16 ユーザー報告: 質問のボタン・入力欄をしばらく放置すると
消え、会話履歴を開き直すと表示される）:
Ask*Message.send() は `sio.call("ask", ..., to=<その時点のsid>)` で送り、
そのsidからの確認応答を待つ。ブラウザがスリープ・バックグラウンドでの間引き・
ネットワーク瞬断等で ping_timeout を超えると Socket.IO は同じ
sessionId のまま自動で繋ぎ直す（src/ui/socket.py の connect。
sid だけが新しくなる）。1回送って待つだけだと、このとき:

- connection_successful が無条件に clear_ask を送るため、フロントの
  askUser 状態（ボタン・入力欄）が消える。
- サーバー側の sio.call は切断済みの古い sid 宛のまま待ち続けるため、
  新しいソケットへは二度と ask が届かない（無期限待ちの設定では永久に）。

スレッド切り替え（フルページリロード）で別セッションになる場合は
src/ask_relay.py の引き継ぎ（on_chat_resume 経由）が拾うが、同じセッションの
再接続は on_chat_resume を通らないため対象外だった。会話履歴を開き直すと
表示されるのは、再読み込みで別セッションになりそちらの経路に乗るため。

対策として、ask() は「確認応答」と「そのセッションの再接続通知」の
早い方で待つ。
再接続が先なら、同じ step・spec のまま新しい sid へ ask を送り直す
（フロントの ask ハンドラはメッセージを step id で upsert するため、
質問メッセージは重複しない）。ask が切断中に送られていた場合に備え、
ボタン（action）・フォーム（カスタム要素）も送り直す。
再接続の通知は src/ui/socket.py の connection_successful が、clear_ask の
送信より後に notify_reconnected() を呼んで行う
（先に送り直すと直後の clear_ask で消されるため）。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import weakref
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)

# session.id -> そのセッションの次の再接続で set される Event。
# 待機中の ask だけが強参照を持つので、待つ者がいなくなれば自動で消える。
_reconnect_events: "weakref.WeakValueDictionary[str, asyncio.Event]" = weakref.WeakValueDictionary()

# 送信済みで、まだ回答待ちの可能性があるボタン（action.id -> action dict）と
# カスタム要素（element.id -> element dict）。再接続時の送り直し用。
# ask が終わったら ask() の finally で消す。
_sent_actions: dict[str, dict] = {}
_sent_custom_elements: dict[str, dict] = {}

# 答えを受け取ったときに、そのセッションのログインがもう使えない（ダッシュボードでユーザーを削除した・
# パスワードを変えた）かを調べる関数（app.py が set_revoked_check() で渡す）。True なら答えを捨てて「答えなし」にする。
# ask の答えは既存の WebSocket の確認応答で届き、on_message・HTTP ルートの確認を通らないため。
_revoked_check: Callable[[Any], bool] | None = None


def notify_reconnected(session) -> None:
    """session が再接続した（connection_successful を受けた）ことを、
    そのセッションで回答待ちの ask へ知らせる。待機中の ask が無ければ何もしない。
    """
    event = _reconnect_events.pop(session.id, None)
    if event is not None:
        event.set()


def _reconnect_event(session_id: str) -> asyncio.Event:
    event = _reconnect_events.get(session_id)
    if event is None:
        event = asyncio.Event()
        _reconnect_events[session_id] = event
    return event


async def _resend_ask_assets(session, spec: dict) -> None:
    """ask が参照するボタン・カスタム要素を新しいソケットへ送り直す。
    action はフロントで追記されるだけなので、先に remove_action して重複させない。
    """
    if spec.get("type") == "action":
        for key in spec.get("keys") or []:
            action = _sent_actions.get(key)
            if action is not None:
                await session.emit("remove_action", action)
                await session.emit("action", action)
    elif spec.get("type") == "element":
        element = _sent_custom_elements.get(spec.get("element_id") or "")
        if element is not None:
            await session.emit("element", element)


def _answer_revoked(session) -> bool:
    if _revoked_check is None:
        return False
    try:
        return bool(_revoked_check(session))
    except Exception:  # noqa: BLE001 - 確認の失敗で答えを失わせない（ログイン自体は接続時にも確かめている）
        logger.warning("Could not check whether the sign-in is still valid", exc_info=True)
        return False


def track_action(action: dict) -> None:
    """画面へ送ったボタンを、再接続時に送り直せるよう覚えておく。"""
    _sent_actions[action["id"]] = action


def untrack_action(action_id: str) -> None:
    _sent_actions.pop(action_id, None)


def track_element(element: dict) -> None:
    """画面へ送ったフォーム（カスタム要素）を、再接続時に送り直せるよう覚えておく。"""
    if element.get("type") == "custom" and element.get("id"):
        _sent_custom_elements[element["id"]] = element


def set_revoked_check(check: Callable[[Any], bool]) -> None:
    """セッションを受け取り、そのログインがもう使えなければ True を返す関数を登録する。

    使えなくなったログインからの答えは捨てる（答えなし = 時間切れと同じ扱い）。
    """
    global _revoked_check
    _revoked_check = check


async def ask(session, data: dict, timeout: float) -> Any:
    """session.emit_call("ask", ...) を、再接続のたびに新しい sid へ送り直しながら待つ。

    timeout は再接続をまたいだ通算で扱い、超えたら sio.call と同じ
    socketio.exceptions.TimeoutError を送出する（呼び出し元の扱いを変えないため）。
    """
    from socketio.exceptions import TimeoutError as SocketIOTimeoutError

    spec = data.get("spec") or {}
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    resend = False
    try:
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise SocketIOTimeoutError()
            reconnected = _reconnect_event(session.id)
            if resend:
                await _resend_ask_assets(session, spec)
            call_task = asyncio.ensure_future(session.emit_call("ask", data, remaining))
            wait_task = asyncio.ensure_future(reconnected.wait())
            try:
                await asyncio.wait({call_task, wait_task}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                wait_task.cancel()
                if not call_task.done():
                    call_task.cancel()
                    with contextlib.suppress(BaseException):
                        await call_task
            if not call_task.cancelled():
                result = call_task.result()
                if result is not None and _answer_revoked(session):
                    logger.info("Ignored an answer from a session whose sign-in is no longer valid [session_id=%s]", session.id)
                    return None
                return result
            logger.info("WebSocket reconnect: resending pending questions to the new connection [session_id=%s]", session.id)
            resend = True
    finally:
        for key in spec.get("keys") or []:
            _sent_actions.pop(key, None)
        _sent_custom_elements.pop(spec.get("element_id") or "", None)
