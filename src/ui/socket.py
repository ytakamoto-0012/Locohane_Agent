"""Socket.IO のイベント（接続・発言・停止・切断）。"""
# Chainlit 2.12.0（https://github.com/Chainlit/chainlit、Apache License 2.0）の一部を元に、Locohane 用に書き直したもの。

from __future__ import annotations

import asyncio
import json
import re
import uuid
from typing import Any
from urllib.parse import unquote

import socketio
from socketio.exceptions import ConnectionRefusedError
from starlette.requests import cookie_parser

from .. import ask_reconnect
from ..chat_log import ANONYMOUS_USERNAME
from .auth import SigninRevoked, get_current_user, get_token_from_cookies, require_login
from .common import logger, spawn
from .config import config
from .context import Context, init_ws_context
from .data import get_data_layer
from .message import ErrorMessage, Message
from .session import WebsocketSession, user_sessions
from .types import PersistedUser, ThreadDict, User

# 1 回に受け取るメッセージの上限。既定（1MB）では、3D ビューアの確定の答え（選択・色・元に戻す履歴・画面の画像を
# まとめて返す）で接続ごと切れる。履歴（最大 4,000,000 文字）＋画像（最大 4MB の base64）に余裕を持たせた値。
MAX_MESSAGE_BYTES = 32 * 1024 * 1024

# セッション ID・会話の ID として受け付ける形。どちらも画面が送ってくる値で、フォルダ名・ファイル名になる
_SAFE_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")

sio = socketio.AsyncServer(cors_allowed_origins=[], async_mode="asgi", max_http_buffer_size=MAX_MESSAGE_BYTES)


def _same_owner(session: WebsocketSession, user: User | PersistedUser | None) -> bool:
    if session.user is None or user is None:
        return session.user is user
    return session.user.identifier == user.identifier


async def resume_thread(session: WebsocketSession) -> ThreadDict | None:
    """開く会話を読み、セッションの値を戻す。無い・他人の会話なら None。"""
    data_layer = get_data_layer()
    if session.user is None and not require_login():
        # ログインを使わない設定では、全員の会話がこの利用者のもの
        session.user = User(identifier=ANONYMOUS_USERNAME)
    if data_layer is None or session.user is None or not session.thread_id_to_resume:
        return None
    thread = await data_layer.get_thread(thread_id=session.thread_id_to_resume)
    if not thread or thread.get("userIdentifier") != session.user.identifier:
        return None
    metadata = thread.get("metadata") or {}
    if isinstance(metadata, str):
        metadata = json.loads(metadata)
    user_sessions[session.id] = dict(metadata)
    session.chat_settings = metadata.get("chat_settings") or session.chat_settings
    return thread


def _user_env(raw: Any) -> dict[str, Any]:
    """画面が接続時に送る値（JSON。表示言語など）。壊れていれば空にする。"""
    try:
        env = json.loads(raw) if isinstance(raw, str) and raw else {}
    except ValueError:
        env = {}
    return env if isinstance(env, dict) else {}


async def _authenticate(environ: dict[str, Any], thread_id: str | None) -> tuple[User | PersistedUser, str]:
    """接続してきた利用者を確かめる。使えないログイン・他人の会話なら接続を断る。"""
    user, token = None, None
    try:
        token = get_token_from_cookies(cookie_parser(environ.get("HTTP_COOKIE") or ""))
        user = await get_current_user(token=token) if token else None
    except SigninRevoked:
        # 開いたままのタブは断られても繋ぎ直し続ける。想定どおりの拒否なので ERROR にしない
        logger.info("Refused a WebSocket connection whose sign-in is no longer valid (deleted user or changed password).")
        raise ConnectionRefusedError("authentication failed") from None
    except Exception as exc:  # noqa: BLE001 - 理由に関わらず接続を断る
        logger.exception("Exception authenticating connection: %s", exc)
    if user is None or token is None:
        logger.error("Authentication failed in websocket connect.")
        raise ConnectionRefusedError("authentication failed")
    if thread_id and (data_layer := get_data_layer()):
        thread = await data_layer.get_thread(thread_id)
        if thread and thread["userIdentifier"] != user.identifier:
            logger.error("Authorization for the thread failed.")
            raise ConnectionRefusedError("authorization failed")
    return user, token


