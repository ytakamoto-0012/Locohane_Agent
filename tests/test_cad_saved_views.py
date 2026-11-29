"""3D ビューアのゼブラの「保存した設定」（src/cad/saved_views.py）のテスト。"""

from __future__ import annotations

import json

import pytest

from src.cad import saved_views


def _view(n: int = 0) -> dict:
    return {"version": 1, "frame": {"center": [0, 0, 0], "radius": 10}, "camera": {"zoom": n}, "zebra": {"stripes": 12}}


def test_save_list_overwrite_delete(tmp_path):
    assert saved_views.list_views(tmp_path, "alice") == []
    saved_views.save_view(tmp_path, "alice", "正面", _view(1), "part.step")
    views = saved_views.save_view(tmp_path, "alice", " 上 から ", _view(2), "")
    # 新しい順。名前の空白はまとめる。
    assert [v["name"] for v in views] == ["上 から", "正面"]
    assert views[1]["model"] == "part.step"
    # 同じ名前は置き換える（数は増えない）。
    views = saved_views.save_view(tmp_path, "alice", "正面", _view(3))
    assert len(views) == 2 and next(v for v in views if v["name"] == "正面")["view"]["camera"]["zoom"] == 3
    views = saved_views.delete_view(tmp_path, "alice", "正面")
    assert [v["name"] for v in views] == ["上 から"]
    # 無い名前を消しても何もしない。
    assert len(saved_views.delete_view(tmp_path, "alice", "無い")) == 1


def test_users_are_separate(tmp_path):
    saved_views.save_view(tmp_path, "alice", "a", _view())
    assert saved_views.list_views(tmp_path, "bob") == []
    assert (tmp_path / "alice.json").is_file()


@pytest.mark.parametrize("name", ["", "   ", "x" * (saved_views.MAX_NAME_CHARS + 1)])
def test_bad_name(tmp_path, name):
    with pytest.raises(ValueError):
        saved_views.save_view(tmp_path, "alice", name, _view())


def test_bad_view_and_owner(tmp_path):
    with pytest.raises(ValueError):
        saved_views.save_view(tmp_path, "alice", "a", "not a dict")
    with pytest.raises(ValueError):
        saved_views.save_view(tmp_path, "alice", "a", {"pad": "x" * saved_views.MAX_VIEW_BYTES})
    with pytest.raises(ValueError):
        saved_views.list_views(tmp_path, "../evil")


def test_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(saved_views, "MAX_VIEWS", 2)
    saved_views.save_view(tmp_path, "alice", "a", _view())
    saved_views.save_view(tmp_path, "alice", "b", _view())
    with pytest.raises(ValueError):
        saved_views.save_view(tmp_path, "alice", "c", _view())
    # 上限でも同じ名前の上書きはできる。
    saved_views.save_view(tmp_path, "alice", "a", _view(5))


def test_broken_file_is_read_as_empty(tmp_path):
    (tmp_path / "alice.json").write_text("{broken", encoding="utf-8")
    assert saved_views.list_views(tmp_path, "alice") == []
    saved_views.save_view(tmp_path, "alice", "a", _view())
    assert json.loads((tmp_path / "alice.json").read_text(encoding="utf-8"))["views"][0]["name"] == "a"
