"""表示設定の画像に足した AI のアイコン（avatar.*。admin/settings_files.py）の書き込み・置き換え・削除。"""

import pytest

from admin import settings_files


def test_avatar_write_replaces_other_extension_and_delete(tmp_path):
    settings_dir = tmp_path / "settings"
    backups = tmp_path / "backups"
    assert settings_files.image_file(settings_dir, "avatar") is None

    assert settings_files.write_image(settings_dir, "avatar", "me.PNG", b"png", backups, 3) == "avatar.png"
    assert settings_files.image_file(settings_dir, "avatar") == "avatar.png"

    # 別の拡張子で上げ直すと、前のものは消える（フロントエンド・app.py は拡張子を順に探すため）。
    assert settings_files.write_image(settings_dir, "avatar", "me.webp", b"webp", backups, 3) == "avatar.webp"
    assert not (settings_dir / "avatar.png").exists()
    assert settings_files.image_file(settings_dir, "avatar") == "avatar.webp"

    settings_files.delete_file(settings_dir, "avatar", backups, 3)
    assert settings_files.image_file(settings_dir, "avatar") is None
    # 消したものはバックアップに残る
    assert any(backups.glob("settings_avatar_*"))


def test_avatar_rejects_unknown_extension_and_kind(tmp_path):
    with pytest.raises(settings_files.SettingsFileError):
        settings_files.write_image(tmp_path, "avatar", "me.exe", b"x", tmp_path / "b", 3)
    with pytest.raises(settings_files.SettingsFileError):
        settings_files.write_image(tmp_path, "banner", "me.png", b"x", tmp_path / "b", 3)


def test_avatar_upload_requires_an_instance(tmp_path, monkeypatch):
    """AI のアイコンはインスタンス専用（app.py は共通の表示設定の avatar.* を読まない）ので、共通の置き場には上げさせない。"""
    import base64

    from fastapi.testclient import TestClient

    from admin import server

    monkeypatch.setattr(server, "SETTINGS_DIR", tmp_path / "shared")
    monkeypatch.setattr(server, "SETTINGS_BACKUP_DIR", tmp_path / "backups")
    monkeypatch.setattr(server, "INSTANCES_ROOT", tmp_path / "instances")
    monkeypatch.setattr(server, "AUDIT_LOG_PATH", tmp_path / "admin_changes.log")
    monkeypatch.setattr(server, "_require_instance", lambda name: None)
    server.app.dependency_overrides[server.require_login] = lambda: "admin"
    server.app.dependency_overrides[server.require_csrf] = lambda: None
    try:
        client = TestClient(server.app)
        body = {"filename": "me.png", "content_base64": base64.b64encode(b"png").decode()}
        res = client.put("/api/settings/images/avatar", json=body)
        assert res.status_code == 400
        assert not (tmp_path / "shared").exists()
        # インスタンスを指定すれば置ける。共通の icon は従来どおり置ける。
        assert client.put("/api/settings/images/avatar", params={"instance": "default"}, json=body).status_code == 200
        assert client.put("/api/settings/images/icon", json=body).status_code == 200
    finally:
        server.app.dependency_overrides.pop(server.require_login, None)
        server.app.dependency_overrides.pop(server.require_csrf, None)
