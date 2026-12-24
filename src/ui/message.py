"""会話の発言と、利用者への質問。"""
# Chainlit 2.12.0（https://github.com/Chainlit/chainlit、Apache License 2.0）の一部を元に、Locohane 用に書き直したもの。

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any, Optional

from .common import spawn_in_order, utc_now
from .config import config
from .context import context, local_steps
from .data import get_data_layer
from .element import Action, CustomElement, Element
from .types import AskActionSpec, AskElementSpec, AskSpec, StepDict


class _MessageBase:
    def __init__(
        self,
        content: str = "",
        author: Optional[str] = None,
        type: str = "assistant_message",
        id: Optional[str] = None,
        parent_id: Optional[str] = None,
        created_at: Optional[str] = None,
        language: Optional[str] = None,
        metadata: Optional[dict] = None,
        tags: Optional[list[str]] = None,
    ) -> None:
        self.content = content
        self.author = author or config.ui.name
        self.type = type
        self.id = str(id) if id else str(uuid.uuid4())
        self.thread_id = context.session.thread_id
        outer = local_steps.get()
        # Step の中で作ったものは、その Step の下に付く（渡された parent_id より優先）
        self.parent_id = outer[-1].id if outer else (str(parent_id) if parent_id else None)
        self.created_at = created_at or None
        self.language = language
        self.metadata = metadata
        self.tags = tags
        self.streaming = False
        self.persisted = False
        self.is_error = False
        self.wait_for_answer = False

    def to_dict(self) -> StepDict:
        return {
            "id": self.id,
            "threadId": self.thread_id,
            "parentId": self.parent_id,
            "createdAt": self.created_at,
            "command": None,
            "modes": None,
            "start": self.created_at,
            "end": self.created_at,
            "output": self.content,
            "name": self.author,
            "type": self.type,
            "language": self.language,
            "streaming": self.streaming,
            "isError": self.is_error,
            "waitForAnswer": self.wait_for_answer,
            "metadata": self.metadata or {},
            "tags": self.tags,
        }

    def persist(self) -> StepDict:
        """会話の保存を始める（終わりは待たない）。保存した内容の dict を返す。"""
        step_dict = self.to_dict()
        if not self.persisted and (data_layer := get_data_layer()):
            spawn_in_order(self.id, data_layer.create_step(step_dict))
            self.persisted = True
        return step_dict

    async def send(self) -> Any:
        self.created_at = self.created_at or utc_now()
        self.content = "" if self.content is None else self.content
        self.streaming = False
        await context.emitter.send_step(self.persist())
        return self

    async def update(self) -> bool:
        self.streaming = False
        step_dict = self.to_dict()
        if data_layer := get_data_layer():
            spawn_in_order(self.id, data_layer.update_step(step_dict))
        await context.emitter.update_step(step_dict)
        return True

    async def remove(self) -> bool:
        if data_layer := get_data_layer():
            spawn_in_order(self.id, data_layer.delete_step(self.id))
        await context.emitter.delete_step(self.to_dict())
        return True

    async def stream_token(self, token: str, is_sequence: bool = False) -> None:
        """途中経過を送る。終わったら send() で確定・保存する。is_sequence なら追記ではなく置き換え。"""
        if not token:
            return
        self.content = token if is_sequence else self.content + token
        if not self.streaming:
            self.streaming = True
            await context.emitter.stream_start(self.to_dict())
        else:
            await context.emitter.send_token(id=self.id, token=token, is_sequence=is_sequence)


class Message(_MessageBase):
    def __init__(
        self,
        content: Any,
        author: Optional[str] = None,
        language: Optional[str] = None,
        actions: Optional[list[Action]] = None,
        elements: Optional[list[Element]] = None,
        type: str = "assistant_message",
        metadata: Optional[dict] = None,
        tags: Optional[list[str]] = None,
        id: Optional[str] = None,
        parent_id: Optional[str] = None,
        created_at: Optional[str] = None,
    ) -> None:
        if isinstance(content, dict):
            try:
                content, language = json.dumps(content, indent=4, ensure_ascii=False), "json"
            except TypeError:
                content, language = str(content), "text"
        elif not isinstance(content, str):
            content, language = str(content), "text"
        super().__init__(content, author, type, id, parent_id, created_at, language, metadata, tags)
        self.actions = actions if actions is not None else []
        self.elements = elements if elements is not None else []

    @classmethod
    def from_dict(cls, step: StepDict) -> "Message":
        return cls(
            id=step["id"],
            parent_id=step.get("parentId"),
            created_at=step["createdAt"],
            content=step["output"],
            author=step.get("name"),
            type=step.get("type", "assistant_message"),
            language=step.get("language"),
            metadata=step.get("metadata") or {},
        )

    async def send(self) -> "Message":
        await super().send()
        await asyncio.gather(
            *(action.send(for_id=self.id) for action in self.actions),
            *(element.send(for_id=self.id) for element in self.elements),
        )
        return self

    async def update(self) -> bool:
        await super().update()
        await asyncio.gather(
            *(action.send(for_id=self.id) for action in self.actions if action.forId is None),
            *(element.send(for_id=self.id) for element in self.elements),
        )
        return True


