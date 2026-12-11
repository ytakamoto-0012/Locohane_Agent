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
