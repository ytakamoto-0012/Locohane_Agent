"""メッセージに付ける要素（画像・ファイル・フォーム）と、押せるボタン。"""
# Chainlit 2.12.0（https://github.com/Chainlit/chainlit、Apache License 2.0）の一部を元に、Locohane 用に書き直したもの。

from __future__ import annotations

import json
import mimetypes
import uuid
from dataclasses import asdict
from typing import Any, ClassVar, Literal, Optional, Union

import filetype
from pydantic import Field
from pydantic.dataclasses import dataclass

from .. import ask_reconnect
from .common import spawn_in_order
from .context import context
from .data import get_data_layer


@dataclass
class Action:
    """押すと action_callback を呼ぶボタン。"""

    name: str
    payload: dict
    label: str = ""
    tooltip: str = ""
    icon: Optional[str] = None
    # 付いているメッセージの ID（送るときに決まる）
    forId: Optional[str] = None
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    async def send(self, for_id: str) -> None:
        self.forId = for_id
        await context.emitter.emit("action", self.to_dict())
        ask_reconnect.track_action(self.to_dict())

    async def remove(self) -> None:
        ask_reconnect.untrack_action(self.id)
        await context.emitter.emit("remove_action", self.to_dict())


@dataclass
class Element:
    type: ClassVar[str] = "file"

    thread_id: str = Field(default_factory=lambda: context.session.thread_id)
    name: str = ""
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    # 画面が /project/file/{id} で取りに来るときの ID（通信・保存の形式の名前なので変えない）
    chainlit_key: Optional[str] = None
    url: Optional[str] = None
    object_key: Optional[str] = None
    path: Optional[str] = None
    content: Optional[Union[bytes, str]] = None
    display: Literal["inline", "side", "page"] = "inline"
    size: Optional[Literal["small", "medium", "large"]] = None
    for_id: Optional[str] = None
    language: Optional[str] = None
    mime: Optional[str] = None

    # 送るたびにファイルを作り直すか
    updatable: ClassVar[bool] = False

    def __post_init__(self) -> None:
        self.persisted = False
        if not self.url and not self.path and not self.content:
            raise ValueError("Must provide url, path or content to instantiate element")

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "threadId": self.thread_id,
            "type": self.type,
            "url": self.url,
            "chainlitKey": self.chainlit_key,
            "name": self.name,
            "display": self.display,
            "objectKey": self.object_key,
            "size": self.size,
            "props": getattr(self, "props", None),
            "page": None,
            "autoPlay": None,
            "playerConfig": None,
            "language": self.language,
            "forId": self.for_id,
            "mime": self.mime,
        }

    def _guess_mime(self) -> str | None:
        if self.path or isinstance(self.content, (bytes, bytearray)):
            found = filetype.guess(self.path or self.content)
            # 中身の先頭で分かるのはバイナリだけなので、テキストは名前から決める
            return found.mime if found else mimetypes.guess_type(self.path or self.name)[0]
        return mimetypes.guess_type(self.url)[0] if self.url else None

    async def _create(self) -> None:
        if self.persisted and not self.updatable:
            return
        if data_layer := get_data_layer():
            spawn_in_order(self.id, data_layer.create_element(self))
        if not self.url and (not self.chainlit_key or self.updatable):
            stored = await context.session.persist_file(
                name=self.name, path=self.path, content=self.content, mime=self.mime or ""
            )
            self.chainlit_key = stored["id"]
        self.persisted = True

    async def send(self, for_id: str) -> None:
        self.for_id = for_id
        if not self.mime:
            self.mime = self._guess_mime()
        await self._create()
        await context.emitter.send_element(self.to_dict())

    async def remove(self) -> None:
        if data_layer := get_data_layer():
            # 投げっぱなしの保存を追い越すと、消したはずの要素が会話に残る
            await spawn_in_order(self.id, data_layer.delete_element(self.id, self.thread_id))
        await context.emitter.emit("remove_element", {"id": self.id})


@dataclass
class Image(Element):
    type: ClassVar[str] = "image"
    size: Optional[Literal["small", "medium", "large"]] = "medium"


@dataclass
class File(Element):
    type: ClassVar[str] = "file"


@dataclass
class _Pdf(Element):
    type: ClassVar[str] = "pdf"


@dataclass
class _Audio(Element):
    type: ClassVar[str] = "audio"


@dataclass
class _Video(Element):
    type: ClassVar[str] = "video"
    size: Optional[Literal["small", "medium", "large"]] = "medium"


@dataclass
class CustomElement(Element):
    """画面側の専用コンポーネントへ props を渡す要素（複数項目のフォーム・3D ビューア）。"""

    type: ClassVar[str] = "custom"
    updatable: ClassVar[bool] = True
    mime: Optional[str] = "application/json"
    props: dict = Field(default_factory=dict)

    def __post_init__(self) -> None:
        self.content = json.dumps(self.props)
        super().__post_init__()


def element_from_upload(file: dict[str, Any]) -> Element:
    """アップロード済みのファイル（session.files の 1 件）を、発言に付ける要素にする。"""
    mime = file["type"]
    if "image" in mime:
        cls: type[Element] = Image
    elif mime == "application/pdf":
        cls = _Pdf
    elif "audio" in mime:
        cls = _Audio
    elif "video" in mime:
        cls = _Video
    else:
        cls = File
    return cls(id=file["id"], name=file["name"], path=str(file["path"]), chainlit_key=file["id"], mime=mime)
