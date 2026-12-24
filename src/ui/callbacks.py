"""アプリが関数を登録するデコレータ。"""
# Chainlit 2.12.0（https://github.com/Chainlit/chainlit、Apache License 2.0）の一部を元に、Locohane 用に書き直したもの。

from __future__ import annotations

import inspect
from asyncio import CancelledError
from collections.abc import Callable
from functools import wraps
from typing import Any

from .common import logger
from .config import config
from .context import context
from .message import ErrorMessage, Message
from .step import Step


def _guard(func: Callable, *, with_task: bool = False) -> Callable:
    """登録された関数を、例外で接続ごと落ちないように包む。

    余分な引数は渡さない（引数の少ない関数も登録できる）。
    with_task: 実行中、画面を「処理中」にする。失敗したら画面にも出す。
    """
    count = len(inspect.signature(func).parameters)

    @wraps(func)
    async def wrapper(*args: Any) -> Any:
        if with_task:
            await context.emitter.task_start()
        try:
            result = func(*args[:count])
            return await result if inspect.isawaitable(result) else result
        except CancelledError:
            return None
        except Exception as exc:
            logger.exception("The UI callback %s failed", getattr(func, "__name__", func))
            if with_task:
                await ErrorMessage(content=str(exc) or type(exc).__name__, author="Error").send()
            return None
        finally:
            if with_task:
                await context.emitter.task_end()

    return wrapper


def on_app_startup(func: Callable) -> Callable:
    config.code.on_app_startup = _guard(func)
    return func


def on_app_shutdown(func: Callable) -> Callable:
    config.code.on_app_shutdown = _guard(func)
    return func


def password_auth_callback(func: Callable) -> Callable:
    config.code.password_auth_callback = _guard(func)
    return func


def signin_revoked_check(func: Callable[[str, str | None], bool]) -> Callable:
    """ログイン済みの利用者（identifier・token）が、もう使えなければ True を返す関数。HTTP でも接続でも確かめる。"""
    config.code.signin_revoked_check = func
    return func


def on_connected(func: Callable) -> Callable:
    """画面が接続・再接続し、会話の開始・再開を済ませた後の処理。"""
    config.code.on_connected = _guard(func)
    return func


def on_message(func: Callable) -> Callable:
    @wraps(func)
    async def in_step(message: Message) -> None:
        async with Step(name="on_message", type="run", parent_id=message.id) as step:
            step.input = message.content
            await func(message)

    config.code.on_message = _guard(in_step)
    return func


def on_chat_start(func: Callable) -> Callable:
    @wraps(func)
    async def in_step() -> None:
        async with Step(name="on_chat_start", type="run") as step:
            step.input = {}
            await func()

    config.code.on_chat_start = _guard(in_step, with_task=True)
    return func


def on_chat_resume(func: Callable) -> Callable:
    config.code.on_chat_resume = _guard(func, with_task=True)
    return func


def on_chat_end(func: Callable) -> Callable:
    """セッションを消すときの処理。画面はもう無い。一時的な切断では呼ばない。"""
    config.code.on_chat_end = _guard(func)
    return func


def on_stop(func: Callable) -> Callable:
    config.code.on_stop = _guard(func)
    return func


def on_settings_update(func: Callable) -> Callable:
    config.code.on_settings_update = _guard(func, with_task=True)
    return func


def action_callback(name: str) -> Callable:
    """ボタン（Action）が押されたとき、または画面が /project/action で呼んだときの処理。"""

    def decorator(func: Callable) -> Callable:
        config.code.action_callbacks[name] = _guard(func)
        return func

    return decorator


def data_layer(func: Callable) -> Callable:
    config.code.data_layer = func
    return func
