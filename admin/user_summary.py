"""モニターの「会話」タブの「ユーザー別の利用状況」（ユーザーごとのスレッド数・トークン累計・最終利用）の集計結果を保存して使い回す。

集計（admin/monitor.py の user_summary）はスレッドDBの全スレッドを読む。利用者が多く長く使うとスレッドが
数万件になり、画面を開くたびに集計すると重い。そこで集計結果をスレッドDBの隣の JSON
（<スレッドDB>.user_summary.json）に保存し、画面はそれを表示する。集計し直すのは次のときだけ。

- 画面の「集計・更新」ボタン（POST /api/instances/{name}/monitor/users/refresh）
- 1日1回の自動集計（config.ini [admin] user_summary_refresh_time の時刻。空欄で自動集計しない）
- 保存した結果がまだ無い・読めないとき（最初に画面を開いたとき）

集計の中身（monitor.user_summary）は変えない。
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from datetime import datetime
from pathlib import Path
from typing import Callable

from src.fs_replace import replace_with_retry
from src.vector_db import catalog as vcat

from . import monitor
from .knowledge import due_minutes, is_due_at

logger = logging.getLogger(__name__)

CACHE_SUFFIX = ".user_summary.json"


def cache_path(db_path: Path) -> Path:
    """集計結果の保存先（スレッドDBと同じフォルダ。インスタンスのデータと一緒に置く）。"""
    return db_path.with_name(db_path.name + CACHE_SUFFIX)


# 同じスレッドDBの集計を1つずつにする（画面の「集計・更新」と日次の自動集計・2つ目の画面が重なっても、
# 重い集計を二重に走らせず、保存の一時ファイルを取り合わないように）。
_refresh_locks: dict[str, threading.Lock] = {}
_refresh_locks_guard = threading.Lock()


def _refresh_lock(path: Path) -> threading.Lock:
    key = str(path.resolve()).lower()
    with _refresh_locks_guard:
        return _refresh_locks.setdefault(key, threading.Lock())


def refresh(db_path: Path) -> dict:
    """集計し直して保存し、{"users": [...], "computed_at": ISO 8601} を返す。"""
    path = cache_path(db_path)
    with _refresh_lock(path):
        users = monitor.user_summary(db_path)
        data = {"users": users, "computed_at": datetime.now().astimezone().isoformat(timespec="seconds")}
        # 保存の途中で壊さないよう、同じフォルダの一時ファイルに書いてから置き換える（名前は呼び出しごとに別）。
        fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
        tmp = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(json.dumps(data, ensure_ascii=False))
            replace_with_retry(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
    return data


def load(db_path: Path) -> dict:
    """保存した集計結果を返す。まだ無い・読めないときは集計して保存する。"""
    path = cache_path(db_path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("users"), list):
            return {"users": data["users"], "computed_at": data.get("computed_at")}
    except FileNotFoundError:
        pass
    except (OSError, ValueError):
        logger.warning("Could not read the saved user summary, aggregating again: %s", path, exc_info=True)
    return refresh(db_path)


def parse_time(raw: str) -> tuple[str, ...]:
    """[admin] user_summary_refresh_time の値（"HH:MM"。空欄なら自動集計しない）を検証して返す。"""
    if not (raw or "").strip():
        return ()
    try:
        times = vcat.normalize_schedule_times([raw])
    except vcat.CatalogError:
        times = ()
    if len(times) != 1:
        raise ValueError(f"[admin] user_summary_refresh_time must be one time in the HH:MM format (00:00 to 23:59): {raw!r}")
    return times


class RefreshScheduler:
    """毎日決まった時刻に、全インスタンスのユーザー別集計をし直す（管理ツールのプロセス内のスレッド）。

    admin/data_backup.py の BackupScheduler と同じ方式（15秒おきに起き、前回から今までに予定の分が来ていれば実行）。
    """

    MAX_CATCH_UP_MINUTES = 10
    POLL_SECONDS = 15

    def __init__(self, times: tuple[str, ...], targets: Callable[[], list[tuple[str, Path]]]):
        """
        Args:
            times: 集計する時刻（parse_time の戻り値。空なら start しても何もしない）。
            targets: 集計するインスタンスの (名前, スレッドDB) の一覧を返す関数（実行のたびに呼ぶ）。
        """
        self._times = times
        self._targets = targets
        self._last_minute: datetime | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None or not self._times:
            return
        self._stop.clear()
        self._last_minute = datetime.now().replace(second=0, microsecond=0)
        self._thread = threading.Thread(target=self._run, name="user-summary-scheduler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None

    def _run(self) -> None:
        while not self._stop.wait(self.POLL_SECONDS):
            try:
                self.tick(datetime.now())
            except Exception:  # noqa: BLE001 - 1回の失敗でスケジューラーを止めない
                logger.exception("User summary: failed to check the schedule.")

    def tick(self, now: datetime) -> bool:
        """前回から now までに予定の時刻が来ていれば集計する（集計したら True）。"""
        last = self._last_minute
        self._last_minute = now.replace(second=0, microsecond=0)
        minutes = due_minutes(last, now, self.MAX_CATCH_UP_MINUTES)
        if not any(is_due_at(self._times, (), m) for m in minutes):
            return False
        self.refresh_all()
        return True

    def refresh_all(self) -> None:
        """全インスタンスを集計し直す（1件の失敗で残りを止めない）。"""
        for name, db_path in self._targets():
            try:
                refresh(db_path)
                logger.info("User summary: aggregated instance %r.", name)
            except Exception:  # noqa: BLE001 - DBが無い・ロック待ちの超過等
                logger.warning("User summary: failed to aggregate instance %r.", name, exc_info=True)
