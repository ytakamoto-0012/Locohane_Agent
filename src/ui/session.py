"""接続ごとのセッション。socket の ID は繋ぎ直すたびに変わるため、画面が決めるセッション ID と別に持つ。"""
# Chainlit 2.12.0（https://github.com/Chainlit/chainlit、Apache License 2.0）の一部を元に、Locohane 用に書き直したもの。

from __future__ import annotations

import asyncio
import mimetypes
import shutil
import uuid
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any, Optional

from . import config as _config
from .common import logger
from .types import PersistedUser, User

ws_sessions_id: dict[str, "WebsocketSession"] = {}
ws_sessions_sid: dict[str, "WebsocketSession"] = {}
# セッション ID -> cl.user_session の中身
user_sessions: dict[str, dict[str, Any]] = {}


class WebsocketSession:
    def __init__(
        self,
        id: str,
        socket_id: str,
        emit: Callable[[str, Any], Any],
        emit_call: Callable[[str, Any, Optional[int]], Any],
        user_env: Optional[dict[str, str]] = None,
        client_type: str = "webapp",
        environ: Optional[dict[str, Any]] = None,
        thread_id: Optional[str] = None,
        user: User | PersistedUser | None = None,
        token: Optional[str] = None,
        chat_profile: Optional[str] = None,
    ) -> None:
        self.id = id
        self.socket_id = socket_id
        self.emit = emit
        self.emit_call = emit_call
        self.user_env = user_env or {}
        self.client_type = client_type
        self.environ = environ or {}
        # 画面が会話を指定して開いたときの ID。新しい会話では None
        self.thread_id_to_resume = thread_id or None
        self.thread_id = thread_id or str(uuid.uuid4())
        self.user = user
        self.token = token
        self.chat_profile = chat_profile
        self.chat_settings: dict[str, Any] = {}

        # 停止ボタンで止める処理と、動いている処理すべて（生成中に届いた発言の処理が重なることがある）
        self.current_task: asyncio.Task | None = None
        self.turns: list[asyncio.Task] = []
        self.chat_started = False
        # 最初の発言が済んだか。済むまで会話の保存は thread_queues に溜める（data.py）
        self.has_first_interaction = False
        self.thread_queues: dict[str, deque] = {}
        self.restored = False
        self.to_clear = False
        # アップロード・表示用に置いたファイル（file ID -> 情報）
        self.files: dict[str, dict[str, Any]] = {}

        ws_sessions_id[id] = self
        ws_sessions_sid[socket_id] = self

    @property
    def turn_in_progress(self) -> bool:
        return self.current_task is not None and not self.current_task.done()

    def begin_turn(self, task: asyncio.Task) -> None:
        """task を停止ボタンの対象にする。"""
        self.turns = [t for t in (*self.turns, self.current_task) if t is not None and not t.done()]
        self.turns = [*dict.fromkeys(self.turns), task]
        self.current_task = task

    def end_turn(self, task: asyncio.Task | None) -> bool:
        """task が終わる。ほかに動いている処理があれば停止ボタンの対象をそれに戻し、True を返す。"""
        self.turns = [t for t in self.turns if t is not task and not t.done()]
        if self.turns and self.current_task is task:
            self.current_task = self.turns[-1]
        return bool(self.turns)

    @property
    def files_dir(self) -> Path:
        return _config.FILES_DIRECTORY / self.id

    async def persist_file(
        self, name: str, mime: str, path: Optional[str] = None, content: bytes | str | None = None
    ) -> dict[str, str]:
        """画面から取りに来られるよう、セッションのフォルダへファイルを置く。"""
        if path is None and content is None:
            raise ValueError("Either path or content must be provided to persist a file")
        self.files_dir.mkdir(parents=True, exist_ok=True)
        file_id = str(uuid.uuid4())
        dest = self.files_dir / (file_id + (mimetypes.guess_extension(mime) or ""))
        if path:
            await asyncio.to_thread(shutil.copyfile, path, dest)
        else:
            data = content.encode("utf-8") if isinstance(content, str) else content
            await asyncio.to_thread(dest.write_bytes, data)
        self.files[file_id] = {"id": file_id, "path": dest, "name": name, "type": mime, "size": dest.stat().st_size}
        return {"id": file_id}

    def restore(self, new_socket_id: str) -> None:
        """繋ぎ直した socket を、このセッションに結び付ける。"""
        ws_sessions_sid.pop(self.socket_id, None)
        ws_sessions_sid[new_socket_id] = self
        self.socket_id = new_socket_id
        self.restored = True

    def remove_files(self) -> None:
        if self.files_dir.is_dir():
            shutil.rmtree(self.files_dir, ignore_errors=True)

    async def delete(self) -> None:
        ws_sessions_sid.pop(self.socket_id, None)
        ws_sessions_id.pop(self.id, None)
        user_sessions.pop(self.id, None)
        await asyncio.to_thread(self.remove_files)

    async def flush_method_queue(self) -> None:
        """最初の発言まで溜めていた会話の保存を、溜めた順に実行する。"""
        for name, queue in self.thread_queues.items():
            while queue:
                method, owner, args, kwargs = queue.popleft()
                try:
                    await method(owner, *args, **kwargs)
                except Exception:  # noqa: BLE001 - 1 件の失敗で残りの保存を止めない
                    logger.exception("Error while flushing %s", name)

    @classmethod
    def get(cls, socket_id: str) -> "WebsocketSession | None":
        return ws_sessions_sid.get(socket_id)

    @classmethod
    def get_by_id(cls, session_id: str) -> "WebsocketSession | None":
        return ws_sessions_id.get(session_id)

    @classmethod
    def require(cls, socket_id: str) -> "WebsocketSession":
        session = cls.get(socket_id)
        if session is None:
            raise ValueError("Session not found")
        return session
