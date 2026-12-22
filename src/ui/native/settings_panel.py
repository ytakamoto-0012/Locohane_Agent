"""画面の設定欄（作業フォルダの入力欄）。"""
# Chainlit 2.12.0（https://github.com/Chainlit/chainlit、Apache License 2.0）の一部を元に、Locohane 用に書き直したもの。

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Optional

from .context import context


@dataclass
class TextInput:
    id: str
    label: str
    initial: Optional[str] = None
    placeholder: Optional[str] = None
    tooltip: Optional[str] = None
    description: Optional[str] = None
    multiline: bool = False
    disabled: bool = False
    type: str = field(default="textinput", init=False)


class ChatSettings:
    def __init__(self, inputs: list[TextInput]) -> None:
        self.inputs = inputs

    async def send(self) -> dict[str, Any]:
        settings = {item.id: item.initial for item in self.inputs}
        context.session.chat_settings = settings
        await context.emitter.emit("chat_settings", [asdict(item) for item in self.inputs])
        return settings
