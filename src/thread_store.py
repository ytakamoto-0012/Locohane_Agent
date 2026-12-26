"""会話スレッド一覧（画面左サイドバー）・過去の会話の再開のための軽量な永続化ストア。

`data/checkpoints.sqlite`（LangGraph の会話状態そのもの、AsyncSqliteSaver が管理）とは
別の、もう1つの SQLite ファイル（`data/chat_threads.sqlite`）に、スレッド一覧の表示・
再開に必要な最小限のメタデータ（スレッド名・更新日時・所有者・src/ui の Step 履歴）
だけを持つ。

役割はここまで（それだけ）:
1. src/ui の `BaseDataLayer` を実装し、`@cl.data_layer` 経由で登録すると、src/ui
   が全メッセージ/ツール呼び出しステップを `create_step`/`update_step` 経由で
   自動的にここへ書き込む（呼び出し側の on_message 等は変更不要）。
2. スレッド一覧・リネーム・削除用の薄いヘルパー関数群（app.py の独自 FastAPI ルートが使う）。

所有者（スレッドの持ち主）の解決は `src/chat_log.py` の `resolve_log_username` と
完全に揃える（[auth] enabled=false のときは全スレッドを ANONYMOUS_OWNER に一元化する）。
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
import uuid
import weakref
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable

import aiosqlite

from . import chat_log
from .surrogates import clean_surrogates
from .thread_display import MESSAGE_TYPES, DisplayLimits, cap_step_content, select_elements, select_steps
from .ui.data import BaseDataLayer, queue_until_user_message
from .ui.types import (
    Feedback,
    PageInfo,
    PaginatedResponse,
    Pagination,
    PersistedUser,
    ThreadDict,
    ThreadFilter,
    User,
)

logger = logging.getLogger(__name__)

ANONYMOUS_OWNER = chat_log.ANONYMOUS_USERNAME

# 保存するファイル名の長さの上限。NTFS は1要素 255 文字までで、パス全体の長さの制限もある。
_MAX_FILENAME_CHARS = 150


def _dumps(value: Any) -> str:
    """DB に入れる JSON。片割れのサロゲートは SQLite に渡せない（UnicodeEncodeError）ため取り除く。"""
    return clean_surrogates(json.dumps(value, ensure_ascii=False))


# thread_id -> save_thread のメタデータ統合を直列化する Lock（save_thread 参照）。
# 誰も参照しなくなった Lock は GC で自動的に消える（app.py の _chat_log_locks と同じ方式）。
_save_thread_locks: "weakref.WeakValueDictionary[str, asyncio.Lock]" = weakref.WeakValueDictionary()
# 利用者の識別子 -> update_user_metadata を直列化する Lock。
_user_metadata_locks: "weakref.WeakValueDictionary[str, asyncio.Lock]" = weakref.WeakValueDictionary()

# 他の接続（管理ツールの読み取り・埋め込み使用量の書き込み等）がロックを持っている間に待つ上限（ミリ秒）。
# この接続はアプリ全体で1本を共有するため、待っている間は全員のスレッド操作が止まる。WAL にして
# 読み取りが書き込みを止めないようにしたうえで、書き込み同士がぶつかったときだけここまで待つ。
BUSY_TIMEOUT_MS = 10000

_DDL = """
CREATE TABLE IF NOT EXISTS threads (
  id TEXT PRIMARY KEY,
  owner TEXT NOT NULL,
  name TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  metadata_json TEXT NOT NULL DEFAULT '{}',
  tags_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_threads_owner_updated ON threads(owner, updated_at DESC);

CREATE TABLE IF NOT EXISTS steps (
  id TEXT PRIMARY KEY,
  thread_id TEXT NOT NULL REFERENCES threads(id) ON DELETE CASCADE,
  created_at TEXT,
  data_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_steps_thread ON steps(thread_id, created_at);

CREATE TABLE IF NOT EXISTS users (
  id TEXT PRIMARY KEY,
  identifier TEXT NOT NULL UNIQUE,
  created_at TEXT NOT NULL,
  metadata_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS elements (
  id TEXT PRIMARY KEY,
  thread_id TEXT NOT NULL REFERENCES threads(id) ON DELETE CASCADE,
  for_id TEXT,
  kind TEXT NOT NULL DEFAULT 'chainlit',
  file_path TEXT,
  mime TEXT,
  created_at TEXT,
  data_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_elements_thread ON elements(thread_id, created_at);

-- 月別・ユーザー別のトークン使用量の台帳（設定ダッシュボードの「利用量・料金」用）。
-- month はローカル時刻の "YYYY-MM"。LLM 呼び出しのたびに加算する（add_monthly_usage）。
-- スレッドを削除しても減らさない（使った事実は消えないため）。
CREATE TABLE IF NOT EXISTS token_usage_monthly (
  month TEXT NOT NULL,
  owner TEXT NOT NULL,
  input INTEGER NOT NULL DEFAULT 0,
  output INTEGER NOT NULL DEFAULT 0,
  total INTEGER NOT NULL DEFAULT 0,
  calls INTEGER NOT NULL DEFAULT 0,
  backfilled INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (month, owner)
);

-- 3D ビューアの右のパネルの AI とのやり取り（src/tools/cad_viewer.py の viewer_ai_step）。チャットの画面には出さない
-- （Step にすると会話を開き直したときに再生されるため別の表にする）。設定ダッシュボードの会話の表示で読む（admin/monitor.py）。
-- data_json は {"kind": "user"|"round"|"error", ...}。スレッドを消すと一緒に消える。
CREATE TABLE IF NOT EXISTS viewer_ai_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  thread_id TEXT NOT NULL REFERENCES threads(id) ON DELETE CASCADE,
  created_at TEXT NOT NULL,
  data_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_viewer_ai_log_thread ON viewer_ai_log(thread_id, created_at);

CREATE TABLE IF NOT EXISTS store_meta (
  key TEXT PRIMARY KEY,
  value TEXT
);
"""

# store_meta のキー: 台帳導入前のスレッド累計を台帳へ振り分け済みか。
_MONTHLY_BACKFILL_KEY = "token_usage_monthly_backfilled"


def resolve_owner(user: "User | PersistedUser | None") -> str:
    """cl.User/PersistedUser からスレッド所有者バケット名を解決する。

    src/chat_log.py の resolve_log_username と完全に同じ挙動（未ログイン/
    identifier無しは ANONYMOUS_OWNER に一元化）。会話ログとスレッド一覧の
    「誰の会話として扱うか」を1箇所のロジックに揃えるための薄いラッパー。
    """
    return chat_log.resolve_log_username(user.identifier if user else None)


def _current_owner() -> str:
    """呼び出し時点の画面のセッションから所有者を解決する。

    create_step/update_step は StepDict しか受け取らずユーザー情報を持たない
    ため、src/ui のコンテキスト（cl.context）から都度解決する。
    asyncio.create_task() は呼び出し時点の contextvars を引き継ぐため、
    src/ui がスケジュールするタスク内からでも到達できる。コンテキスト外
    （テスト等）では ContextNotFound 等を握りつぶし匿名扱いにする。
    """
    try:
        from .ui import context as cl_context

        user = cl_context.session.user
    except Exception:  # noqa: BLE001 - コンテキスト外は匿名扱いにするだけで十分
        user = None
    return resolve_owner(user)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


async def _enable_wal(conn: aiosqlite.Connection, db_path: Path) -> None:
    """ジャーナルを WAL にする（DB ファイルに記録されるため、以後この DB を開く接続すべてに効く）。

    既定のジャーナル（DELETE）では、読み取りが続いている間は書き込みを確定できない。管理ツールが
    全スレッドを読む集計をしている間、本体の書き込みが待たされ、1本しかない接続の後ろに全員の
    一覧・会話の読み込みが並んでしまう。WAL なら読み取りと書き込みが互いを待たない。
    切り替えられない（ネットワーク上のファイル等）ときは警告だけ出して従来のジャーナルのまま使う。
    """
    try:
        cursor = await conn.execute("PRAGMA journal_mode = WAL")
        row = await cursor.fetchone()
    except Exception:  # noqa: BLE001 - 切り替えに失敗しても会話機能は止めない
        logger.warning("Could not switch the thread store to WAL: %s", db_path, exc_info=True)
        return
    mode = str(row[0]).lower() if row else ""
    if mode != "wal":
        logger.warning("The thread store stays in journal_mode=%s (WAL is not available): %s", mode, db_path)


async def init_db(db_path: Path) -> aiosqlite.Connection:
    """スレッドストア用の SQLite 接続を開き、テーブルを（未作成なら）作成して返す。

    app.py の _build_checkpointer() と同じ形。アプリ起動時に1回だけ呼び、
    以後はプロセス寿命中ずっとこの接続を使い回す想定。
    """
    conn = await aiosqlite.connect(str(db_path), timeout=BUSY_TIMEOUT_MS / 1000)
    await conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
    await _enable_wal(conn, db_path)
    await conn.execute("PRAGMA foreign_keys = ON")
    await conn.executescript(_DDL)
    await conn.commit()
    try:
        await _backfill_monthly_usage(conn)
    except Exception:  # noqa: BLE001 - 集計用の補完に失敗しても会話機能は止めない
        logger.warning("Failed to backfill the monthly token usage ledger", exc_info=True)
    try:
        await purge_ephemeral_elements(conn)
    except Exception:  # noqa: BLE001 - 後片付けに失敗しても会話機能は止めない
        logger.warning("Failed to remove leftover temporary elements", exc_info=True)
    return conn


# 答えを待つ間だけ画面に出し、会話の履歴には残さないカスタム要素の名前。props に大きなデータを持つ
# （CadViewer = 3D ビューアはビューア用データ全体で、大きな CAD では 1 件数十 MB）。履歴に残ると、その会話を
# 開くたび・リロードのたびに全部読み込んでブラウザへ送るので遅くなる。
EPHEMERAL_CUSTOM_ELEMENTS: frozenset[str] = frozenset({"CadViewer"})


def is_ephemeral_element(element: Any) -> bool:
    """会話の履歴に保存しない要素か（EPHEMERAL_CUSTOM_ELEMENTS のカスタム要素）。"""
    return getattr(element, "type", None) == "custom" and getattr(element, "name", None) in EPHEMERAL_CUSTOM_ELEMENTS


async def purge_ephemeral_elements(conn: aiosqlite.Connection) -> int:
    """前の版が保存してしまった、履歴に残さない要素（DB の行と実ファイル）を消す。消した数を返す。

    以前は CadViewer の要素も保存し、答えた後の削除（src/ui が投げっぱなしで保存するのと行き違う、
    リロードで出し直した分は消されない等）から漏れたものが残っていた。消したものがあれば VACUUM で
    ファイルを縮める（一度だけ時間がかかる）。
    """
    names = sorted(EPHEMERAL_CUSTOM_ELEMENTS)
    marks = ",".join("?" * len(names))
    cursor = await conn.execute(
        "SELECT id, file_path FROM elements WHERE kind = 'chainlit' AND json_extract(data_json, '$.type') = 'custom' "
        f"AND json_extract(data_json, '$.name') IN ({marks})",
        names,
    )
    rows = await cursor.fetchall()
    if not rows:
        return 0
    await conn.executemany("DELETE FROM elements WHERE id = ?", [(r[0],) for r in rows])
    await conn.commit()
    for _, file_path in rows:
        if file_path:
            try:
                Path(file_path).unlink(missing_ok=True)
            except OSError:
                logger.warning("Failed to delete the element file: %s", file_path, exc_info=True)
    await conn.execute("VACUUM")
    logger.info("Removed %d leftover temporary element(s) (%s) from the thread store", len(rows), ", ".join(names))
    return len(rows)


def usage_month(when: datetime | None = None) -> str:
    """台帳の month キー（ローカル時刻の "YYYY-MM"）。aware な日時はローカル時刻へ直してから使う。"""
    when = when or datetime.now()
    if when.tzinfo is not None:
        when = when.astimezone()
    return when.strftime("%Y-%m")


async def add_monthly_usage(
    conn: aiosqlite.Connection, owner: str, usage: dict, *, when: datetime | None = None
) -> None:
    """LLM 呼び出し1回分の usage（{"input","output","total"}）を当月・owner の台帳行へ加算する。

    UPSERT 1文で加算するため、並行して呼ばれても取りこぼさない。
    """
    values = [int(usage.get(k, 0) or 0) for k in ("input", "output", "total")]
    if not any(values):
        return
    await conn.execute(
        "INSERT INTO token_usage_monthly (month, owner, input, output, total, calls) VALUES (?, ?, ?, ?, ?, 1) "
        "ON CONFLICT(month, owner) DO UPDATE SET input = input + excluded.input, "
        "output = output + excluded.output, total = total + excluded.total, calls = calls + 1",
        (usage_month(when), owner or ANONYMOUS_OWNER, *values),
    )
    await conn.commit()


async def _backfill_monthly_usage(conn: aiosqlite.Connection) -> None:
    """台帳の導入前からあるスレッドのトークン累計を、各スレッドの最終更新月へ一度だけ振り分ける。

    スレッドには会話全体の累計しか残っていないため、月をまたいだ会話は最終更新月に
    まとめて計上される（概算。backfilled=1 で区別する）。以後の呼び出しは
    add_monthly_usage が実際の月へ加算する。
    """
    cursor = await conn.execute("SELECT value FROM store_meta WHERE key = ?", (_MONTHLY_BACKFILL_KEY,))
    if await cursor.fetchone() is not None:
        return
    cursor = await conn.execute("SELECT owner, updated_at, metadata_json FROM threads")
    rows = await cursor.fetchall()
    buckets: dict[tuple[str, str], list[int]] = {}
    for owner, updated_at, metadata_json in rows:
        try:
            cum = (json.loads(metadata_json or "{}") or {}).get("token_usage_cumulative") or {}
            month = usage_month(datetime.fromisoformat(updated_at))
        except (ValueError, TypeError, AttributeError):
            continue
        values = [int(cum.get(k, 0) or 0) for k in ("input", "output", "total")]
        if not any(values):
            continue
        bucket = buckets.setdefault((month, owner), [0, 0, 0])
        for i, v in enumerate(values):
            bucket[i] += v
    for (month, owner), (inp, out, total) in buckets.items():
        await conn.execute(
            "INSERT INTO token_usage_monthly (month, owner, input, output, total, calls, backfilled) "
            "VALUES (?, ?, ?, ?, ?, 0, 1) ON CONFLICT(month, owner) DO UPDATE SET "
            "input = input + excluded.input, output = output + excluded.output, "
            "total = total + excluded.total, backfilled = 1",
            (month, owner, inp, out, total),
        )
    await conn.execute(
        "INSERT INTO store_meta (key, value) VALUES (?, ?)", (_MONTHLY_BACKFILL_KEY, _now())
    )
    await conn.commit()


async def upsert_thread_stub(conn: aiosqlite.Connection, thread_id: str, owner: str) -> None:
    """スレッド行が無ければ、最小限の内容（owner のみ）で作成する。

    steps.thread_id は threads(id) への外部キーのため、create_step が
    update_thread より先に走った場合でも FK 制約を満たせるように、
    ステップ書き込み前に必ず呼ぶ（既に行があれば何もしない）。
    """
    now = _now()
    await conn.execute(
        "INSERT OR IGNORE INTO threads (id, owner, name, created_at, updated_at, metadata_json) "
        "VALUES (?, ?, NULL, ?, ?, '{}')",
        (thread_id, owner, now, now),
    )
    await conn.commit()


async def save_thread(
    conn: aiosqlite.Connection,
    thread_id: str,
    *,
    owner: str | None = None,
    name: str | None = None,
    metadata: dict | None = None,
    tags: list[str] | None = None,
) -> None:
    """スレッドのメタデータを upsert する（新規作成 or 既存行の統合更新）。

    metadata は既存の値へ dict.update() で統合する（丸ごと置き換えない）。
    on_message 側の毎ターンのスナップショット（work_dir/plan/token使用量）と
    src/ui からの update_thread(name=...) 呼び出しの両方がこの関数を
    経由するため、片方が持つキーをもう片方が消してしまわないようにするため。

    「行の有無をSELECTしてからINSERT/UPDATEを選ぶ」を1つの関数内で完結させると、
    同じ thread_id に対して create_step（upsert_thread_stub）とこの関数が
    ほぼ同時に呼ばれた場合に競合する。process_message()（src/ui）は
    最初のユーザーメッセージ受信時、message._create()（→create_step経由で
    upsert_thread_stub）と init_thread()（→flush_thread_queues経由で
    この関数）を asyncio.create_task で同時に2つ起動するため、新規スレッドの
    最初のメッセージでは必ずこの競合が起こりうる。両者のSELECTが互いの
    INSERT前に割り込むと、後からINSERTした側が
    `UNIQUE constraint failed: threads.id` で失敗する（src/ui 側の
    flush_thread_queuesはこの例外をログに残すだけで再送しないため、
    スレッド名が永久に「無題の会話」のまま確定しなくなる。
    2026-08-19 ユーザー報告で実際に再現・確認済み）。

    このため「行の存在を保証する」部分を upsert_thread_stub と全く同じ
    `INSERT OR IGNORE`（原子的・競合しても安全）に分離し、続けて
    （この時点で行の存在が保証された状態で）無条件の UPDATE のみで
    統合更新する。UPDATE側にはINSERT分岐が無いためUNIQUE制約に触れない。
    """
    now = _now()
    await conn.execute(
        "INSERT OR IGNORE INTO threads (id, owner, name, created_at, updated_at, metadata_json) "
        "VALUES (?, ?, NULL, ?, ?, '{}')",
        (thread_id, owner or ANONYMOUS_OWNER, now, now),
    )
    await conn.commit()

    # SELECT→dict.update()→UPDATE の read-modify-write は await を挟むため、同じ
    # thread_id へ並行して呼ばれると後勝ちで他方のキーを消す（lost update。
    # 20並行で19キーが消えることを確認済み）。トークン累計を LLM 呼び出しごとに
    # 保存するようにした（app.py _persist_token_usage、2026-10-08）ことで、
    # plan の即時保存等と並行する頻度が上がったため、thread_id 単位で直列化する。
    lock = _save_thread_locks.get(thread_id)
    if lock is None:
        lock = _save_thread_locks[thread_id] = asyncio.Lock()
    async with lock:
        cursor = await conn.execute("SELECT owner, metadata_json, tags_json FROM threads WHERE id = ?", (thread_id,))
        row = await cursor.fetchone()
        if row is None:  # ここまで待つ間に削除された
            return
        existing_owner, existing_metadata_json, existing_tags_json = row
        merged_metadata = json.loads(existing_metadata_json or "{}")
        if metadata:
            merged_metadata.update(metadata)
        new_tags_json = _dumps(tags) if tags is not None else existing_tags_json
        await conn.execute(
            "UPDATE threads SET owner = ?, name = COALESCE(?, name), updated_at = ?, "
            "metadata_json = ?, tags_json = ? WHERE id = ?",
            (
                owner or existing_owner,
                clean_surrogates(name) if name else name,
                now,
                _dumps(merged_metadata),
                new_tags_json,
                thread_id,
            ),
        )
        await conn.commit()


async def rename_thread(conn: aiosqlite.Connection, thread_id: str, name: str) -> None:
    await conn.execute("UPDATE threads SET name = ?, updated_at = ? WHERE id = ?", (clean_surrogates(name), _now(), thread_id))
    await conn.commit()


def _remove_thread_elements_dir(elements_dir: Path, thread_id: str) -> None:
    """data/elements/<thread_id>/ を丸ごと削除する（要素ファイルの孤児化防止）。

    ON DELETE CASCADE は elements テーブルの行を消すだけで、
    persist_element_file が書いた実ファイルには触れないため、
    スレッド削除の都度ここで明示的に削除する。
    """
    # persist_element_file と同じ名前にする。ID をそのまま使うと ".." 等で elements の外を消しうる
    thread_dir = elements_dir / _sanitize_filename_component(thread_id)
    try:
        shutil.rmtree(thread_dir, ignore_errors=True)
    except OSError:
        logger.warning("Failed to delete the elements directory: %s", thread_dir, exc_info=True)


async def delete_thread_row(conn: aiosqlite.Connection, thread_id: str, elements_dir: Path | None = None) -> None:
    """スレッド行を削除する（ON DELETE CASCADE で紐づく steps/elements も消える）。

    LangGraph 側の checkpoints.sqlite はここでは触れない（このモジュールは checkpointer を知らない）。
    呼び出し側（app.py の _delete_thread_checkpoints）が同じスレッドを消す。
    """
    await conn.execute("DELETE FROM threads WHERE id = ?", (thread_id,))
    await conn.commit()
    if elements_dir is not None:
        _remove_thread_elements_dir(elements_dir, thread_id)


async def add_viewer_ai_log(conn: aiosqlite.Connection, thread_id: str, data: dict) -> None:
    """3D ビューアの AI とのやり取りを 1 件残す（viewer_ai_log。スレッドがまだ無ければ残さない）。"""
    await conn.execute(
        "INSERT INTO viewer_ai_log (thread_id, created_at, data_json) "
        "SELECT ?, ?, ? WHERE EXISTS (SELECT 1 FROM threads WHERE id = ?)",
        (thread_id, _now(), _dumps(data), thread_id),
    )
    await conn.commit()


async def get_user_texts(conn: aiosqlite.Connection, thread_id: str) -> list[str]:
    """利用者がこの会話で書いた文（質問への答え・3D ビューアの AI への指示を含む。古い順）。AI が任せた指示は含めない。"""
    rows = await conn.execute_fetchall(
        "SELECT created_at, json_extract(data_json, '$.output') FROM steps "
        "WHERE thread_id = ? AND json_extract(data_json, '$.type') = 'user_message' "
        "UNION ALL SELECT created_at, json_extract(data_json, '$.text') FROM viewer_ai_log "
        "WHERE thread_id = ? AND json_extract(data_json, '$.kind') = 'user' AND json_extract(data_json, '$.from') IS NULL "
        "ORDER BY 1",
        (thread_id, thread_id),
    )
    return [str(text) for _at, text in rows if text]


async def get_thread_owner(conn: aiosqlite.Connection, thread_id: str) -> str | None:
    cursor = await conn.execute("SELECT owner FROM threads WHERE id = ?", (thread_id,))
    row = await cursor.fetchone()
    return row[0] if row else None


_STEP_ID_CHUNK = 500


async def _load_steps_by_ids(conn: aiosqlite.Connection, thread_id: str, ids: list[str]) -> dict[str, dict]:
    """ids の Step の本文（data_json）を読む（SQLite の変数の上限を超えないよう _STEP_ID_CHUNK 件ずつ）。"""
    full: dict[str, dict] = {}
    for i in range(0, len(ids), _STEP_ID_CHUNK):
        chunk = ids[i : i + _STEP_ID_CHUNK]
        placeholders = ",".join("?" * len(chunk))
        cursor = await conn.execute(
            f"SELECT id, data_json FROM steps WHERE thread_id = ? AND id IN ({placeholders})", (thread_id, *chunk)
        )
        for step_id, data_json in await cursor.fetchall():
            full[step_id] = json.loads(data_json)
    return full


async def _element_rows_for_steps(
    conn: aiosqlite.Connection, thread_id: str, step_ids: set[object]
) -> list[tuple[str | None, int, str]]:
    """step_ids の Step に付いた要素の行（created_at, rowid, data_json）。"""
    ids = [i for i in step_ids if isinstance(i, str)]
    rows: list[tuple[str | None, int, str]] = []
    for i in range(0, len(ids), _STEP_ID_CHUNK):
        chunk = ids[i : i + _STEP_ID_CHUNK]
        placeholders = ",".join("?" * len(chunk))
        cursor = await conn.execute(
            "SELECT created_at, rowid, data_json FROM elements "
            f"WHERE thread_id = ? AND kind = 'chainlit' AND for_id IN ({placeholders})",
            (thread_id, *chunk),
        )
        rows += await cursor.fetchall()
    return rows


def _rows_to_elements(rows: list[tuple[str | None, int, str]]) -> list[dict]:
    """要素の行を作成順（get_elements_for_thread と同じ）に並べ、同じ行を1つにして読み解く。"""
    unique = {r[1]: r for r in rows}
    return [json.loads(r[2]) for r in sorted(unique.values(), key=lambda r: (r[0] or "", r[1]))]


async def _load_elements_for_steps(conn: aiosqlite.Connection, thread_id: str, step_ids: set[object]) -> list[dict]:
    """step_ids の Step に付いた要素だけを読む（スレッドの全要素を読んでから絞らない）。"""
    return _rows_to_elements(await _element_rows_for_steps(conn, thread_id, step_ids))


async def _load_display_elements(conn: aiosqlite.Connection, thread_id: str, kept_ids: set[object]) -> list[dict]:
    """画面へ送る要素: 残した Step に付いたもの・どの Step にも付いていないもの・tasklist（select_elements と同じ規則）。

    スレッドの全要素を読んでから絞らない。json_extract が使えない SQLite なら全件を読んでから選ぶ。
    """
    try:
        cursor = await conn.execute(
            "SELECT created_at, rowid, data_json FROM elements WHERE thread_id = ? AND kind = 'chainlit' "
            "AND (for_id IS NULL OR for_id = '' OR json_extract(data_json, '$.type') = 'tasklist')",
            (thread_id,),
        )
        rows = list(await cursor.fetchall())
    except aiosqlite.OperationalError as e:
        logger.warning("json_extract is not available; loading every element to trim the thread: %s", e)
        return select_elements(await get_elements_for_thread(conn, thread_id), kept_ids)
    rows += await _element_rows_for_steps(conn, thread_id, kept_ids)
    return select_elements(_rows_to_elements(rows), kept_ids)


async def _load_display_steps(conn: aiosqlite.Connection, thread_id: str, limits: DisplayLimits) -> list[dict]:
    """画面に要る Step だけを読む（src/thread_display.py の select_steps）。

    まず種類・親・本文の先頭など選ぶのに要る列だけを SQLite の json_extract で取り出して選び、選んだ Step の
    本文（data_json）だけを読み込む。数万件・数百MBのスレッドでも、全件を Python で json.loads しない。
    json_extract が使えない SQLite なら全件を読んでから選ぶ。
    """
    prefix_len = max((len(p) for p in limits.status_prefixes), default=1)
    try:
        cursor = await conn.execute(
            "SELECT id, json_extract(data_json, '$.type'), json_extract(data_json, '$.parentId'), "
            "substr(json_extract(data_json, '$.output'), 1, ?), json_extract(data_json, '$.start'), "
            "json_extract(data_json, '$.end'), json_extract(data_json, '$.isError'), "
            "json_extract(data_json, '$.metadata.stopped_reason'), json_extract(data_json, '$.metadata.background') "
            "FROM steps WHERE thread_id = ? ORDER BY created_at, rowid",
            (prefix_len, thread_id),
        )
        rows = await cursor.fetchall()
    except aiosqlite.OperationalError as e:
        logger.warning("json_extract is not available; loading every step to trim the thread: %s", e)
        cursor = await conn.execute(
            "SELECT data_json FROM steps WHERE thread_id = ? ORDER BY created_at, rowid", (thread_id,)
        )
        return select_steps([json.loads(r[0]) for r in await cursor.fetchall()], limits)
    light = [
        {
            "id": r[0],
            "type": r[1],
            "parentId": r[2],
            "output": r[3],
            "start": r[4],
            "end": r[5],
            "isError": bool(r[6]),
            # 止めた Step・裏で続く Step を実行中に数えない（thread_display._is_running）。
            "metadata": {"stopped_reason": r[7], "background": r[8]},
        }
        for r in rows
    ]
    chosen = [s["id"] for s in select_steps(light, DisplayLimits(limits.max_messages, limits.max_side_steps, 0, limits.status_prefixes))]
    full = await _load_steps_by_ids(conn, thread_id, chosen)
    if len(chosen) < len(light):
        logger.info("Trimmed the thread for display: thread_id=%s steps=%d/%d", thread_id, len(chosen), len(light))
    return [cap_step_content(full[i], limits.max_step_chars) for i in chosen if i in full]


async def get_older_messages(
    conn: aiosqlite.Connection,
    thread_id: str,
    before_step_id: str,
    limit: int,
    status_prefixes: tuple[str, ...] = (),
) -> tuple[list[dict], list[dict], bool]:
    """before_step_id より前のメインの会話（ユーザー発言・回答・システムメッセージ）を、新しい方から limit 件返す。

    会話履歴を開いたときは表示件数（[ui] max_display_messages）ぶんしか送らないため、画面で上へスクロールしたときに
    それより前を読み足す用（app.py の /locohane/threads/{id}/older）。状態メッセージ（status_prefixes で始まる
    回答。トークン使用量等）は含めない。

    Returns:
        (古い順のメッセージ, それらに付いた要素（画像・ファイル）, さらに前があるか)。before_step_id が無ければ ([], [], False)。
    """
    cursor = await conn.execute("SELECT created_at, rowid FROM steps WHERE thread_id = ? AND id = ?", (thread_id, before_step_id))
    anchor = await cursor.fetchone()
    if anchor is None or limit <= 0:
        return [], [], False
    created_at, rowid = anchor
    prefix_len = max((len(p) for p in status_prefixes), default=1)
    where = (
        "thread_id = ? AND (created_at < ? OR (created_at = ? AND rowid < ?)) "
        "AND json_extract(data_json, '$.type') IN ('user_message', 'assistant_message', 'system_message')"
    )
    try:
        cursor = await conn.execute(
            f"SELECT id, json_extract(data_json, '$.type'), substr(json_extract(data_json, '$.output'), 1, ?) "
            f"FROM steps WHERE {where} ORDER BY created_at, rowid",
            (prefix_len, thread_id, created_at, created_at, rowid),
        )
        light = [{"id": r[0], "type": r[1], "output": r[2]} for r in await cursor.fetchall()]
        full_rows = None
    except aiosqlite.OperationalError as e:
        logger.warning("json_extract is not available; loading every step to find older messages: %s", e)
        cursor = await conn.execute(
            "SELECT data_json FROM steps WHERE thread_id = ? AND (created_at < ? OR (created_at = ? AND rowid < ?)) "
            "ORDER BY created_at, rowid",
            (thread_id, created_at, created_at, rowid),
        )
        full_rows = [json.loads(r[0]) for r in await cursor.fetchall()]
        light = full_rows
    candidates = [
        s
        for s in light
        if s.get("type") in MESSAGE_TYPES
        and not (s.get("type") == "assistant_message" and isinstance(s.get("output"), str) and s["output"].startswith(status_prefixes))
    ]
    has_more = len(candidates) > limit
    chosen = [s["id"] for s in candidates[-limit:]]
    by_id = {s.get("id"): s for s in full_rows} if full_rows is not None else await _load_steps_by_ids(conn, thread_id, chosen)
    messages = [by_id[i] for i in chosen if i in by_id]
    elements = await _load_elements_for_steps(conn, thread_id, {m.get("id") for m in messages})
    return messages, elements, has_more


async def get_thread_detail(
    conn: aiosqlite.Connection, thread_id: str, limits: DisplayLimits | None = None
) -> ThreadDict | None:
    """再開・表示に使う ThreadDict を組み立てる。

    "id" は必ず引数の thread_id をそのまま返す。frontend/src/chat の
    resume_thread ハンドラは thread.id が要求した thread_id と異なると
    window.location.href='/thread/<id>' へハードナビゲートする（このSPAには
    存在しないルート）ため、ここでズレると再開が壊れる。

    limits を渡すと、画面に描く分の Step（と、それに付いた要素）だけを返し、ツールの入出力の長い本文を切る
    （src/thread_display.py。長時間の処理をさせたスレッドの読み込みが重くならないように）。None なら全件。
    """
    cursor = await conn.execute(
        "SELECT owner, name, created_at, updated_at, metadata_json, tags_json FROM threads WHERE id = ?",
        (thread_id,),
    )
    row = await cursor.fetchone()
    if row is None:
        return None
    owner, name, created_at, _updated_at, metadata_json, tags_json = row

    if limits is not None and limits.trims:
        steps = await _load_display_steps(conn, thread_id, limits)
        elements = await _load_display_elements(conn, thread_id, {s.get("id") for s in steps})
    else:
        steps_cursor = await conn.execute(
            "SELECT data_json FROM steps WHERE thread_id = ? ORDER BY created_at, rowid", (thread_id,)
        )
        step_rows = await steps_cursor.fetchall()
        steps = [json.loads(r[0]) for r in step_rows]
        if limits is not None:
            steps = [cap_step_content(s, limits.max_step_chars) for s in steps]
        elements = await get_elements_for_thread(conn, thread_id)

    return {
        "id": thread_id,
        "createdAt": created_at,
        "name": name,
        "userId": owner,
        "userIdentifier": owner,
        "tags": json.loads(tags_json) if tags_json else None,
        "metadata": json.loads(metadata_json or "{}"),
        "steps": steps,
        "elements": elements,
    }


async def list_threads_summary(
    conn: aiosqlite.Connection, owner: str, limit: int = 30, before: str | None = None
) -> tuple[list[dict[str, Any]], str | None]:
    """サイドバー表示用の軽量な一覧（{id,name,updatedAt}のみ）を返す。

    before に渡した thread_id より後ろに並ぶものだけを返す
    （カーソルページネーション。フロントは戻り値の next_cursor を次回の
    before として渡す）。updated_at が同一時刻に揃うケース（短時間に複数
    スレッドが作成された場合。datetime.now() の分解能次第で起こりうる）に
    備え、rowid（挿入順）を副次キーにして順序を決定的にする。
    """
    params: list[Any] = [owner]
    query = "SELECT id, name, updated_at FROM threads WHERE owner = ?"
    if before:
        query += " AND (updated_at, rowid) < (SELECT updated_at, rowid FROM threads WHERE id = ?)"
        params.append(before)
    query += " ORDER BY updated_at DESC, rowid DESC LIMIT ?"
    params.append(limit + 1)

    cursor = await conn.execute(query, params)
    rows = await cursor.fetchall()
    has_more = len(rows) > limit
    rows = rows[:limit]
    items = [{"id": r[0], "name": r[1], "updatedAt": r[2]} for r in rows]
    next_cursor = items[-1]["id"] if has_more and items else None
    return items, next_cursor


async def upsert_step_row(conn: aiosqlite.Connection, step_dict: dict) -> None:
    """StepDict をそのまま JSON blob として保存する（正規化しない＝実装を軽く保つ）。

    紐づく thread 行が無ければ、直前で upsert_thread_stub 済みであること
    （呼び出し元の ChatThreadDataLayer.create_step/update_step 参照）。
    """
    step_id = step_dict["id"]
    thread_id = step_dict.get("threadId")
    created_at = step_dict.get("createdAt") or _now()
    await conn.execute(
        "INSERT INTO steps (id, thread_id, created_at, data_json) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(id) DO UPDATE SET thread_id = excluded.thread_id, "
        "created_at = excluded.created_at, data_json = excluded.data_json",
        (step_id, thread_id, created_at, _dumps(step_dict)),
    )
    await conn.commit()


async def delete_step_row(conn: aiosqlite.Connection, step_id: str) -> None:
    await conn.execute("DELETE FROM steps WHERE id = ?", (step_id,))
    await conn.commit()


_WINDOWS_RESERVED_CHARS_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
_WINDOWS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def _sanitize_filename_component(name: str) -> str:
    """ファイル名・ディレクトリ名の1要素として安全な文字列にする（パストラバーサル対策）。

    LLMやツールが渡す element.name/thread_id はディレクトリ区切りや `..` を
    含みうる。`Path(name).name` でディレクトリ部分を剥がし、それでも空・
    `.`/`..` になる場合は固定のフォールバック名にする。さらにWindowsで
    ファイル名に使えない文字（`: * ? " < > |` 等）・予約デバイス名
    （CON/NUL/COM1 等）も無害な文字へ置き換える（本アプリはWindows環境で
    運用されるため、これを怠ると dest.write_bytes() が OSError で失敗し、
    要素の永続化が静かにスキップされる）。
    """
    candidate = Path(clean_surrogates(name)).name
    if not candidate or candidate in (".", ".."):
        return "file"
    candidate = _WINDOWS_RESERVED_CHARS_RE.sub("_", candidate)
    stem = candidate.split(".", 1)[0].upper()
    if stem in _WINDOWS_RESERVED_NAMES:
        candidate = f"_{candidate}"
    if len(candidate) > _MAX_FILENAME_CHARS:
        suffix = Path(candidate).suffix[:20]
        candidate = candidate[: _MAX_FILENAME_CHARS - len(suffix)].rstrip(" .") + suffix
    return candidate


async def _read_element_bytes(element: Any) -> bytes | None:
    """src/ui Element からバイト列を取り出す（path優先、次点でcontent）。

    element.url のみを持つ要素（外部URL）はローカルに実体が無いため None を返す
    （呼び出し元はファイル保存をスキップし、ElementDict のメタデータだけ保存する）。
    """
    path = getattr(element, "path", None)
    if path:
        try:
            return await asyncio.to_thread(Path(path).read_bytes)
        except OSError:
            logger.exception("Failed to read the element file: path=%s", path)
            return None
    content = getattr(element, "content", None)
    if isinstance(content, (bytes, bytearray)):
        return bytes(content)
    if isinstance(content, str):
        return content.encode("utf-8")
    return None


async def persist_element_file(
    conn: aiosqlite.Connection,
    elements_dir: Path,
    *,
    thread_id: str,
    element_id: str,
    name: str,
    content: bytes,
    mime: str | None,
    for_id: str | None,
    kind: str,
    extra_data: dict,
) -> Path:
    """要素の実体を data/elements/<thread_id>/<element_id>_<name> へ保存し、DB行をupsertする。

    provide_download/analyze_image(show_in_chat=True) の添付（kind="chainlit"、
    ChatThreadDataLayer.create_element 経由）と、回答本文への画像埋め込み
    （kind="inline"、app.py の _embed_local_images_as_session_urls 経由）の
    両方がこの関数を共有する。extra_data（ElementDict相当の辞書）の "url" を
    配信エンドポイントのURLへ書き換えてから data_json として保存する
    （Chainlit標準の chainlitKey はプロセスメモリ上の一時配信専用で
    スレッド再開・プロセス再起動に耐えないため使わない）。

    呼び出し元は事前に upsert_thread_stub 等でスレッド行の存在を保証しておくこと
    （steps テーブルと同じ FK 制約のため）。
    """
    thread_dir = elements_dir / _sanitize_filename_component(thread_id)
    dest = thread_dir / f"{element_id}_{_sanitize_filename_component(name)}"
    await asyncio.to_thread(thread_dir.mkdir, parents=True, exist_ok=True)
    await asyncio.to_thread(dest.write_bytes, content)

    data = dict(extra_data)
    data["url"] = f"/locohane/elements/{element_id}"
    created_at = _now()
    await conn.execute(
        "INSERT INTO elements (id, thread_id, for_id, kind, file_path, mime, created_at, data_json) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(id) DO UPDATE SET thread_id = excluded.thread_id, for_id = excluded.for_id, "
        "kind = excluded.kind, file_path = excluded.file_path, mime = excluded.mime, "
        "data_json = excluded.data_json",
        (element_id, thread_id, for_id, kind, str(dest), mime, created_at, _dumps(data)),
    )
    await conn.commit()
    return dest


async def upsert_element_meta(conn: aiosqlite.Connection, element_id: str, thread_id: str, for_id: str, data: dict) -> None:
    """実ファイルを持たない要素（url指定など）のメタデータのみをDBへ保存する。"""
    created_at = _now()
    await conn.execute(
        "INSERT INTO elements (id, thread_id, for_id, kind, file_path, mime, created_at, data_json) "
        "VALUES (?, ?, ?, 'chainlit', NULL, ?, ?, ?) "
        "ON CONFLICT(id) DO UPDATE SET thread_id = excluded.thread_id, for_id = excluded.for_id, "
        "file_path = NULL, mime = excluded.mime, data_json = excluded.data_json",
        (element_id, thread_id, for_id, data.get("mime"), created_at, _dumps(data)),
    )
    await conn.commit()


async def get_element_row(conn: aiosqlite.Connection, element_id: str, thread_id: str | None = None) -> dict | None:
    """要素1件のメタデータを取得する（配信エンドポイント・get_element の両方が使う）。"""
    if thread_id is not None:
        cursor = await conn.execute(
            "SELECT thread_id, file_path, mime, data_json FROM elements WHERE id = ? AND thread_id = ?",
            (element_id, thread_id),
        )
    else:
        cursor = await conn.execute(
            "SELECT thread_id, file_path, mime, data_json FROM elements WHERE id = ?", (element_id,)
        )
    row = await cursor.fetchone()
    if row is None:
        return None
    return {"thread_id": row[0], "file_path": row[1], "mime": row[2], "data": json.loads(row[3])}


async def delete_element_row(conn: aiosqlite.Connection, element_id: str, thread_id: str | None = None) -> None:
    """要素のDB行と実ファイルを削除する（ask_user_choice/ask_user_question のフォーム後片付け等）。"""
    row = await get_element_row(conn, element_id, thread_id)
    if row is None:
        return
    if thread_id is not None:
        await conn.execute("DELETE FROM elements WHERE id = ? AND thread_id = ?", (element_id, thread_id))
    else:
        await conn.execute("DELETE FROM elements WHERE id = ?", (element_id,))
    await conn.commit()
    if row["file_path"]:
        try:
            Path(row["file_path"]).unlink(missing_ok=True)
        except OSError:
            logger.warning("Failed to delete the element file: %s", row["file_path"], exc_info=True)


async def get_elements_for_thread(conn: aiosqlite.Connection, thread_id: str, kind: str = "chainlit") -> list[dict]:
    """get_thread_detail が使う、スレッドに紐づく要素一覧（ElementDictのリスト）。"""
    cursor = await conn.execute(
        "SELECT data_json FROM elements WHERE thread_id = ? AND kind = ? ORDER BY created_at", (thread_id, kind)
    )
    rows = await cursor.fetchall()
    return [json.loads(r[0]) for r in rows]


async def get_user_row(conn: aiosqlite.Connection, identifier: str) -> PersistedUser | None:
    cursor = await conn.execute("SELECT id, identifier, created_at FROM users WHERE identifier = ?", (identifier,))
    row = await cursor.fetchone()
    if row is None:
        return None
    return PersistedUser(id=row[0], identifier=row[1], createdAt=row[2])


async def create_user_row(conn: aiosqlite.Connection, user: User) -> PersistedUser:
    """id == identifier とする（別途opaque idを振る必要が無いため）。"""
    now = _now()
    await conn.execute(
        "INSERT INTO users (id, identifier, created_at, metadata_json) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(identifier) DO NOTHING",
        (user.identifier, user.identifier, now, _dumps(user.metadata or {})),
    )
    await conn.commit()
    persisted = await get_user_row(conn, user.identifier)
    assert persisted is not None
    return persisted


async def get_user_metadata(conn: aiosqlite.Connection, identifier: str) -> dict:
    """users 行の metadata_json を返す（行が無ければ空の dict）。"""
    cursor = await conn.execute("SELECT metadata_json FROM users WHERE identifier = ?", (identifier,))
    row = await cursor.fetchone()
    if row is None:
        return {}
    try:
        value = json.loads(row[0] or "{}")
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}


async def update_user_metadata(conn: aiosqlite.Connection, identifier: str, values: dict) -> None:
    """users 行の metadata_json へ values を統合する（行が無ければ作る。匿名モードの "anonymous" 等）。"""
    # 読んでから書くまでの間に別の設定の保存が割り込むと、片方が消える（save_thread と同じ）ため直列化する。
    lock = _user_metadata_locks.get(identifier)
    if lock is None:
        lock = _user_metadata_locks[identifier] = asyncio.Lock()
    async with lock:
        merged = await get_user_metadata(conn, identifier)
        merged.update(values)
        await conn.execute(
            "INSERT INTO users (id, identifier, created_at, metadata_json) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(identifier) DO UPDATE SET metadata_json = excluded.metadata_json",
            (identifier, identifier, _now(), _dumps(merged)),
        )
        await conn.commit()


# 削除したスレッドの ID を受け取り、スレッドDBの外にある同じスレッドのデータ（LangGraph の
# checkpoints.sqlite 等）を消す関数。app.py が渡す（このモジュールは checkpointer を知らない）。
OnThreadsDeleted = Callable[[list[str]], Awaitable[None]]


async def cleanup_old_threads(
    conn: aiosqlite.Connection,
    retention_days: int,
    elements_dir: Path | None = None,
    on_deleted: OnThreadsDeleted | None = None,
) -> int:
    """updated_at が retention_days より古いスレッド行を削除する（steps/elementsはCASCADE）。

    src/cleanup.py の cleanup_old_files と同じ「0以下で無効化」の約束を守る。
    elements_dir を渡した場合、削除した各スレッドの data/elements/<thread_id>/ も合わせて削除する
    （delete_thread_row と同じ孤児化防止）。on_deleted を渡した場合、削除したスレッドの ID で呼ぶ
    （app.py が LangGraph 側の checkpoints.sqlite から同じスレッドを消すのに使う）。

    Returns:
        削除したスレッド数。
    """
    if retention_days <= 0:
        return 0
    cutoff = datetime.now(timezone.utc).timestamp() - retention_days * 86400
    cutoff_iso = datetime.fromtimestamp(cutoff, tz=timezone.utc).isoformat()
    # 選ぶのと消すのを 1 文で行う。分けると、その間に更新された会話が、本体は残るのに添付と会話の状態だけ消える
    cursor = await conn.execute("DELETE FROM threads WHERE updated_at < ? RETURNING id", (cutoff_iso,))
    thread_ids = [row[0] for row in await cursor.fetchall()]
    await conn.commit()
    if thread_ids:
        logger.info("Deleted expired threads: %d", len(thread_ids))
        if elements_dir is not None:
            for thread_id in thread_ids:
                _remove_thread_elements_dir(elements_dir, thread_id)
        if on_deleted is not None:
            try:
                await on_deleted(thread_ids)
            except Exception:  # noqa: BLE001 - スレッド一覧の削除は済んでいる。次回以降の動作は止めない
                logger.warning("Failed to remove the deleted threads' other data", exc_info=True)
    return len(thread_ids)


async def run_cleanup_loop(
    conn: aiosqlite.Connection,
    retention_days: int | Callable[[], int],
    interval_hours: float,
    elements_dir: Path | None = None,
    on_deleted: OnThreadsDeleted | None = None,
) -> None:
    """src/cleanup.py の run_cleanup_loop と同じ形の常駐タスク。

    retention_days に関数を渡すと、削除のたびに呼んで日数を決める（設定ダッシュボードで別のインスタンスのメモリーを
    参照すると 1 日になる等、再起動せずに変わるもの。src/memory_reference.py）。そのときは 0 以下でも止めず、
    その回の削除だけを飛ばす。日数を数で渡して 0 以下なら即 return。
    """
    if not callable(retention_days) and retention_days <= 0:
        return
    interval_seconds = interval_hours * 3600
    while True:
        await asyncio.sleep(interval_seconds)
        try:
            days = retention_days() if callable(retention_days) else retention_days
            if days > 0:
                await cleanup_old_threads(conn, days, elements_dir, on_deleted)
        except Exception:  # noqa: BLE001 - 1回の失敗（ロック待ちの超過等）で以後の定期削除を止めない
            logger.warning("Failed to delete expired threads", exc_info=True)


class ChatThreadDataLayer(BaseDataLayer):
    """src/ui BaseDataLayer の薄いアダプタ。実処理は上記モジュール関数へ委譲する。"""

    def __init__(
        self,
        conn: aiosqlite.Connection,
        elements_dir: Path,
        display_limits: DisplayLimits | None = None,
        on_deleted: OnThreadsDeleted | None = None,
    ):
        """
        Args:
            on_deleted: スレッドを削除した後、その ID で呼ぶ（cleanup_old_threads と同じ。checkpoints も消すため）。
            display_limits: スレッドを開いたとき画面へ送る履歴の上限（get_thread）と、保存するツール等の Step の
                本文の文字数の上限（create_step。max_step_chars）。None なら全件・切らない。
        """
        self._conn = conn
        self._elements_dir = elements_dir
        self._display_limits = display_limits
        self._on_deleted = on_deleted

    async def get_user(self, identifier: str) -> PersistedUser | None:
        return await get_user_row(self._conn, identifier)

    async def create_user(self, user: User) -> PersistedUser | None:
        return await create_user_row(self._conn, user)

    async def delete_feedback(self, feedback_id: str) -> bool:
        return True

    async def upsert_feedback(self, feedback: Feedback) -> str:
        return feedback.id or str(uuid.uuid4())

    @queue_until_user_message()
    async def create_element(self, element) -> None:
        """要素（cl.Image/cl.File/cl.CustomElement等）の実体を data/elements/ へ永続化する。

        src/ui（src/ui/element.py の Element._create）はこれを
        asyncio.create_task() でfire-and-forget起動するだけで、ライブ表示自体は
        別途 session.persist_file() が担う（chainlit_key経由）。つまりここでの
        永続化はスレッド再開・プロセス再起動後の復元にのみ効き、送信直後の
        ライブ表示には影響しない。

        for_id が無い要素（どのメッセージにも付いていないもの）は永続化しない。
        """
        for_id = getattr(element, "for_id", None)
        if not for_id:
            return
        # 答えを待つ間だけの大きな要素（3D ビューア）は履歴に残さない（is_ephemeral_element）。
        if is_ephemeral_element(element):
            return
        thread_id = element.thread_id
        if not thread_id:
            return
        await upsert_thread_stub(self._conn, thread_id, _current_owner())

        content = await _read_element_bytes(element)
        element_dict = element.to_dict()
        if content is None:
            # url のみを持つ要素（外部URL）等。ファイルは保存せずメタデータだけ残す。
            await upsert_element_meta(self._conn, element.id, thread_id, for_id, element_dict)
            return
        try:
            await persist_element_file(
                self._conn,
                self._elements_dir,
                thread_id=thread_id,
                element_id=element.id,
                name=element.name,
                content=content,
                mime=element.mime,
                for_id=for_id,
                kind="chainlit",
                extra_data=element_dict,
            )
        except Exception:
            # src/ui が asyncio.create_task() でfire-and-forget呼び出しするため、
            # ここで捕捉し損ねると診断ログが一切残らないまま要素が消失する。
            # OSError（ファイルI/O）以外にaiosqlite.Error（DB書き込み）等も
            # 起こりうるため、ファイル/DBを問わず全例外を対象にする。
            logger.exception("Failed to persist the element file: id=%s", element.id)

    async def get_element(self, thread_id: str, element_id: str):
        row = await get_element_row(self._conn, element_id, thread_id)
        return row["data"] if row else None

    @queue_until_user_message()
    async def delete_element(self, element_id: str, thread_id: str | None = None) -> None:
        await delete_element_row(self._conn, element_id, thread_id)

    @queue_until_user_message()
    async def create_step(self, step_dict: dict) -> None:
        """StepDict を永続化する。

        保存系のメソッド（create_step/update_step/delete_step/create_element/
        delete_element）には `@queue_until_user_message()` を付ける。装飾し忘れると、ユーザーが1文字も送信して
        いない新規タブでも on_chat_start のウェルカムメッセージ等が即座に
        永続化され、「新規チャット」ボタンを押すたびに無題のスレッドが
        サイドバーに溜まり続けるバグになる（2026-08-19 実機で確認）。

        metadata.ephemeral_progress が立っている StepDict は永続化しない。
        src/tools.py の _push_background_job_progress/_push_dispatch_agent_progress
        がバックグラウンドジョブの実行中に一定間隔で送る「実行中です（経過N秒・
        job_id=xxx）。」等の進捗pushで、実行時点でしか意味を持たない。以前は
        他のメッセージ同様に全件永続化しており、スレッド再開（on_chat_resume）の
        たびに get_thread_detail が返す steps 経由でこの古い進捗表示がそのまま
        再生されてしまっていた（2026-08-21 ユーザー報告）。ライブ表示は
        cl.Message.send() 内の emitter.send_step 側で行われるため、ここで
        永続化をスキップしてもリアルタイム表示には影響しない。
        """
        if (step_dict.get("metadata") or {}).get("ephemeral_progress"):
            return
        # ツール等の Step の長い入出力は、表示に使う分（[ui] max_step_content_chars）だけ保存する
        # （全文は会話ログ [chat_log] と LangGraph の会話状態に残る。ここは画面の再生用）。
        if self._display_limits is not None:
            step_dict = cap_step_content(step_dict, self._display_limits.max_step_chars)
        thread_id = step_dict.get("threadId")
        if thread_id:
            await upsert_thread_stub(self._conn, thread_id, _current_owner())
        await upsert_step_row(self._conn, step_dict)

    @queue_until_user_message()
    async def update_step(self, step_dict: dict) -> None:
        # create_step も同じ @queue_until_user_message() ガードを持つため、
        # ここまで到達した時点（=ガードを通過済み）で呼べば二重にキューされる
        # ことはない（ガードはメソッド単位ではなく毎回のセッション状態を見る
        # だけなので、通過済みの呼び出しをさらに素通しするだけになる）。
        await self.create_step(step_dict)

    @queue_until_user_message()
    async def delete_step(self, step_id: str) -> None:
        await delete_step_row(self._conn, step_id)

    async def add_viewer_ai_log(self, thread_id: str, data: dict) -> None:
        """3D ビューアの AI とのやり取りを 1 件残す（モジュール関数 add_viewer_ai_log）。"""
        await add_viewer_ai_log(self._conn, thread_id, data)

    async def get_user_texts(self, thread_id: str) -> list[str]:
        """利用者がこの会話で書いた文（モジュール関数 get_user_texts）。"""
        return await get_user_texts(self._conn, thread_id)

    async def get_thread_author(self, thread_id: str) -> str:
        owner = await get_thread_owner(self._conn, thread_id)
        if owner is None:
            raise ValueError(f"Thread {thread_id} not found")
        return owner

    async def delete_thread(self, thread_id: str) -> None:
        await delete_thread_row(self._conn, thread_id, self._elements_dir)
        if self._on_deleted is not None:
            await self._on_deleted([thread_id])

    async def list_threads(self, pagination: Pagination, filters: ThreadFilter) -> PaginatedResponse[ThreadDict]:
        owner = filters.userId or ANONYMOUS_OWNER
        items, next_cursor = await list_threads_summary(self._conn, owner, pagination.first, pagination.cursor)
        # 一覧に Step は要らない（以前はスレッドごとに全 Step を読み、長いスレッドがあると一覧が重かった）。
        # 作成日時・metadata・tags はスレッドの行から読む（Step は読まない）。
        extra: dict[str, tuple[str | None, str | None, str | None]] = {}
        ids = [item["id"] for item in items]
        if ids:
            placeholders = ",".join("?" * len(ids))
            cursor = await self._conn.execute(
                f"SELECT id, created_at, metadata_json, tags_json FROM threads WHERE id IN ({placeholders})", ids
            )
            extra = {r[0]: (r[1], r[2], r[3]) for r in await cursor.fetchall()}
        threads: list[ThreadDict] = []
        for item in items:
            created_at, metadata_json, tags_json = extra.get(item["id"], (None, None, None))
            threads.append(
                {
                    "id": item["id"],
                    "createdAt": created_at or item["updatedAt"],
                    "name": item["name"],
                    "userId": owner,
                    "userIdentifier": owner,
                    "tags": json.loads(tags_json) if tags_json else None,
                    "metadata": json.loads(metadata_json or "{}"),
                    "steps": [],
                    "elements": [],
                }
            )
        return PaginatedResponse(
            pageInfo=PageInfo(hasNextPage=next_cursor is not None, startCursor=None, endCursor=next_cursor),
            data=threads,
        )

    async def get_thread(self, thread_id: str) -> ThreadDict | None:
        """画面へ送るスレッド（再開・再接続時の resume_thread、/locohane/threads/{id}）。表示に要る分だけ返す。"""
        return await get_thread_detail(self._conn, thread_id, self._display_limits)

    async def update_thread(
        self,
        thread_id: str,
        name: str | None = None,
        user_id: str | None = None,
        metadata: dict | None = None,
        tags: list[str] | None = None,
    ) -> None:
        owner = user_id or _current_owner()
        await save_thread(self._conn, thread_id, owner=owner, name=name, metadata=metadata, tags=tags)

    async def build_debug_url(self) -> str:
        return ""

    async def close(self) -> None:
        await self._conn.close()

    async def get_favorite_steps(self, user_id: str) -> list:
        return []
