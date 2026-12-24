"""画面へ送るイベント。"""
# Chainlit 2.12.0（https://github.com/Chainlit/chainlit、Apache License 2.0）の一部を元に、Locohane 用に書き直したもの。

from __future__ import annotations

import asyncio
import uuid
from typing import Any, Optional

from socketio.exceptions import TimeoutError as SocketTimeoutError

from .. import ask_reconnect
from .common import logger, spawn, utc_now
from .data import get_data_layer
from .element import element_from_upload
from .message import Message
from .session import WebsocketSession
from .types import AskSpec, ElementDict, PersistedUser, StepDict, ThreadDict


class Emitter:
    def __init__(self, session: WebsocketSession) -> None:
        self.session = session

    @property
    def emit(self):
        return self.session.emit

    async def resume_thread(self, thread: ThreadDict) -> None:
        await self.emit("resume_thread", thread)

    async def send_resume_thread_error(self, error: str) -> None:
        await self.emit("resume_thread_error", error)

    async def send_element(self, element: ElementDict) -> None:
        ask_reconnect.track_element(element)
        await self.emit("element", element)

    async def send_step(self, step: StepDict) -> None:
        await self.emit("new_message", step)

    async def update_step(self, step: StepDict) -> None:
        await self.emit("update_message", step)

    async def delete_step(self, step: StepDict) -> None:
        await self.emit("delete_message", step)

    async def stream_start(self, step: StepDict) -> None:
        await self.emit("stream_start", step)

    async def send_token(self, id: str, token: str, is_sequence: bool = False, is_input: bool = False) -> None:
        await self.emit("stream_token", {"id": id, "token": token, "isSequence": is_sequence, "isInput": is_input})

    async def task_start(self) -> None:
        await self.emit("task_start", {})

    async def task_end(self) -> None:
        await self.emit("task_end", {})

    async def clear(self, event: str) -> None:
        await self.emit(event, {})

    async def flush_thread_queues(self, interaction: str) -> None:
        """会話に名前を付け、最初の発言まで溜めていた保存を実行する。"""
        data_layer = get_data_layer()
        if data_layer is None:
            return
        user = self.session.user
        try:
            await data_layer.update_thread(
                thread_id=self.session.thread_id,
                name=interaction,
                user_id=user.id if isinstance(user, PersistedUser) else None,
                tags=None,
            )
        except Exception:  # noqa: BLE001 - 名前を付けられなくても会話は続ける
            logger.exception("Error updating thread")
        spawn(self.session.flush_method_queue())

    async def init_thread(self, interaction: str) -> None:
        await self.flush_thread_queues(interaction)
        await self.emit("first_interaction", {"interaction": interaction, "thread_id": self.session.thread_id})

    async def process_message(self, payload: dict[str, Any]) -> Message:
        """画面から届いた発言を Message にし、保存を始める。"""
        step_dict = payload["message"]
        if uuid.UUID(step_dict["id"]).version != 4:
            raise ValueError("The message ID must be a version 4 UUID")
        message = Message.from_dict(step_dict)
        # 画面側の時計は信用せず、受け取った時刻にする
        message.created_at = utc_now()
        message.persist()

        if not self.session.has_first_interaction:
            self.session.has_first_interaction = True
            spawn(self.init_thread(message.content))

        files = [self.session.files.get(ref["id"]) for ref in payload.get("fileReferences") or []]
        message.elements = [element_from_upload(file) for file in files if file]
        if message.elements:

            async def send_elements() -> None:
                for element in message.elements:
                    await element.send(for_id=message.id)

            spawn(send_elements())
        return message

    async def send_ask_user(self, step_dict: StepDict, spec: AskSpec, raise_on_timeout: bool = False) -> Optional[Any]:
        """質問を送り、答えを待つ。答えを待つ間、画面は入力できる状態になる。"""
        try:
            answer = await ask_reconnect.ask(self.session, {"msg": step_dict, "spec": spec.to_dict()}, spec.timeout)
            await self.task_end()
            if answer:
                if spec.type == "text":
                    await self.process_message({"message": answer})
                    interaction = answer["output"]
                elif spec.type == "action":
                    interaction = answer["name"]
                else:
                    interaction = "custom_element"
                if interaction and not self.session.has_first_interaction:
                    self.session.has_first_interaction = True
                    await self.init_thread(interaction)
            await self.clear("clear_ask")
            return answer or None
        except SocketTimeoutError:
            await self.emit("ask_timeout", {})
            if raise_on_timeout:
                raise
            return None
        except asyncio.CancelledError:
            # 停止された・別の画面で答えた。質問を画面に残すと、もう誰も待っていない答えを入力させてしまう
            await self.clear("clear_ask")
            raise
        finally:
            # この画面のターンが動いているときだけ「処理中」に戻す。別の画面のターンの質問を出しただけの画面では、
            # 戻しても解く処理（task_end）が無く、「処理中」のままになる
            if self.session.turn_in_progress:
                await self.task_start()