@sio.on("connect")
async def connect(sid: str, environ: dict[str, Any], auth: dict[str, Any] | None = None) -> bool:
    # セッション ID は画面が決める値で、ファイル置き場のフォルダ名になる。".." 等で外のフォルダを指させない
    session_id = str(auth.get("sessionId") or "") if isinstance(auth, dict) else ""
    if not _SAFE_ID.fullmatch(session_id):
        raise ConnectionRefusedError("sessionId is missing or invalid")
    thread_id = str(auth.get("threadId") or "") or None
    user, token = await _authenticate(environ, thread_id) if require_login() else (None, None)

    if session := WebsocketSession.get_by_id(session_id):
        if require_login() and not _same_owner(session, user):
            logger.error("Authorization for the session failed.")
            raise ConnectionRefusedError("authorization failed")
        logger.info(
            "WebSocket reconnect: sid=%s thread_id=%s turn_in_progress=%s", sid, session.thread_id, _turn_in_progress(session)
        )
        session.restore(new_socket_id=sid)
        session.environ = environ
        # ログインし直した（パスワードの変更後など）ときに、前のログインのまま発言を断らないよう入れ替える
        session.user, session.token = user or session.user, token or session.token
        return True

    # 宛先は送るたびに引く。生成中は app.py が session.emit を包んでいて、終わると元に戻す。接続ごとの宛先を
    # 持たせると、生成中に繋ぎ直したとき、終わった後の送信がすべて切れた接続へ行ってしまう
    def emit(event: str, data: Any):
        return sio.emit(event, data, to=session.socket_id)

    def emit_call(event: str, data: Any, timeout: int | None):
        return sio.call(event, data, timeout=timeout, to=session.socket_id)

    logger.info("WebSocket connected: sid=%s session_id=%s", sid, session_id)
    chat_profile = auth.get("chatProfile")
    session = WebsocketSession(
        id=session_id,
        socket_id=sid,
        emit=emit,
        emit_call=emit_call,
        user_env=_user_env(auth.get("userEnv")),
        client_type=auth.get("clientType") or "webapp",
        environ=environ,
        thread_id=thread_id if thread_id and _SAFE_ID.fullmatch(thread_id) else None,
        user=user,
        token=token,
        chat_profile=unquote(chat_profile) if chat_profile else None,
    )
    # 形の合わない ID も「見つからない会話」として画面に知らせる。セッションの会話の ID には使わない
    session.thread_id_to_resume = thread_id
    return True


def _turn_in_progress(session: WebsocketSession) -> bool:
    return session.current_task is not None and not session.current_task.done()


def _start_chat(session: WebsocketSession) -> None:
    if config.code.on_chat_start and not session.chat_started:
        session.chat_started = True
        session.current_task = spawn(config.code.on_chat_start())


@sio.on("connection_successful")
async def connection_successful(sid: str) -> None:
    """接続した画面の準備ができた。新しい会話を始めるか、会話を再開し、切れていた間の表示を追いつかせる。"""
    context = init_ws_context(sid)
    session, emitter = context.session, context.emitter
    resumed = await _open_chat(context)

    # _open_chat は「処理中」を解くので、応答の途中で繋ぎ直したときは戻す（送信ボタンが出てしまうため）
    if _turn_in_progress(session):
        await emitter.task_start()
    # イベントは送りっぱなしで、切れていた間のものは届いていない。更新（update_message）だけを送り直しても、
    # 切れている間に作られた Step は画面に無いままなので、保存済みの会話を丸ごと送る
    if session.restored and not resumed and (data_layer := get_data_layer()):
        if thread := await data_layer.get_thread(thread_id=session.thread_id):
            logger.info("WebSocket reconnect: sent a full resync (resume_thread) for the session thread_id=%s", session.thread_id)
            await emitter.resume_thread(thread)
    if config.code.on_connected:
        await config.code.on_connected()
    # clear_ask・resume_thread で消えた回答待ちの質問を出し直させるので、最後に呼ぶ
    ask_reconnect.notify_reconnected(session)


