"""メモリーの一覧（カタログ、src/memory.py の _Catalog）と「システムプロンプトに表示」のテスト。

検索・一覧・チャットを開くたびに全ファイルを読み直さず、変わったファイルだけを読み直すこと、手での書き換え・
別のプロセスの書き込み・削除がすぐ反映されること、読み込んだ内容が users/_catalog/ に残り次の起動で使われること、
印の付け外し・種類の変更・削除で「システムプロンプトに表示」が正しく保たれることを確かめる。
"""

from __future__ import annotations

import pytest

from src import memory


@pytest.fixture(autouse=True)
def _clear_policies(monkeypatch):
    monkeypatch.setattr(memory, "_POLICIES", {})
    monkeypatch.setattr(memory, "_CATALOGS", {})


def _seed_many(root, count=30):
    for i in range(count):
        memory.create_memory(root, f"term-{i}", f"用語{i}", "glossary", f"説明{i}")
    memory.create_memory(root, "style", "文体", "feedback", "です・ます調で書く。")
    memory.create_memory(root, "mine", "自分の手順", "project", "金曜はデプロイしない。", owner="alice", visibility="shared")


def _counting(monkeypatch):
    loaded: list[str] = []
    original = memory._load_uncached

    def _count(path, owner=None):
        loaded.append(path.name)
        return original(path, owner)

    monkeypatch.setattr(memory, "_load_uncached", _count)
    return loaded


def test_unchanged_files_are_not_read_again(tmp_path, monkeypatch):
    _seed_many(tmp_path)
    memory.all_memories(tmp_path)
    # 書いたばかりのファイルは次も読み直すので、時刻を戻して「古い」ファイルにする。
    monkeypatch.setattr(memory, "_RACY_NS", 0)
    memory._catalog(tmp_path).swept_at = 0.0
    memory.all_memories(tmp_path)
    loaded = _counting(monkeypatch)
    assert len(memory.list_memories(tmp_path, viewer="alice")) == 32
    assert memory.search_memories(tmp_path, "デプロイ", viewer="bob")[0].name == "mine"
    assert loaded == []
    # 手で書き換えたファイル・足したファイル・消したファイルは、次の呼び出しで反映される（そのファイルだけ読む）。
    (tmp_path / "feedback" / "style.md").write_text("---\nname: style\ndescription: 文体\ntype: feedback\n---\n\nである調で書く。\n", encoding="utf-8")
    (tmp_path / "glossary" / "term-0.md").unlink()
    assert memory.read_memory(tmp_path, "style").content == "である調で書く。"
    assert memory.find_memory(tmp_path, "term-0") is None
    assert loaded == ["style.md"]


def test_catalog_is_saved_and_used_after_a_restart(tmp_path, monkeypatch):
    _seed_many(tmp_path, 5)
    monkeypatch.setattr(memory, "_RACY_NS", 0)
    cat = memory._catalog(tmp_path)
    cat.swept_at = 0.0
    memory.all_memories(tmp_path)
    cat._save()
    assert (memory.catalog_dir(tmp_path) / memory._CATALOG_FILENAME).is_file()
    # 別のプロセス（本体の再起動後）に見立てて、プロセスの中の一覧を捨てる。
    monkeypatch.setattr(memory, "_CATALOGS", {})
    loaded = _counting(monkeypatch)
    assert len(memory.all_memories(tmp_path)) == 7
    assert loaded == []
    # カタログの置き場は所有者として数えない。
    assert memory.list_owners(tmp_path) == ["alice"]


def test_broken_catalog_file_is_ignored(tmp_path, monkeypatch):
    _seed_many(tmp_path, 2)
    cdir = memory.catalog_dir(tmp_path)
    cdir.mkdir(parents=True, exist_ok=True)
    (cdir / memory._CATALOG_FILENAME).write_bytes(b"not a pickle")
    monkeypatch.setattr(memory, "_CATALOGS", {})
    assert len(memory.all_memories(tmp_path)) == 4


def test_render_uses_only_pinned_memories(tmp_path):
    _seed_many(tmp_path)
    memory.set_in_system_prompt(tmp_path, [memory.read_memory(tmp_path, "style")], True)
    assert [m.name for m in memory.pinned_memories(tmp_path)] == ["style"]
    block = memory.render_system_prompt_memories(tmp_path, viewer="alice")
    assert "です・ます調で書く。" in block and "説明1" not in block


def test_pins_follow_set_change_and_delete(tmp_path):
    _seed_many(tmp_path, 3)
    memory.set_in_system_prompt(tmp_path, [memory.read_memory(tmp_path, "mine", "alice")], True)
    assert "金曜はデプロイしない。" in memory.render_system_prompt_memories(tmp_path, viewer="bob")

    # 種類を変えても印は残る。
    memory.change_memories(tmp_path, [memory.read_memory(tmp_path, "mine", "alice")], memory_type="reference")
    assert [m.path.parent.name for m in memory.pinned_memories(tmp_path)] == ["reference"]
    assert "金曜はデプロイしない。" in memory.render_system_prompt_memories(tmp_path, viewer="alice")

    memory.set_in_system_prompt(tmp_path, [memory.read_memory(tmp_path, "mine", "alice")], False)
    assert memory.render_system_prompt_memories(tmp_path, viewer="alice") == "(none)"

    memory.set_in_system_prompt(tmp_path, [memory.read_memory(tmp_path, "style")], True)
    memory.delete_memory(tmp_path, "style")
    assert memory.render_system_prompt_memories(tmp_path, viewer="alice") == "(none)"


