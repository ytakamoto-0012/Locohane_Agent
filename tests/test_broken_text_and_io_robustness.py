"""壊れた文字・壊れたファイル・一時的な読み書きの失敗で、会話・保存・常駐タスクが止まらないことの回帰テスト。"""

from __future__ import annotations

import configparser
import json
import logging
import os
import struct
import subprocess
import sys

import pytest
from langchain_core.messages import HumanMessage

from evals import run_all
from evals.case_schema import parse_case
from src import cleanup, config, llm, memory, thread_store
from src.cad.stl_reader import StlError, read_stl
from src.config import LLMEndpoint
from src.llm import routing
from src.llm.chat_model import ChatLlamaCpp
from src.log_rotation import LineCountRotatingFileHandler
from src.surrogates import clean_surrogates, clean_surrogates_deep
from src.tools._file_tools_common import expand_braces, glob_regex
from src.tools._python_fs_guard import guarded_source
from src.tools.grep_tool import grep_search
from src.tools.thread_notes import _clean_topic
from src.tools.tool_node import _tool_error_text
from src.vector_db import ingest

LONE = "\ud83d"


# --- 片割れのサロゲート ---


def test_clean_surrogates_replaces_lone_and_joins_pairs():
    assert clean_surrogates(f"a{LONE}b") == "a\ufffdb"
    assert clean_surrogates("\ud83d\ude00") == "😀"
    value = {"k": ["そのまま", 1, None]}
    assert clean_surrogates_deep(value) is value  # 直す所が無ければ作り直さない
    assert clean_surrogates_deep({"k": [f"x{LONE}"]}) == {"k": ["x\ufffd"]}


def test_request_payload_has_no_lone_surrogates():
    model = ChatLlamaCpp(base_url="http://localhost:1/v1", api_key="dummy", model="m")
    payload = model._get_request_payload([HumanMessage(content=f"壊れた{LONE}文字")])
    json.dumps(payload["messages"], ensure_ascii=False).encode("utf-8")


@pytest.mark.asyncio
async def test_thread_store_accepts_lone_surrogates(tmp_path):
    conn = await thread_store.init_db(tmp_path / "threads.sqlite")
    try:
        await thread_store.upsert_thread_stub(conn, "t1", "user_a")
        await thread_store.rename_thread(conn, "t1", f"名前{LONE}")
        await thread_store.upsert_step_row(
            conn, {"id": "s1", "threadId": "t1", "output": f"本文{LONE}", "createdAt": "2026-01-01T00:00:00Z"}
        )
    finally:
        await conn.close()


def test_long_file_names_are_shortened_keeping_the_extension():
    name = thread_store._sanitize_filename_component("あ" * 300 + ".xlsx")
    assert len(name) <= 150 and name.endswith(".xlsx")


# --- メモリー ---


def test_memory_name_differing_only_in_case_is_the_same_memory(tmp_path):
    memory.create_memory(tmp_path, "Project_Rule", "説明", "project", "本文")
    assert memory.find_memory(tmp_path, "project_rule") is not None


def test_memory_write_failure_keeps_the_old_content(tmp_path, monkeypatch):
    path = tmp_path / "a.md"
    path.write_text("元の内容", encoding="utf-8")

    def _fail(*_a, **_k):
        raise PermissionError("in use")

    monkeypatch.setattr(memory, "replace_with_retry", _fail)
    with pytest.raises(PermissionError):
        memory._write_text(path, "新しい内容")
    assert path.read_text(encoding="utf-8") == "元の内容"
    assert [p.name for p in tmp_path.iterdir()] == ["a.md"]


# --- ログ・定期削除 ---


def test_log_handler_writes_lone_surrogates(tmp_path):
    handler = LineCountRotatingFileHandler(tmp_path, 100, True)
    try:
        handler.emit(logging.LogRecord("x", logging.INFO, "f", 1, f"壊れた{LONE}", None, None))
    finally:
        handler.close()
    [path] = tmp_path.glob("*.log")
    assert "壊れた" in path.read_text(encoding="utf-8")


def test_cleanup_failure_is_logged_and_does_not_escape(tmp_path):
    def _fail(*_a):
        raise OSError("network path not found")

    cleanup._run_once(_fail, tmp_path, 7, "*")
    assert cleanup.cleanup_old_files_in_subdirs(tmp_path / "missing", 7) == 0


# --- 接続先の継承 ---


@pytest.mark.asyncio
async def test_sub_does_not_inherit_an_endpoint_that_has_just_failed(monkeypatch):
    import time

    endpoints = tuple(LLMEndpoint(base_url=f"http://e{i}/v1", api_key="dummy", model="A") for i in range(2))
    session_id = f"test-inherit-cooldown-{id(endpoints)}"
    monkeypatch.setattr(routing, "_ENDPOINT_COOLDOWN_UNTIL", {})
    try:
        llm.set_current_session(session_id)
        picked = await llm._select_endpoint("main", endpoints, "priority_failover")
        routing._ENDPOINT_COOLDOWN_UNTIL[("sub", endpoints.index(picked))] = time.time() + 60
        other = await llm._select_endpoint("sub", endpoints, "priority_failover", inherit_from_role="main")
        assert other.base_url != picked.base_url
    finally:
        llm.forget_session(session_id)


