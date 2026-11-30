"""admin/user_summary.py（モニターの「ユーザー別の利用状況」の集計結果の保存・日次の自動集計）のテスト。"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path

import pytest

from admin import user_summary


@pytest.fixture()
def thread_db(tmp_path: Path) -> Path:
    db = tmp_path / "chat_threads.sqlite"
    conn = sqlite3.connect(db)
    conn.executescript(
        "CREATE TABLE threads (id TEXT PRIMARY KEY, owner TEXT NOT NULL, name TEXT, created_at TEXT NOT NULL,"
        " updated_at TEXT NOT NULL, metadata_json TEXT NOT NULL DEFAULT '{}', tags_json TEXT);"
    )
    meta = json.dumps({"token_usage_cumulative": {"total": 100}})
    conn.execute("INSERT INTO threads VALUES ('t1','alice','a','2026-10-01T00:00:00','2026-10-01T01:00:00',?,NULL)", (meta,))
    conn.commit()
    conn.close()
    return db


def _add_thread(db: Path, thread_id: str, owner: str) -> None:
    conn = sqlite3.connect(db)
    conn.execute(
        "INSERT INTO threads VALUES (?, ?, 'x', '2026-10-02T00:00:00', '2026-10-02T00:00:00', '{}', NULL)", (thread_id, owner)
    )
    conn.commit()
    conn.close()


def test_load_aggregates_once_and_then_uses_the_saved_result(thread_db: Path):
    first = user_summary.load(thread_db)
    assert [u["user"] for u in first["users"]] == ["alice"]
    assert first["computed_at"]
    assert user_summary.cache_path(thread_db).is_file()

    # 保存した結果があれば、スレッドが増えても開くたびには集計しない。
    _add_thread(thread_db, "t2", "bob")
    assert [u["user"] for u in user_summary.load(thread_db)["users"]] == ["alice"]

    # 「集計・更新」で集計し直すと反映される。
    refreshed = user_summary.refresh(thread_db)
    assert {u["user"] for u in refreshed["users"]} == {"alice", "bob"}
    assert {u["user"] for u in user_summary.load(thread_db)["users"]} == {"alice", "bob"}


def test_load_aggregates_again_when_the_saved_result_is_broken(thread_db: Path):
    user_summary.cache_path(thread_db).write_text("{broken", encoding="utf-8")
    assert [u["user"] for u in user_summary.load(thread_db)["users"]] == ["alice"]


@pytest.mark.parametrize(("raw", "expected"), [("03:00", ("03:00",)), ("3:05", ("03:05",)), ("", ()), ("  ", ())])
def test_parse_time(raw: str, expected: tuple[str, ...]):
    assert user_summary.parse_time(raw) == expected


@pytest.mark.parametrize("raw", ["25:00", "3時", "03:00,04:00"])
def test_parse_time_rejects_invalid_values(raw: str):
    with pytest.raises(ValueError):
        user_summary.parse_time(raw)


def test_scheduler_aggregates_only_at_the_configured_time(thread_db: Path):
    scheduler = user_summary.RefreshScheduler(("03:00",), lambda: [("default", thread_db)])
    scheduler._last_minute = datetime(2026, 11, 30, 2, 58)  # noqa: SLF001 - start() を呼ばずに時刻を進める
    assert scheduler.tick(datetime(2026, 11, 30, 2, 59, 30)) is False
    assert not user_summary.cache_path(thread_db).exists()
    assert scheduler.tick(datetime(2026, 11, 30, 3, 0, 10)) is True
    assert user_summary.cache_path(thread_db).is_file()
    assert scheduler.tick(datetime(2026, 11, 30, 3, 1, 0)) is False


def test_scheduler_keeps_going_when_one_instance_fails(thread_db: Path, tmp_path: Path):
    missing = tmp_path / "missing" / "chat_threads.sqlite"
    scheduler = user_summary.RefreshScheduler(("03:00",), lambda: [("broken", missing), ("default", thread_db)])
    scheduler.refresh_all()
    assert user_summary.cache_path(thread_db).is_file()


def test_scheduler_does_not_start_without_a_time(thread_db: Path):
    scheduler = user_summary.RefreshScheduler((), lambda: [("default", thread_db)])
    scheduler.start()
    assert scheduler._thread is None  # noqa: SLF001
    scheduler.stop()