def test_hand_edited_pin_is_picked_up_and_files_outside_are_ignored(tmp_path):
    _seed_many(tmp_path, 1)
    (tmp_path / "outside.md").write_text("---\nname: x\ndescription: x\ntype: feedback\nin_system_prompt: true\n---\n\nleak\n", encoding="utf-8")
    assert memory.render_system_prompt_memories(tmp_path) == "(none)"
    path = tmp_path / "feedback" / "style.md"
    path.write_text(path.read_text(encoding="utf-8").replace("type: feedback\n", "type: feedback\nin_system_prompt: true\n"), encoding="utf-8")
    assert "です・ます調で書く。" in memory.render_system_prompt_memories(tmp_path)


def test_other_users_private_pinned_memory_stays_hidden(tmp_path):
    memory.create_memory(tmp_path, "note", "個人メモ", "project", "非公開の内容", owner="bob", visibility="private")
    memory.set_in_system_prompt(tmp_path, [memory.read_memory(tmp_path, "note", "bob")], True)
    assert memory.render_system_prompt_memories(tmp_path, viewer="alice") == "(none)"
    assert "非公開の内容" in memory.render_system_prompt_memories(tmp_path, viewer="bob")


def test_snapshot_sandbox_overlays_writes_and_hides_deletes(tmp_path):
    source = tmp_path / "source"
    sandbox = tmp_path / "sandbox"
    _seed_many(source, 3)
    memory.set_in_system_prompt(source, [memory.read_memory(source, "style")], True)
    assert memory.create_snapshot(source, sandbox) == 5
    assert not (sandbox / "feedback" / "style.md").exists()
    assert [m.name for m in memory.all_memories(sandbox)] == [m.name for m in memory.all_memories(source)]
    assert "です・ます調で書く。" in memory.render_system_prompt_memories(sandbox)

    # 写しでの保存・更新・削除・印の付け外しは写しにだけ入り、参照元は変わらない。
    memory.create_memory(sandbox, "new-one", "テストで追加", "project", "x")
    memory.update_memory(sandbox, "term-0", "書き換えた")
    memory.delete_memory(sandbox, "term-1")
    memory.change_memories(sandbox, [memory.read_memory(sandbox, "mine", "alice")], memory_type="reference")
    memory.set_in_system_prompt(sandbox, [memory.read_memory(sandbox, "style")], False)
    assert memory.read_memory(sandbox, "term-0").content == "書き換えた"
    assert memory.find_memory(sandbox, "term-1") is None
    assert memory.read_memory(sandbox, "mine", "alice").path.parent.name == "reference"
    assert memory.render_system_prompt_memories(sandbox) == "(none)"
    assert memory.find_memory(source, "new-one") is None
    assert memory.read_memory(source, "term-0").content == "説明0"
    assert memory.find_memory(source, "term-1") is not None
    assert memory.read_memory(source, "mine", "alice").path.parent.name == "project"
    assert "です・ます調で書く。" in memory.render_system_prompt_memories(source)
    # 参照元があとで変わっても、写しは固定した時点のまま。
    memory.create_memory(source, "later", "あとで追加", "project", "y")
    assert memory.find_memory(sandbox, "later") is None
    # 消したものを同じ名前で作り直せる。プロセスの中の一覧を捨てても（再起動後）同じ内容になる。
    memory.create_memory(sandbox, "term-1", "作り直した", "glossary", "z")
    before = [(m.name, m.owner, m.content) for m in memory.all_memories(sandbox)]
    memory.forget_catalog(sandbox)
    assert [(m.name, m.owner, m.content) for m in memory.all_memories(sandbox)] == before


def test_catalog_dir_is_always_guarded_even_before_it_exists(tmp_path):
    # users/_catalog/ が作られる前でも、Python の実行等の書き込みガードの対象にする（pickle を置かせない）。
    from types import SimpleNamespace

    from src import skill_drafts

    root = tmp_path / "memory"
    config = SimpleNamespace(memory_dir=root, skill_draft_dir=None, skill_other_users_drafts="hidden")
    assert (root / "users" / "_catalog").resolve() in skill_drafts.unreadable_dirs(config, "bob")


def test_catalog_name_is_not_a_memory_owner(tmp_path):
    import pytest

    with pytest.raises(ValueError):
        memory.scope_root(tmp_path, "_catalog")


def test_reread_keeps_same_memory_object(tmp_path):
    root = tmp_path / "memory"
    memory.create_memory(root, "alpha", "first", "user", "body")
    first = memory.find_memory(root, "alpha")
    # 書いた直後（時刻を確定していない間）に読み直しても、中身が同じなら同じオブジェクト。
    assert memory.find_memory(root, "alpha") is first
