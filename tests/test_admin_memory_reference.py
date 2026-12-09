"""設定ダッシュボードの「メモリー」の、別のインスタンスのメモリーの参照の設定（admin/memories.py）のテスト。"""

from __future__ import annotations

import json
import types

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from admin import i18n as admin_i18n
from admin import instances as inst
from admin import memories
from src import memory_reference
from src.config import load_config


@pytest.fixture
def env(tmp_path, monkeypatch):
    root = tmp_path / "instances"
    for port, name in enumerate(("prod", "test")):
        (root / name).mkdir(parents=True)
        inst.write_instance(root, inst.InstanceMeta(name=name, display_name=name, app_port=18001 + port))
    monkeypatch.setenv("INSTANCES_DIR", str(root))
    monkeypatch.setenv("COMMON_DATA_DIR", str(tmp_path / "data" / "${instance}"))
    monkeypatch.delenv("MEMORY_DIR", raising=False)

    def loader(name):
        return load_config(overrides_path=root / name / "config_overrides.json", instance_name=name)

    app = FastAPI()
    app.add_middleware(admin_i18n.LanguageMiddleware)
    app.include_router(
        memories.build_router(
            require_login=lambda: "admin",
            require_csrf=lambda: None,
            instances_root=root,
            audit_log_path=tmp_path / "audit.log",
            client_ip=lambda _r: "127.0.0.1",
            config_loader=loader,
            backup_keep=2,
            llm_instance=lambda name: "llm-inst",
            model_factory=lambda config: types.SimpleNamespace(),
        )
    )
    return {"client": TestClient(app), "loader": loader, "audit": tmp_path / "audit.log"}


def test_set_and_clear_reference_from_dashboard(env):
    client = env["client"]
    data = client.get("/api/instances/test/memories").json()
    assert data["reference"]["instance"] == ""
    assert data["reference_candidates"] == ["prod"]

    res = client.put("/api/instances/test/memory-reference", json={"instance": "prod"})
    assert res.status_code == 200, res.text
    ref = res.json()["reference"]
    assert ref["instance"] == "prod" and ref["forced_retention_days"] == 1 and "error" not in ref

    cfg = env["loader"]("test")
    memory_reference.memory_root_for_thread(cfg, "t1")
    assert client.get("/api/instances/test/memories").json()["reference"]["sandboxes"] == 1
    res = client.post("/api/instances/test/memory-reference/clear-copies")
    assert res.json()["removed"] == 1

    assert client.put("/api/instances/test/memory-reference", json={"instance": ""}).status_code == 200
    assert memory_reference.read_setting(cfg) == ""
    actions = [json.loads(line)["action"] for line in env["audit"].read_text(encoding="utf-8").splitlines()]
    assert actions == ["memory_reference_set", "memory_reference_clear_copies", "memory_reference_set"]


def test_bad_reference_is_rejected(env):
    client = env["client"]
    res = client.put("/api/instances/test/memory-reference", json={"instance": "test"})
    assert res.status_code == 400
    assert "参照元にできません" in res.json()["detail"]
    res = client.put("/api/instances/test/memory-reference", json={"instance": "nope"}, headers={"X-Locohane-Lang": "en"})
    assert res.status_code == 400
    assert res.json()["detail"].startswith("Cannot use as the source")
