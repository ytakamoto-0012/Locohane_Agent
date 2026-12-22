"""スキルの配布（mcp_server/server.py）が、形式の崩れたスキル 1 つで起動しなくならないことのテスト。"""

from __future__ import annotations


def test_invalid_skill_is_skipped_with_a_warning(tmp_path, monkeypatch, capsys) -> None:
    from mcp_server import config, publish

    # server.py は import した時点で配布用のコピーを作る
    monkeypatch.setattr(publish, "SKILLS_SRC", [])
    monkeypatch.setattr(publish.build_publish_dir, "__defaults__", (tmp_path / "publish",))
    monkeypatch.setattr(config, "SERVER_NAME", "test")
    from mcp_server import server

    for name, text in {
        "good-skill": "---\nname: good-skill\ndescription: Works.\n---\nBody",
        "bad-skill": "no frontmatter",
    }.items():
        (tmp_path / name).mkdir()
        (tmp_path / name / "SKILL.md").write_text(text, encoding="utf-8")
    assert [s.name for s in server.load_skills(tmp_path)] == ["good-skill"]
    assert "bad-skill" in capsys.readouterr().err
