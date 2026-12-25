"""サブプロセスを孫プロセスごと止めるヘルパー（run_script / execute_python_code 系が共有）。

subprocess.run(timeout=...) はタイムアウト時に直接の子プロセスしか kill せず、Windows では
その後に待ち時間の上限なしで標準出力・標準エラーのパイプが閉じるのを待つ。スクリプトが
起動した孫プロセス（外部コマンド等）がパイプを受け継いでいると、そこで止まったままツールが
返らなくなる。孫プロセス自体も残り続ける。ここではプロセスツリーごと止め、パイプの読み切りにも
上限を設ける。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import subprocess
import sys
import threading
from typing import Callable

logger = logging.getLogger(__name__)

# タイムアウトで止めた後、残りの出力を読み切るのを待つ上限（秒）。
_PIPE_DRAIN_SECONDS = 5
_TASKKILL_TIMEOUT_SECONDS = 10


def kill_process_tree(pid: int | None) -> None:
    """pid のプロセスを子孫ごと強制終了する（既に終わっていれば何もしない）。"""
    if pid is None:
        return
    if sys.platform == "win32":
        try:
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(pid)],
                capture_output=True,
                timeout=_TASKKILL_TIMEOUT_SECONDS,
            )
        except (OSError, subprocess.SubprocessError) as e:
            logger.debug("taskkill failed (pid=%s): %s", pid, e)
        return
    import os  # noqa: PLC0415
    import signal  # noqa: PLC0415

    try:
        os.killpg(os.getpgid(pid), signal.SIGKILL)
    except (OSError, ProcessLookupError):
        pass


def run_with_timeout(
    cmd: list[str],
    *,
    cwd: str,
    env: dict[str, str] | None,
    timeout: float,
    on_start: "Callable[[subprocess.Popen], None] | None" = None,
) -> subprocess.CompletedProcess:
    """subprocess.run(capture_output=True, text=True, encoding="utf-8") 相当を、孫プロセスごと止める形で行う。

    on_start を渡すと、起動したプロセスを渡して呼ぶ（別スレッドで動かす呼び出し側が、取り消されたときに止められるように）。

    Raises:
        subprocess.TimeoutExpired: timeout 秒以内に終わらなかった場合（プロセスツリーは停止済み）。
        OSError: 起動できなかった場合。
    """
    proc = subprocess.Popen(
        cmd,
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
    )
    if on_start is not None:
        on_start(proc)
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        kill_process_tree(proc.pid)
        proc.kill()
        try:
            proc.communicate(timeout=_PIPE_DRAIN_SECONDS)
        except subprocess.TimeoutExpired:
            # 止められなかった孫プロセスがパイプを握っている。読み取りスレッドは
            # デーモンのため放置し、ツール呼び出し自体は返す。
            logger.warning("Script output pipes stayed open after the timeout (pid=%s)", proc.pid)
        raise
    except BaseException:
        kill_process_tree(proc.pid)
        proc.kill()
        raise
    return subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)


async def run_with_timeout_async(
    cmd: list[str], *, cwd: str, env: dict[str, str] | None, timeout: float
) -> subprocess.CompletedProcess:
    """run_with_timeout を別スレッドで動かして待つ。取り消されたら（停止ボタン等）プロセスツリーも止める。

    asyncio.to_thread は待つのをやめるだけでスレッドの中の処理は止めないため、何もしないと停止した後も
    スクリプトがタイムアウトまで動き続け、ファイルを書き換える。例外は run_with_timeout と同じ。
    """
    started: list[subprocess.Popen] = []
    cancelled = threading.Event()

    def _on_start(proc: subprocess.Popen) -> None:
        started.append(proc)
        if cancelled.is_set():  # 起動している最中に取り消された
            kill_process_tree(proc.pid)

    try:
        return await asyncio.to_thread(run_with_timeout, cmd, cwd=cwd, env=env, timeout=timeout, on_start=_on_start)
    except asyncio.CancelledError:
        cancelled.set()
        for proc in started:
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.shield(asyncio.to_thread(kill_process_tree, proc.pid))
        raise
