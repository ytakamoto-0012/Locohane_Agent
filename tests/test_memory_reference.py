"""別のインスタンスのメモリーの参照（テスト用。src/memory_reference.py）のテスト。

参照中は会話スレッドごとに参照元の写し（スナップショット）を使い、スレッドでの保存・更新は写しにだけ入る。
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from src import memory, memory_reference
from src.config import load_config


@pytest.fixture
def instances(tmp_path, monkeypatch):
    """instances/（prod・test）と、データの置き場を tmp に作る。"""
    root = tmp_path / "instances"
    for name in ("prod", "test"):
        (root / name).mkdir(parents=True)
        (root / name / "instance.json").write_text(json.dumps({"name": name}), encoding="utf-8")
    monkeypatch.setenv("INSTANCES_DIR", str(root))
    monkeypatch.setenv("COMMON_DATA_DIR", str(tmp_path / "data" / "${instance}"))
    monkeypatch.delenv("MEMORY_DIR", raising=False)
    return root


def _load(root: Path, name: str):
    return load_config(overrides_path=root / name / "config_overrides.json", instance_name=name)


def test_without_reference_uses_own_memory_dir(instances):
    cfg = _load(instances, "test")
    assert memory_reference.read_setting(cfg) == ""
    assert memory_reference.active_source(cfg) is None
    assert memory_reference.memory_root_for_thread(cfg, "t1") == Path(cfg.memory_dir)
    assert memory_reference.effective_thread_retention_days(cfg) == cfg.thread_store_retention_days
    info = memory_reference.reference_info(cfg)
    assert info["instance"] == "" and info["sandboxes"] == 0


def test_setting_errors(instances):
    cfg = _load(instances, "test")
    with pytest.raises(ValueError, match="does not exist"):
        memory_reference.write_setting(cfg, "nope")
    with pytest.raises(ValueError, match="own memory"):
        memory_reference.write_setting(cfg, "test")
    with pytest.raises(ValueError, match="not an instance name"):
        memory_reference.write_setting(cfg, "../prod")
    assert memory_reference.read_setting(cfg) == ""


def test_thread_copy_isolates_writes_and_is_fixed_at_first_use(instances):
    prod = _load(instances, "prod")
    memory.create_memory(prod.memory_dir, "deploy-steps", "how to deploy", "feedback", "run the script")
    cfg = _load(instances, "test")
    memory_reference.write_setting(cfg, "prod")
    # 設定はすぐ効く（再起動不要）。参照中はスレッドの保持期間を 1 日にする。
    assert memory_reference.read_setting(cfg) == "prod"
    assert memory_reference.effective_thread_retention_days(cfg) == memory_reference.FORCED_RETENTION_DAYS

    root_a = memory_reference.memory_root_for_thread(cfg, "thread-a")
    root_b = memory_reference.memory_root_for_thread(cfg, "thread-b")
    assert root_a != root_b
    assert root_a.parent == memory_reference.sandbox_base(cfg)
    assert memory.find_memory(root_a, "deploy-steps", None) is not None

    # スレッド a での保存・削除は a の写しにだけ入る（参照元・スレッド b・自分のメモリーは変わらない）。
    memory.create_memory(root_a, "test-only", "made during a test", "project", "x")
    memory.delete_memory(root_a, "deploy-steps", None)
    assert memory.find_memory(root_a, "test-only", None) is not None
    assert memory.find_memory(root_a, "deploy-steps", None) is None
    assert memory.find_memory(prod.memory_dir, "test-only", None) is None
    assert memory.find_memory(prod.memory_dir, "deploy-steps", None) is not None
    assert memory.find_memory(root_b, "test-only", None) is None
    assert memory.find_memory(root_b, "deploy-steps", None) is not None
    assert not any(Path(cfg.memory_dir).rglob("*.md")) if Path(cfg.memory_dir).exists() else True

    # 参照元のあとからの変更は、作り済みの写しには入らない（最初に使った時点で固定）。新しいスレッドには入る。
    memory.create_memory(prod.memory_dir, "new-in-prod", "added later", "reference", "y")
    again = memory_reference.memory_root_for_thread(cfg, "thread-a")
    assert again == root_a
    assert memory.find_memory(root_a, "test-only", None) is not None
    assert memory.find_memory(root_a, "new-in-prod", None) is None
    root_c = memory_reference.memory_root_for_thread(cfg, "thread-c")
    assert memory.find_memory(root_c, "new-in-prod", None) is not None

    # 写しはスレッドの削除で消える。
    assert memory_reference.remove_sandboxes(cfg, ["thread-a"]) == 1
    assert not root_a.exists()
    assert memory_reference.reference_info(cfg)["sandboxes"] == 2


def test_changing_or_clearing_the_source_removes_copies(instances):
    cfg = _load(instances, "test")
    memory_reference.write_setting(cfg, "prod")
    root = memory_reference.memory_root_for_thread(cfg, "t1")
    assert root.is_dir()
    memory_reference.write_setting(cfg, "prod")  # 同じ値なら消さない
    assert root.is_dir()
    memory_reference.write_setting(cfg, "")
    assert not root.exists()
    assert memory_reference.read_setting(cfg) == ""
    assert memory_reference.memory_root_for_thread(cfg, "t1") == Path(cfg.memory_dir)
    assert memory_reference.effective_thread_retention_days(cfg) == cfg.thread_store_retention_days


def test_cleanup_removes_stale_copies(instances):
    cfg = _load(instances, "test")
    memory_reference.write_setting(cfg, "prod")
    old = memory_reference.memory_root_for_thread(cfg, "old")
    fresh = memory_reference.memory_root_for_thread(cfg, "fresh")
    past = time.time() - (memory_reference.FORCED_RETENTION_DAYS + 2) * 86400
    os.utime(old / memory_reference.SANDBOX_META_FILENAME, (past, past))
    assert memory_reference.cleanup_sandboxes(cfg) == 1
    assert not old.exists() and fresh.is_dir()
    # 参照をやめたあとに残っていたものはすべて消す。
    memory_reference.setting_path(cfg).unlink()
    memory_reference._SETTING_CACHE.clear()
    assert memory_reference.cleanup_sandboxes(cfg) == 1
    assert not fresh.exists()


def test_protected_dirs_cover_copies_and_source(instances):
    prod = _load(instances, "prod")
    cfg = _load(instances, "test")
    assert memory_reference.protected_dirs(cfg) == [memory_reference.sandbox_base(cfg).resolve()]
    memory_reference.write_setting(cfg, "prod")
    dirs = memory_reference.protected_dirs(cfg)
    assert Path(prod.memory_dir).resolve() in dirs


def test_bind_thread_root_is_used_by_memory_tools(instances):
    from src.tools import memory_tools

    cfg = _load(instances, "test")
    memory_reference.write_setting(cfg, "prod")
    root = memory_reference.memory_root_for_thread(cfg, "t1")
    memory_reference.bind_thread_root(root)
    try:
        assert memory_tools._require_memory_root() == root
    finally:
        memory_reference.bind_thread_root(None)
