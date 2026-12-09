"""別のインスタンスのメモリーの参照（[memory] reference_instance、src/config.py・src/memory_reference.py）のテスト。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src import memory
from src.config import load_config
from src.memory_reference import REFERENCE_MARKER, reference_info, sync_reference_snapshot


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
    monkeypatch.delenv("MEMORY_REFERENCE_INSTANCE", raising=False)
    return root


def _load(root: Path, name: str, overrides: dict | None = None):
    ov = root / name / "config_overrides.json"
    if overrides is not None:
        ov.write_text(json.dumps(overrides), encoding="utf-8")
    return load_config(overrides_path=ov, instance_name=name)


def test_without_reference_uses_own_memory_dir(instances, tmp_path):
    cfg = _load(instances, "test")
    assert cfg.memory_reference_instance == ""
    assert cfg.memory_reference_source is None
    assert cfg.memory_dir == (tmp_path / "data" / "test" / "memory").resolve()
    assert sync_reference_snapshot(cfg) is None
    assert reference_info(cfg) is None


def test_reference_copies_source_and_discards_local_changes(instances, tmp_path):
    prod = _load(instances, "prod")
    memory.create_memory(prod.memory_dir, "deploy-steps", "how to deploy", "feedback", "run the script")
    cfg = _load(instances, "test", {"memory": {"reference_instance": "prod"}})
    assert cfg.memory_reference_instance == "prod"
    assert cfg.memory_reference_source == prod.memory_dir
    assert cfg.memory_dir == (tmp_path / "data" / "test" / "memory_reference").resolve()

    marker = sync_reference_snapshot(cfg)
    assert marker is not None and marker["instance"] == "prod" and marker["memories"] == 1
    assert memory.find_memory(cfg.memory_dir, "deploy-steps", None) is not None
    info = reference_info(cfg)
    assert info is not None and info["memories"] == 1 and info["copied_at"]

    # テストのインスタンスでの保存は写しにだけ入り、参照元には入らない。
    memory.create_memory(cfg.memory_dir, "test-only", "made during a test", "project", "x")
    assert memory.find_memory(prod.memory_dir, "test-only", None) is None
    # 次の起動で写し直すと、テストでの保存は消え、参照元の今の内容になる。
    memory.create_memory(prod.memory_dir, "new-in-prod", "added in production", "reference", "y")
    sync_reference_snapshot(cfg)
    assert memory.find_memory(cfg.memory_dir, "test-only", None) is None
    assert memory.find_memory(cfg.memory_dir, "new-in-prod", None) is not None
    assert (cfg.memory_dir / REFERENCE_MARKER).is_file()
    # 自分の本来のメモリーの置き場には触れない。
    own = (tmp_path / "data" / "test" / "memory").resolve()
    assert not own.exists() or not any(own.rglob("*.md"))


def test_reference_to_missing_or_self_instance_is_an_error(instances):
    with pytest.raises(ValueError, match="does not exist"):
        _load(instances, "test", {"memory": {"reference_instance": "nope"}})
    with pytest.raises(ValueError, match="itself"):
        _load(instances, "test", {"memory": {"reference_instance": "test"}})


def test_source_reference_is_not_followed(instances):
    # 参照元がさらに参照していても、参照元自身の memory_dir を写す（参照をたどらない・循環しない）。
    _load(instances, "prod", {"memory": {"reference_instance": "test"}})
    prod_own = load_config(
        overrides_path=instances / "prod" / "config_overrides.json", instance_name="prod", resolve_memory_reference=False
    ).memory_dir
    cfg = _load(instances, "test", {"memory": {"reference_instance": "prod"}})
    assert cfg.memory_reference_source == prod_own
