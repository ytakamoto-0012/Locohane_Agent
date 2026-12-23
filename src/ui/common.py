"""自前の UI 実装の共通部品（ログ・時刻・後始末つきのタスク・パスの確認）。"""
# Chainlit 2.12.0（https://github.com/Chainlit/chainlit、Apache License 2.0）の一部を元に、Locohane 用に書き直したもの。

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Coroutine
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

for _name in ("socketio", "engineio"):
    logging.getLogger(_name).setLevel(logging.ERROR)

logger = logging.getLogger("locohane.ui")

_time_lock = threading.Lock()
_last_time = datetime.min
_tasks: set[asyncio.Task] = set()


def utc_now() -> str:
    """現在時刻（UTC、ISO 8601、末尾 Z）。

    Windows では時計の刻みが粗く、続けて呼ぶと同じ値になりうる。会話の Step はこの時刻の順に並べるので、
    前回と同じか戻っていれば 1 マイクロ秒ずつ進めて、呼んだ順を保つ。
    """
    global _last_time
    with _time_lock:
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        if now <= _last_time and _last_time - now < timedelta(seconds=1):
            now = _last_time + timedelta(microseconds=1)
        _last_time = now
        return now.isoformat(timespec="microseconds") + "Z"


def spawn(coro: Coroutine[Any, Any, Any]) -> asyncio.Task:
    """待たずに走らせるタスク。参照を持たないと途中で回収されうるため、終わるまで持っておく。"""
    task = asyncio.create_task(coro)
    _tasks.add(task)
    task.add_done_callback(_finished)
    return task


_last_write: dict[str, asyncio.Task] = {}


def spawn_in_order(key: str, coro: Coroutine[Any, Any, Any]) -> asyncio.Task:
    """spawn と同じく待たずに走らせるが、同じ key のものは呼んだ順に 1 つずつ走らせる。

    会話の Step の保存に使う。順序が入れ替わると、作ってすぐ消した Step が保存に残ったり、古い内容で上書きされたりする。
    """
    previous = _last_write.get(key)
    if previous is not None and (previous.done() or previous.get_loop() is not asyncio.get_running_loop()):
        previous = None

    async def run() -> None:
        if previous is not None:
            await asyncio.wait([previous])
        await coro

    task = spawn(run())
    _last_write[key] = task

    def forget(done: asyncio.Task) -> None:
        if _last_write.get(key) is done:
            del _last_write[key]

    task.add_done_callback(forget)
    return task


def _finished(task: asyncio.Task) -> None:
    _tasks.discard(task)
    if not task.cancelled() and task.exception() is not None:
        logger.error("A background task of the UI failed", exc_info=task.exception())


def is_path_inside(child: Path, parent: Path) -> bool:
    return parent.resolve() in child.resolve().parents