class ErrorMessage(_MessageBase):
    def __init__(self, content: str, author: Optional[str] = None) -> None:
        super().__init__(content, author)
        self.is_error = True


class _AskMessage(_MessageBase):
    """質問を出し、答えを待つメッセージ。時間切れなら None（raise_on_timeout なら例外）。"""

    def __init__(
        self,
        content: str,
        author: Optional[str] = None,
        type: str = "assistant_message",
        timeout: int = 90,
        raise_on_timeout: bool = False,
    ) -> None:
        super().__init__(content, author, type)
        self.timeout = timeout
        self.raise_on_timeout = raise_on_timeout

    async def remove(self) -> bool:
        await super().remove()
        await context.emitter.clear("clear_ask")
        return True

    def _prepare(self) -> StepDict:
        self.created_at = self.created_at or utc_now()
        self.streaming = False
        self.wait_for_answer = True
        return self.persist()

    async def _ask(self, step_dict: StepDict, spec: AskSpec) -> Any:
        try:
            return await context.emitter.send_ask_user(step_dict, spec, self.raise_on_timeout)
        finally:
            self.wait_for_answer = False


class AskUserMessage(_AskMessage):
    """自由記述で答える質問。"""

    def __init__(
        self,
        content: str,
        author: Optional[str] = None,
        type: str = "assistant_message",
        timeout: int = 60,
        raise_on_timeout: bool = False,
    ) -> None:
        super().__init__(content, author, type, timeout, raise_on_timeout)

    async def send(self) -> Optional[StepDict]:
        step_dict = self._prepare()
        return await self._ask(step_dict, AskSpec(type="text", step_id=self.id, timeout=self.timeout))


class AskActionMessage(_AskMessage):
    """ボタンで答える質問。"""

    def __init__(
        self,
        content: str,
        actions: list[Action],
        author: Optional[str] = None,
        timeout: int = 90,
        raise_on_timeout: bool = False,
    ) -> None:
        super().__init__(content, author, timeout=timeout, raise_on_timeout=raise_on_timeout)
        self.actions = actions

    async def send(self) -> Optional[dict]:
        step_dict = self._prepare()
        spec = AskActionSpec(
            type="action", step_id=self.id, timeout=self.timeout, keys=[action.id for action in self.actions]
        )
        try:
            for action in self.actions:
                await action.send(for_id=self.id)
            answer = await self._ask(step_dict, spec)
        finally:
            # 停止・別の画面での回答で取り下げられたとき（CancelledError）も消す
            for action in self.actions:
                await action.remove()
        self.content = "Timed out: no action was taken" if answer is None else f"**Selected:** {answer['label']}"
        await self.update()
        return answer


class AskElementMessage(_AskMessage):
    """フォーム（CustomElement）で答える質問。"""

    def __init__(
        self,
        content: str,
        element: CustomElement,
        author: Optional[str] = None,
        timeout: int = 90,
        raise_on_timeout: bool = False,
    ) -> None:
        super().__init__(content, author, timeout=timeout, raise_on_timeout=raise_on_timeout)
        self.element = element

    async def send(self) -> Optional[dict]:
        step_dict = self._prepare()
        spec = AskElementSpec(type="element", step_id=self.id, timeout=self.timeout, element_id=self.element.id)
        try:
            await self.element.send(for_id=self.id)
            answer = await self._ask(step_dict, spec)
        finally:
            await self.element.remove()
        if answer is None:
            self.content = "Timed out"
        else:
            self.content = "Thanks for submitting" if answer.get("submitted") else "Cancelled"
        await self.update()
        return answer
