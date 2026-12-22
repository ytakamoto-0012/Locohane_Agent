"""利用者・会話・質問の型。"""
# Chainlit 2.12.0（https://github.com/Chainlit/chainlit、Apache License 2.0）の一部を元に、Locohane 用に書き直したもの。

from __future__ import annotations

from dataclasses import asdict
from typing import Any, Generic, Literal, Optional, TypedDict, TypeVar

from pydantic import BaseModel, Field
from pydantic.dataclasses import dataclass

StepDict = dict[str, Any]
ElementDict = dict[str, Any]
T = TypeVar("T")


@dataclass
class User:
    identifier: str
    display_name: Optional[str] = None
    metadata: dict = Field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class _PersistedFields:
    id: str
    createdAt: str


@dataclass
class PersistedUser(User, _PersistedFields):
    """データベースに保存済みの利用者。"""


class ThreadDict(TypedDict):
    id: str
    createdAt: str
    name: Optional[str]
    userId: Optional[str]
    userIdentifier: Optional[str]
    tags: Optional[list[str]]
    metadata: Optional[dict]
    steps: list[StepDict]
    elements: Optional[list[ElementDict]]


class Pagination(BaseModel):
    first: int
    cursor: Optional[str] = None


class ThreadFilter(BaseModel):
    feedback: Optional[Literal[0, 1]] = None
    userId: Optional[str] = None
    search: Optional[str] = None


@dataclass
class PageInfo:
    hasNextPage: bool
    startCursor: Optional[str]
    endCursor: Optional[str]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class PaginatedResponse(Generic[T]):
    pageInfo: PageInfo
    data: list[T]

    def to_dict(self) -> dict[str, Any]:
        return {"pageInfo": self.pageInfo.to_dict(), "data": list(self.data)}


@dataclass
class Feedback:
    forId: str
    value: Literal[0, 1]
    threadId: Optional[str] = None
    id: Optional[str] = None
    comment: Optional[str] = None


@dataclass
class AskSpec:
    """画面へ送る質問の仕様。type は text（自由記述）・action（ボタン）・element（フォーム）。"""

    timeout: int
    type: Literal["text", "action", "element"]
    step_id: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class AskActionSpec(AskSpec):
    keys: list[str]


@dataclass
class AskElementSpec(AskSpec):
    element_id: str
