"""会話の保存の基底クラスと、登録された実体（src/thread_store.py）の取り出し。"""
# Chainlit 2.12.0（https://github.com/Chainlit/chainlit、Apache License 2.0）の一部を元に、Locohane 用に書き直したもの。

from __future__ import annotations

import functools
from abc import ABC, abstractmethod
from collections import deque
from typing import Any, Optional

from .config import config
from .context import context
from .types import Feedback, PaginatedResponse, Pagination, PersistedUser, StepDict, ThreadDict, ThreadFilter, User


def queue_until_user_message():
    """最初の発言が届くまで、保存の呼び出しをセッションに溜めるデコレータ。

    開いただけで何も話さなかった会話を、一覧に残さないため。
    """

    def decorator(method):
        @functools.wraps(method)
        async def wrapper(self, *args, **kwargs):
            session = context.session
            if session.has_first_interaction:
                return await method(self, *args, **kwargs)
            session.thread_queues.setdefault(method.__name__, deque()).append((method, self, args, kwargs))
            return None

        return wrapper

    return decorator


class BaseDataLayer(ABC):
    @abstractmethod
    async def get_user(self, identifier: str) -> Optional[PersistedUser]: ...

    @abstractmethod
    async def create_user(self, user: User) -> Optional[PersistedUser]: ...

    @abstractmethod
    async def delete_feedback(self, feedback_id: str) -> bool: ...

    @abstractmethod
    async def upsert_feedback(self, feedback: Feedback) -> str: ...

    @abstractmethod
    async def create_element(self, element: Any) -> None: ...

    @abstractmethod
    async def get_element(self, thread_id: str, element_id: str) -> Optional[dict]: ...

    @abstractmethod
    async def delete_element(self, element_id: str, thread_id: Optional[str] = None) -> None: ...

    @abstractmethod
    async def create_step(self, step_dict: StepDict) -> None: ...

    @abstractmethod
    async def update_step(self, step_dict: StepDict) -> None: ...

    @abstractmethod
    async def delete_step(self, step_id: str) -> None: ...

    @abstractmethod
    async def get_thread_author(self, thread_id: str) -> str: ...

    @abstractmethod
    async def delete_thread(self, thread_id: str) -> None: ...

    @abstractmethod
    async def list_threads(self, pagination: Pagination, filters: ThreadFilter) -> PaginatedResponse[ThreadDict]: ...

    @abstractmethod
    async def get_thread(self, thread_id: str) -> Optional[ThreadDict]: ...

    @abstractmethod
    async def update_thread(
        self,
        thread_id: str,
        name: Optional[str] = None,
        user_id: Optional[str] = None,
        metadata: Optional[dict] = None,
        tags: Optional[list[str]] = None,
    ) -> None: ...

    @abstractmethod
    async def close(self) -> None: ...


_data_layer: BaseDataLayer | None = None
_data_layer_initialized = False


def get_data_layer() -> BaseDataLayer | None:
    global _data_layer, _data_layer_initialized
    if not _data_layer_initialized:
        if config.code.data_layer:
            _data_layer = config.code.data_layer()
        _data_layer_initialized = True
    return _data_layer
