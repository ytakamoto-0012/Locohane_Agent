"""ツールの呼び出しや思考を、画面のタイムラインに出す単位。"""
# Chainlit 2.12.0（https://github.com/Chainlit/chainlit、Apache License 2.0）の一部を元に、Locohane 用に書き直したもの。

from __future__ import annotations

import json
import uuid
from typing import Any, Optional

from .common import spawn_in_order, utc_now
from .context import context, local_steps
from .data import get_data_layer
from .types import StepDict


def _strip_bytes(value: Any) -> Any:
    if isinstance(value, bytes):
        return "STRIPPED_BINARY_DATA"
    if isinstance(value, dict):
        return {k: _strip_bytes(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return type(value)(_strip_bytes(v) for v in value)
    return value


class Step:
    def __init__(
        self,
        name: Optional[str] = "Assistant",
        type: str = "undefined",
        id: Optional[str] = None,
        parent_id: Optional[str] = None,
        elements: Optional[list] = None,
        metadata: Optional[dict] = None,
        tags: Optional[list[str]] = None,
        language: Optional[str] = None,
        icon: Optional[str] = None,
        default_open: Optional[bool] = False,
        auto_collapse: Optional[bool] = False,
        show_input: bool | str = "json",
        thread_id: Optional[str] = None,
    ) -> None:
        self._input = ""
        self._output = ""
        self.thread_id = thread_id or context.session.thread_id
        self.name = name or ""
        self.type = type
        self.id = id or str(uuid.uuid4())
        self.parent_id = parent_id
        self.metadata = metadata or {}
        self.tags = tags
        self.language = language
        self.icon = icon
        self.default_open = default_open
        self.auto_collapse = auto_collapse
        self.show_input = show_input
        self.elements = elements or []
        self.is_error = False
        self.created_at = utc_now()
        self.start: str | None = None
        self.end: str | None = None
        self.streaming = False
        self.persisted = False

    def _to_text(self, content: Any) -> tuple[str, str | None]:
        """画面へ送る文字列と、その言語（文字列でないものを渡したときだけ）。"""
        if content is None:
            return "", None
        if isinstance(content, str):
            return content, None
        content = _strip_bytes(content)
        if isinstance(content, (dict, list, tuple)):
            try:
                return json.dumps(content, indent=4, ensure_ascii=False), "json"
            except TypeError:
                pass
        return str(content).replace("\\n", "\n"), "text"

    @property
    def input(self) -> str:
        return self._input

    @input.setter
    def input(self, content: Any) -> None:
        self._input = self._to_text(content)[0]

    @property
    def output(self) -> str:
        return self._output

    @output.setter
    def output(self, content: Any) -> None:
        self._output, language = self._to_text(content)
        if language:
            self.language = language

    def to_dict(self) -> StepDict:
        metadata = dict(self.metadata)
        if self.icon:
            metadata["icon"] = self.icon
        return {
            "name": self.name,
            "type": self.type,
            "id": self.id,
            "threadId": self.thread_id,
            "parentId": self.parent_id,
            "streaming": self.streaming,
            "metadata": metadata,
            "tags": self.tags,
            "input": self.input,
            "isError": self.is_error,
            "output": self.output,
            "createdAt": self.created_at,
            "start": self.start,
            "end": self.end,
            "language": self.language,
            "defaultOpen": self.default_open,
            "autoCollapse": self.auto_collapse,
            "showInput": self.show_input,
            "generation": None,
        }

    async def _send_elements(self) -> None:
        for element in self.elements:
            await element.send(for_id=self.id)

    async def send(self) -> "Step":
        if self.persisted:
            return self
        self.streaming = False
        step_dict = self.to_dict()
        if data_layer := get_data_layer():
            spawn_in_order(self.id, data_layer.create_step(step_dict.copy()))
            self.persisted = True
        await self._send_elements()
        await context.emitter.send_step(step_dict)
        return self

    async def update(self) -> bool:
        self.streaming = False
        step_dict = self.to_dict()
        if data_layer := get_data_layer():
            spawn_in_order(self.id, data_layer.update_step(step_dict.copy()))
        await self._send_elements()
        await context.emitter.update_step(step_dict)
        return True

    async def remove(self) -> bool:
        if data_layer := get_data_layer():
            spawn_in_order(self.id, data_layer.delete_step(self.id))
        await context.emitter.delete_step(self.to_dict())
        return True

    async def stream_token(self, token: str, is_sequence: bool = False, is_input: bool = False) -> None:
        """途中経過を送る。is_sequence なら追記ではなく置き換え。"""
        if not token:
            return
        if is_input:
            self.input = token if is_sequence else self.input + token
        else:
            self.output = token if is_sequence else self.output + token
        if not self.streaming:
            self.streaming = True
            await context.emitter.stream_start(self.to_dict())
        else:
            await context.emitter.send_token(id=self.id, token=token, is_sequence=is_sequence, is_input=is_input)

    async def __aenter__(self) -> "Step":
        self.start = utc_now()
        outer = local_steps.get() or []
        if not self.parent_id and outer:
            self.parent_id = outer[-1].id
        local_steps.set([*outer, self])
        await self.send()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb) -> None:
        self.end = utc_now()
        if exc_type:
            self.output = str(exc_val)
            self.is_error = True
        # 一覧そのものを変える。この Step の中で始まった裏の処理も同じ一覧を持っており、Step が終わった後に
        # 出すメッセージを、終わった Step の下に付けないため
        steps = local_steps.get()
        if steps and self in steps:
            steps.remove(self)
        await self.update()
