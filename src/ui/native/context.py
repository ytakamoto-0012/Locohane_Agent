"""いまの処理がどのセッションのものかを contextvars で持つ（cl.context・cl.user_session）。"""
# Chainlit 2.12.0（https://github.com/Chainlit/chainlit、Apache License 2.0）の一部を元に、Locohane 用に書き直したもの。

from __future__ import annotations

from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

from .session import WebsocketSession, user_sessions

if TYPE_CHECKING:
    from .emitter import Emitter
    from .step import Step


class ContextNotFound(Exception):
    def __init__(self, message: str = "UI context not found") -> None:
        super().__init__(message)


context_var: ContextVar["Context"] = ContextVar("locohane_ui")
local_steps: ContextVar["list[Step] | None"] = ContextVar("locohane_ui_steps", default=None)


class Context:
    def __init__(self, session: WebsocketSession, emitter: "Emitter | None" = None) -> None:
        if emitter is None:
            from .emitter import Emitter

            emitter = Emitter(session)
        self.session = session
        self.emitter = emitter

    @property
    def current_step(self) -> "Step | None":
        steps = local_steps.get()
        return steps[-1] if steps else None


def init_ws_context(session_or_sid: WebsocketSession | str) -> Context:
    session = session_or_sid if isinstance(session_or_sid, WebsocketSession) else WebsocketSession.require(session_or_sid)
    context = Context(session)
    context_var.set(context)
    return context


class _CurrentContext:
    """属性を参照するたびに、いまの文脈から取り出す。文脈が無ければ ContextNotFound。"""

    def __getattr__(self, name: str) -> Any:
        try:
            current = context_var.get()
        except LookupError:
            raise ContextNotFound() from None
        return getattr(current, name)


context = _CurrentContext()


class UserSession:
    """セッションごとの値の置き場。"""

    def get(self, key: str, default: Any = None) -> Any:
        session = context.session
        values = user_sessions.setdefault(session.id, {})
        values.update(
            id=session.id,
            env=session.user_env,
            chat_settings=session.chat_settings,
            user=session.user,
            chat_profile=session.chat_profile,
            client_type=session.client_type,
        )
        return values.get(key, default)

    def set(self, key: str, value: Any) -> None:
        user_sessions.setdefault(context.session.id, {})[key] = value


user_session = UserSession()

# app.py のパッチの対象とテストが使う、Chainlit での名前（段階 4 で無くす）
ChainlitContext = Context