# --- 設定 ---


def test_off_is_false_and_config_with_bom_is_readable(tmp_path):
    assert config._as_bool("off") is False and config._as_bool("on") is True
    path = tmp_path / "config.ini"
    text = config.DEFAULT_CONFIG_PATH.read_text(encoding="utf-8-sig")
    path.write_text(text, encoding="utf-8-sig")  # メモ帳の「UTF-8 (BOM 付き)」
    with pytest.raises(configparser.Error):
        configparser.ConfigParser(interpolation=None).read(path, encoding="utf-8")
    assert config.resolve_instances_root(path) is not None


# --- ファイル系ツール ---


def test_glob_helpers():
    assert expand_braces("*.{ts,tsx}") == ["*.ts", "*.tsx"]
    assert glob_regex("[]]a").match("]a")
    with pytest.raises(ValueError):
        glob_regex("[z-a]*")


def test_grep_brace_glob_bom_and_overlapping_context(tmp_path):
    (tmp_path / "a.ts").write_text("hit\nhit\nend\n", encoding="utf-8-sig")
    (tmp_path / "b.tsx").write_text("hit\n", encoding="utf-8")
    (tmp_path / "c.md").write_text("hit\n", encoding="utf-8")
    result = json.dumps(grep_search(tmp_path, "^hit", glob="*.{ts,tsx}", output_mode="content", context=1), ensure_ascii=False)
    assert "a.ts" in result and "b.tsx" in result and "c.md" not in result
    assert result.count("end") == 1


def test_future_import_works_behind_the_guard(tmp_path):
    source = guarded_source("GUARD = 1\n", '"""doc"""\nfrom __future__ import (\n    annotations,\n)\nimport sys\nprint(GUARD, sys._getframe().f_lineno)\n')
    path = tmp_path / "s.py"
    path.write_text(source, encoding="utf-8")
    proc = subprocess.run([sys.executable, str(path)], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    # 先頭の __future__ の1行・ガードの1行の後ろに、元の行数のまま続く
    assert proc.stdout.split() == ["1", "8"]


def test_thread_note_topic_is_one_line():
    assert _clean_topic(" 見出し\r\n 続き ") == "見出し 続き"


def test_unexpected_tool_exception_becomes_an_error_text():
    assert _tool_error_text(OSError("disk full")) == "Error: tool execution failed: OSError: disk full"


# --- ナレッジの取り込み ---


@pytest.mark.parametrize("workers", [1, 4])
def test_files_under_an_unreadable_folder_are_not_treated_as_deleted(tmp_path, monkeypatch, workers):
    shared, ok = tmp_path / "shared", tmp_path / "ok"
    shared.mkdir()
    ok.mkdir()
    (shared / "a.md").write_text("a", encoding="utf-8")
    known = [str(shared / "a.md"), str(ok / "gone.md")]
    real = os.scandir

    def _scandir(path="."):
        if os.path.normcase(os.fspath(path)) == os.path.normcase(str(shared)):
            raise PermissionError("network share is not available")
        return real(path)

    monkeypatch.setattr(ingest.os, "scandir", _scandir)
    scan = ingest.scan_source_files(tmp_path, True, (".md",), workers=workers, known=known)
    assert scan.missing(known) == [str(ok / "gone.md")]


# --- 評価 ---


def test_case_timeout_zero_means_no_limit(tmp_path):
    text = "id: a\ntarget: t\nturns: [やあ]\nexpect:\n  response_contains: [x]\n"
    assert parse_case(text, tmp_path / "a.yaml").timeout_seconds is None
    assert parse_case(text + "timeout_seconds: 0\n", tmp_path / "a.yaml").timeout_seconds == 0


def test_eval_result_line_may_contain_unicode_line_separators():
    line = json.dumps({"final_answer": "一\u2028二\x85三"}, ensure_ascii=False)
    stdout = f"log\n{line}".strip()
    assert json.loads(stdout.rsplit("\n", 1)[-1])["final_answer"] == "一\u2028二\x85三"
    assert 'stdout.rsplit("\\n", 1)[-1]' in open(run_all.__file__, encoding="utf-8").read()


# --- STL ---


def _binary_stl(triangles, tail=b"", header=b"solid x") -> bytes:
    body = b"".join(struct.pack("<12fH", 0, 0, 1, *[c for p in t for c in p], 0) for t in triangles)
    return header.ljust(80, b" ") + struct.pack("<I", len(triangles)) + body + tail


GOOD = ((0, 0, 0), (1, 0, 0), (0, 1, 0))
BAD = ((0, 0, 0), (float("nan"), 0, 0), (0, float("inf"), 0))


def test_stl_with_invalid_coordinates_and_trailing_data(tmp_path):
    path = tmp_path / "m.stl"
    path.write_bytes(_binary_stl([GOOD, BAD], tail=b"\0" * 7))
    assert len(read_stl(path).triangles) == 1
    path.write_bytes(_binary_stl([BAD]))
    with pytest.raises(StlError):
        read_stl(path)
