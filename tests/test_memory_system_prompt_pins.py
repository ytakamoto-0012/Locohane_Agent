"""「システムプロンプトに表示」の印の一覧（SYSTEM_PROMPT_PINS.json、src/memory.py）のテスト。

チャットを開くたびの render_system_prompt_memories が、全メモリーを読まずに印のあるものだけを読むこと、
印の付け外し・種類の変更・削除・一覧の欠落で一覧が正しく保たれることを確かめる。
"""

from __future__ import annotations

import json

import pytest

from src import memory


@pytest.fixture(autouse=True)
def _clear_policies(monkeypatch):
    monkeypatch.setattr(memory, "_POLICIES", {})


def _pins(root):
    return json.loads((root / memory._PINS_FILENAME).read_text(encoding="utf-8"))["paths"]


def _seed_many(root, count=30):
    for i in range(count):
        memory.create_memory(root, f"term-{i}", f"用語{i}", "glossary", f"説明{i}")
    memory.create_memory(root, "style", "文体", "feedback", "です・ます調で書く。")
    memory.create_memory(root, "mine", "自分の手順", "project", "金曜はデプロイしない。", owner="alice", visibility="shared")


def test_render_reads_only_pinned_files(tmp_path, monkeypatch):
    _seed_many(tmp_path)
    memory.set_in_system_prompt(tmp_path, [memory.read_memory(tmp_path, "style")], True)
    loaded = []
    original = memory._load

    def _counting_load(path, owner=None):
        loaded.append(path.name)
        return original(path, owner)

    monkeypatch.setattr(memory, "_load", _counting_load)
    block = memory.render_system_prompt_memories(tmp_path, viewer="alice")
    assert "です・ます調で書く。" in block
    assert loaded == ["style.md"]


def test_pins_follow_set_change_and_delete(tmp_path):
    _seed_many(tmp_path, 3)
    memory.set_in_system_prompt(tmp_path, [memory.read_memory(tmp_path, "mine", "alice")], True)
    assert _pins(tmp_path / memory.USERS_DIRNAME / "alice") == ["project/mine.md"]
    assert "金曜はデプロイしない。" in memory.render_system_prompt_memories(tmp_path, viewer="bob")

    # 種類を変えると一覧のパスも変わる（印は残る）。
    memory.change_memories(tmp_path, [memory.read_memory(tmp_path, "mine", "alice")], memory_type="reference")
    assert _pins(tmp_path / memory.USERS_DIRNAME / "alice") == ["reference/mine.md"]
    assert "金曜はデプロイしない。" in memory.render_system_prompt_memories(tmp_path, viewer="alice")

    memory.set_in_system_prompt(tmp_path, [memory.read_memory(tmp_path, "mine", "alice")], False)
    assert _pins(tmp_path / memory.USERS_DIRNAME / "alice") == []
    assert memory.render_system_prompt_memories(tmp_path, viewer="alice") == "(none)"

    memory.set_in_system_prompt(tmp_path, [memory.read_memory(tmp_path, "style")], True)
    memory.delete_memory(tmp_path, "style")
    assert _pins(tmp_path) == []
    assert memory.render_system_prompt_memories(tmp_path, viewer="alice") == "(none)"


def test_missing_pins_file_is_rebuilt_once(tmp_path):
    _seed_many(tmp_path, 3)
    memory.set_in_system_prompt(tmp_path, [memory.read_memory(tmp_path, "style")], True)
    (tmp_path / memory._PINS_FILENAME).unlink()
    assert "です・ます調で書く。" in memory.render_system_prompt_memories(tmp_path)
    assert _pins(tmp_path) == ["feedback/style.md"]


def test_stale_or_tampered_entries_are_ignored(tmp_path):
    _seed_many(tmp_path, 1)
    outside = tmp_path / "outside.md"
    outside.write_text("---\nname: x\ndescription: x\ntype: feedback\nin_system_prompt: true\n---\n\nleak\n", encoding="utf-8")
    (tmp_path / memory._PINS_FILENAME).write_text(
        json.dumps({"version": 1, "paths": ["../outside.md", "feedback/gone.md", "feedback/style.md"]}), encoding="utf-8"
    )
    # style は一覧にあるが印が無い・gone は無い・外を指すものは読まない。
    assert memory.render_system_prompt_memories(tmp_path) == "(none)"


def test_other_users_private_pinned_memory_stays_hidden(tmp_path):
    memory.create_memory(tmp_path, "note", "個人メモ", "project", "非公開の内容", owner="bob", visibility="private")
    memory.set_in_system_prompt(tmp_path, [memory.read_memory(tmp_path, "note", "bob")], True)
    assert memory.render_system_prompt_memories(tmp_path, viewer="alice") == "(none)"
    assert "非公開の内容" in memory.render_system_prompt_memories(tmp_path, viewer="bob")
