"""会話の保存（src/thread_store.py）が使う、データレイヤーの基底クラスと型。"""

from .backend import NATIVE

if NATIVE:
    from .native.data import BaseDataLayer, queue_until_user_message
    from .native.types import (
        Feedback,
        PageInfo,
        PaginatedResponse,
        Pagination,
        PersistedUser,
        ThreadDict,
        ThreadFilter,
        User,
    )
else:
    from chainlit.data.base import BaseDataLayer
    from chainlit.data.utils import queue_until_user_message
    from chainlit.types import Feedback, PageInfo, PaginatedResponse, Pagination, ThreadDict, ThreadFilter
    from chainlit.user import PersistedUser, User

__all__ = [
    "BaseDataLayer",
    "Feedback",
    "PageInfo",
    "PaginatedResponse",
    "Pagination",
    "PersistedUser",
    "ThreadDict",
    "ThreadFilter",
    "User",
    "queue_until_user_message",
]
