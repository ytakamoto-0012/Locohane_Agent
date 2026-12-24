"""設定ダッシュボードが、壊れたデータや記号を含む値で止まらない・値を変えてしまわないことの回帰テスト。"""

from __future__ import annotations

import os
import threading
import zipfile
from collections import deque
from pathlib import Path

import pytest

from admin import assistant, audit, env_files, knowledge
from admin import instances as inst

CONFIG_INI_PATH = Path(__file__).resolve().parent.parent / "config.ini"


@pytest.mark.parametrize("password", ["a\\b", "end\\", "it's", "${HOME}", "$x", 'q"\\"', "日本語\\\\"])
def test_password_with_escapes_roundtrips(tmp_path, password):
    env = tmp_path / ".env"
    env_files.write_users(env, {"user_a": password, "user_b": "next"})
    assert env_files.read_users(env) == {"user_a": password, "user_b": "next"}


@pytest.mark.parametrize("value", ["C:\\data\\", "C:\\new\\table", "a'b\\c"])
def test_extra_var_with_backslashes_roundtrips(tmp_path, value):
    env = tmp_path / ".env"
    env_files.write_extra_var(env, "DATA_DIR", value)
    env_files.write_extra_var(env, "NEXT", "1")
    values = env_files.read_values(env)
    assert values["DATA_DIR"] == value and values["NEXT"] == "1"


def test_extra_var_that_cannot_be_written_is_rejected(tmp_path):
    with pytest.raises(env_files.EnvFileError):
        env_files.write_extra_var(tmp_path / ".env", "DATA_DIR", " x\\")


def test_audit_log_with_broken_lines_is_readable(tmp_path):
    log = tmp_path / "audit.jsonl"
    audit.append(log, {"action": "a", "detail": "一\u2028二"})
    with log.open("ab") as f:
        f.write(b"[1]\n\xff\xfe broken\n")
    audit.append(log, {"action": "b", "detail": "\ud83d"})
    assert {e["action"] for e in audit.read_recent(log)} == {"a", "b"}


def test_long_past_answer_is_clipped_instead_of_rejected():
    message = assistant.ChatMessage(role="assistant", content="あ" * (assistant.MAX_MESSAGE_CHARS + 10))
    assert len(message.content) == assistant.MAX_MESSAGE_CHARS
    with pytest.raises(ValueError):
        assistant.ChatMessage(role="user", content="あ" * (assistant.MAX_MESSAGE_CHARS + 10))


def test_job_to_dict_while_samples_are_added():
    job = knowledge.IngestJob(collection="c", rebuild=False, actor="user_a")
    job._byte_samples = deque((float(i), i) for i in range(20000))
    stop = threading.Event()

    def _add():
        while not stop.is_set():
            job._byte_samples.append((0.0, 0))
            job._byte_samples.popleft()

    thread = threading.Thread(target=_add)
    thread.start()
    try:
        for _ in range(30):
            assert "_byte_samples" not in job.to_dict()
    finally:
        stop.set()
        thread.join()


def test_broken_instance_does_not_block_others(tmp_path, monkeypatch):
    monkeypatch.setenv("COMMON_DATA_DIR", str(tmp_path / "data" / "${instance}"))
    monkeypatch.delenv("LOCOHANE_INSTANCE", raising=False)
    root = tmp_path / "instances"
    inst.create_instance(root, CONFIG_INI_PATH, name="ok")
    (root / "bad").mkdir()
    (root / "bad" / "instance.json").write_text("{", encoding="utf-8")
    inst.create_instance(root, CONFIG_INI_PATH, name="new")
    assert inst.read_instance(root, "new").name == "new"
    assert [m.name for m in inst.readable_instances(root)] == ["new", "ok"]
    with pytest.raises(inst.InstanceError, match="bad"):
        inst.read_instance(root, "bad")
    assert not list(root.glob("*/*.tmp"))


def test_zip_accepts_files_older_than_1980(tmp_path):
    # admin/data_backup.py と archive-tools は strict_timestamps=False で書く
    old = tmp_path / "old.txt"
    old.write_text("x", encoding="utf-8")
    os.utime(old, (86400, 86400))
    with zipfile.ZipFile(tmp_path / "a.zip", "w", strict_timestamps=False) as zf:
        zf.write(old)
    root = Path(__file__).resolve().parent.parent
    for rel in ("admin/data_backup.py", "skills/archive-tools/scripts/create_archive.py"):
        assert "strict_timestamps=False" in (root / rel).read_text(encoding="utf-8")


def test_catalog_reads_config_with_bom(tmp_path):
    from admin import ini_catalog

    path = tmp_path / "config.ini"
    path.write_text(CONFIG_INI_PATH.read_text(encoding="utf-8-sig"), encoding="utf-8-sig")
    assert ini_catalog.parse_file(path).keys == ini_catalog.parse_file(CONFIG_INI_PATH).keys