async def _open_chat(context: Context) -> bool:
    """会話を始める・再開する。保存済みの会話を画面へ送ったら True。"""
    session, emitter = context.session, context.emitter
    await emitter.task_end()
    await emitter.clear("clear_ask")
    await emitter.clear("clear_call_fn")

    if session.restored and session.has_first_interaction and _turn_in_progress(session):
        # 生成中に開き直すと、そのターンが使っているセッションの値（計画・作業フォルダ・途中の Step）が消える
        return False
    if session.restored and not session.has_first_interaction and not session.thread_id_to_resume:
        _start_chat(session)
        return False

    if session.thread_id_to_resume and config.code.on_chat_resume:
        thread = await resume_thread(session)
        if thread:
            session.has_first_interaction = True
            await emitter.emit("first_interaction", {"interaction": "resume", "thread_id": thread.get("id")})
            await config.code.on_chat_resume(thread)
            await emitter.resume_thread(thread)
            return True
        await emitter.send_resume_thread_error("Thread not found.")
        # 他人の会話や削除した会話の ID のまま、新しい会話を始めない
        session.thread_id, session.thread_id_to_resume = str(uuid.uuid4()), None
        session.has_first_interaction = False

    _start_chat(session)
    return False


@sio.on("clear_session")
async def clear_session(sid: str) -> None:
    """画面が会話を閉じる。続く切断で、セッションをすぐ消す。"""
    if session := WebsocketSession.get(sid):
        session.to_clear = True


async def _delete_later(sid: str) -> None:
    await asyncio.sleep(config.project.session_timeout)
    # 繋ぎ直していれば、この sid のセッションはもう無い
    if session := WebsocketSession.get(sid):
        await session.delete()


@sio.on("disconnect")
async def disconnect(sid: str) -> None:
    session = WebsocketSession.get(sid)
    if session is None:
        logger.info("WebSocket disconnected: sid=%s (unknown session)", sid)
        return
    logger.info(
        "WebSocket disconnected: sid=%s thread_id=%s turn_in_progress=%s", sid, session.thread_id, _turn_in_progress(session)
    )
    init_ws_context(session)
    if config.code.on_chat_end:
        await config.code.on_chat_end()
    if session.to_clear:
        await session.delete()
    else:
        spawn(_delete_later(sid))


@sio.on("stop")
async def stop(sid: str) -> None:
    if session := WebsocketSession.get(sid):
        init_ws_context(session)
        await Message(content="Task manually stopped.").send()
        if session.current_task:
            session.current_task.cancel()
        if config.code.on_stop:
            await config.code.on_stop()


async def process_message(
    session: WebsocketSession, payload: dict[str, Any], previous: asyncio.Task | None = None
) -> None:
    """発言を処理する。previous は、この発言が届いたときに動いていた処理。"""
    emitter = init_ws_context(session).emitter
    try:
        await emitter.task_start()
        message = await emitter.process_message(payload)
        if config.code.on_message:
            # 発言の保存・表示を先に始めさせる
            await asyncio.sleep(0.001)
            await config.code.on_message(message)
    except asyncio.CancelledError:
        pass
    except Exception as exc:
        logger.exception("Failed to process a message")
        await ErrorMessage(author="Error", content=str(exc) or type(exc).__name__).send()
    finally:
        if previous is not None and not previous.done():
            # 生成中に届いて断った発言など。前の処理は続いているので、停止ボタンの対象と「処理中」の表示を戻す
            if session.current_task is asyncio.current_task():
                session.current_task = previous
        else:
            await emitter.task_end()


@sio.on("client_message")
async def message(sid: str, payload: dict[str, Any]) -> None:
    session = WebsocketSession.require(sid)
    session.current_task = spawn(process_message(session, payload, session.current_task))


@sio.on("chat_settings_change")
async def change_settings(sid: str, settings: dict[str, Any]) -> None:
    context = init_ws_context(sid)
    context.session.chat_settings.update(settings)
    if config.code.on_settings_update:
        await config.code.on_settings_update(settings)
