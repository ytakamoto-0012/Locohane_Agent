"""全体のコードチェックで見つけた不具合の回帰テスト（ツール・スキル・保存・取り込み・管理画面）。"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from docx import Document
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls
from langchain_core.messages import AIMessage, HumanMessage

import app
from admin import data_backup
from admin.skill_lab import promotion, themes
from src import path_memory, subagent, thread_store
from src.tools import _path_memory_helpers, _state, _subprocess_env
from src.tools import file_edit_tools as edit
from src.tools._file_tools_common import expand_braces, looks_binary, read_text_with_fallback
from src.tools._read_volume_guard import count_source_files
from src.tools.glob_tool import glob_search
from src.tools.grep_tool import grep_search
from src.tools.read_tool import read_file
from src.vector_db import extract, ingest

_ROOT = Path(__file__).resolve().parent.parent
_SKILLS = _ROOT / "skills"


def _script(skill: str, name: str, *args, env: dict | None = None) -> subprocess.CompletedProcess:
    base = {k: v for k, v in os.environ.items() if k != "AGENT_SRC_DIR"}
    return subprocess.run(
        [sys.executable, str(_SKILLS / skill / "scripts" / name), *map(str, args)],
        capture_output=True, text=True, encoding="utf-8", env=base | (env or {}), timeout=120,
    )


def _ok(proc: subprocess.CompletedProcess) -> str:
    assert proc.returncode == 0, proc.stderr
    return proc.stdout


def _junction(link: Path, target: Path) -> None:
    if sys.platform != "win32":
        os.symlink(target, link, target_is_directory=True)
    elif subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True).returncode:
        pytest.skip("ジャンクションを作れない環境です")


# --- 検索・読み取り・編集ツール ---


def test_nested_braces_are_fully_expanded():
    assert expand_braces("*.{ts,{js,jsx}}") == ["*.ts", "*.js", "*.jsx"]
    assert expand_braces("*.{a,a}") == ["*.a"]


def test_read_rejects_a_limit_below_one_and_glob_always_returns_something(tmp_path):
    (tmp_path / "a.txt").write_text("x\ny\n", encoding="utf-8")
    with pytest.raises(ValueError, match="limit"):
        read_file(tmp_path / "a.txt", limit=0)
    assert "a.txt" in json.dumps(glob_search(tmp_path, "*.txt", head_limit=0))


@pytest.mark.parametrize("encoding,bom", [("utf-16-le", b"\xff\xfe"), ("utf-16-be", b"\xfe\xff")])
def test_utf16_text_is_read_searched_edited_and_ingested(tmp_path, encoding, bom):
    path = tmp_path / "a.txt"
    path.write_bytes(bom + "品名,数量\r\nねじ,10\r\n".encode(encoding))
    assert not looks_binary(path)
    assert "ねじ" in read_text_with_fallback(path)
    assert "ねじ" in json.dumps(read_file(path), ensure_ascii=False)
    assert "品名" in json.dumps(grep_search(path, "^品名"), ensure_ascii=False)
    assert extract._decode_text(path.read_bytes()).startswith("品名")
    edit._edit_locked(path, "10", "20", False)
    assert path.read_bytes() == bom + "品名,数量\r\nねじ,20\r\n".encode(encoding)


def test_edit_keeps_the_newlines_of_untouched_lines(tmp_path, monkeypatch):
    monkeypatch.setattr(edit, "_register_path_memory", lambda *a, **k: None)
    path = tmp_path / "mixed.txt"
    path.write_bytes(b"a\r\nb\nc\r\nd\r\n")
    edit._edit_locked(path, "c\nd", "C\nD", False)
    assert path.read_bytes() == b"a\r\nb\nC\r\nD\r\n"


def test_count_source_files_does_not_follow_a_junction_to_its_parent(tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "a.pdf").write_bytes(b"x")
    before = count_source_files(tmp_path)
    _junction(tmp_path / "sub" / "loop", tmp_path)
    assert count_source_files(tmp_path) == before


def test_sandbox_dir_is_allowed_with_the_same_rule_as_the_script_lookup(tmp_path, monkeypatch):
    entry = SimpleNamespace(dir=tmp_path, allow_entries=frozenset({("s", "a.py")}))
    monkeypatch.setattr(_state, "_ALLOW_SANDBOX_DIRS", [entry])
    assert _subprocess_env._allowed_sandbox_dirs_for("s", "scripts/A.py") == [tmp_path]
    assert _subprocess_env._allowed_sandbox_dirs_for("s", "b.py") == []


def test_a_remade_media_file_can_be_loaded_again(tmp_path, monkeypatch):
    seen: list[str] = []
    module = sys.modules["src.tools.analyze_media"]
    monkeypatch.setattr(_state, "_LLM_CONFIG", SimpleNamespace(media_max_file_mb=1))
    monkeypatch.setattr(module, "resolve_readable_file", lambda *a, **k: (path, None))
    monkeypatch.setattr(module, "file_ref", lambda *a, **k: "")
    monkeypatch.setattr(module, "_record_and_check_duplicate", lambda _key, sig: sig in seen or bool(seen.append(sig)))
    path = tmp_path / "a.wav"
    path.write_bytes(b"1")

    def load() -> str:
        return module.analyze_media.invoke({"name": "analyze_media", "args": {"path": str(path)}, "id": "1", "type": "tool_call"}).content

    assert "already been loaded" not in load()
    assert "already been loaded" in load()
    later = path.stat().st_mtime_ns + 10**9
    os.utime(path, ns=(later, later))
    assert "already been loaded" not in load()


# --- パスメモリー ---


def test_path_token_next_to_japanese_is_resolved(monkeypatch):
    monkeypatch.setattr(
        _path_memory_helpers, "_resolve_path_memory_token", lambda v: (r"C:\a.png", None) if v == "@12" else (v, "error")
    )
    resolve = _path_memory_helpers._resolve_path_memory_tokens_in_text
    assert resolve("@12の画像") == r"C:\a.png の画像"
    assert resolve("画像@12を見て") == r"画像 C:\a.png を見て"
    for text in ("x@12.com", "a@12", "@12abc", "@99の画像"):
        assert resolve(text) == text


def test_path_registration_failure_does_not_lose_the_tool_result(tmp_path, monkeypatch):
    assert path_memory.register_many("t", ["C:\\a\\\ud800.txt", r"C:\a\b.txt"], tmp_path, 100) == [None, 1]

    def _full(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr(path_memory.os, "replace", _full)
    assert path_memory.register_many("t", [r"C:\a\c.txt"], tmp_path, 100) == [None]
    assert not list(tmp_path.rglob("*.tmp"))


# --- ナレッジの取り込み ---


@pytest.mark.parametrize("winerror", [53, 67])
def test_a_disconnected_share_is_not_treated_as_deleted(tmp_path, winerror):
    error = FileNotFoundError("network path was not found")
    error.winerror = winerror
    assert not ingest._is_gone(error, tmp_path)
    assert ingest._is_gone(FileNotFoundError("gone"), tmp_path)
    assert not ingest._is_gone(FileNotFoundError("gone"), tmp_path / "disconnected")


# --- 会話 ---


def test_blank_line_is_not_inserted_inside_a_code_block():
    text = "```\nx\n| a |\n```\n見出し\n| a |\n|---|"
    assert app._ensure_blank_line_before_tables(text) == "```\nx\n| a |\n```\n見出し\n\n| a |\n|---|"


def test_image_link_with_parentheses_or_angle_brackets_is_found():
    found = [m.group(2) for m in app._MARKDOWN_IMAGE_RE.finditer("![a](C:\\x\\図 (2).png) ![b](<C:\\x y.png>)")]
    assert found == ["C:\\x\\図 (2).png", "<C:\\x y.png>"]


@pytest.mark.asyncio
async def test_parallel_user_settings_are_all_kept(tmp_path):
    conn = await thread_store.init_db(tmp_path / "t.sqlite")
    try:
        await asyncio.gather(*(thread_store.update_user_metadata(conn, "u", {f"k{i}": i}) for i in range(10)))
        assert await thread_store.get_user_metadata(conn, "u") == {f"k{i}": i for i in range(10)}
    finally:
        await conn.close()


def test_control_characters_are_replaced_in_file_names():
    assert thread_store._WINDOWS_RESERVED_CHARS_RE.sub("_", "a\n\x01b") == "a__b"


# --- スキル ---


def test_docx_revisions_in_header_and_moves_are_counted_and_accepted(tmp_path):
    src, out, ops = tmp_path / "a.docx", tmp_path / "b.docx", tmp_path / "ops.json"
    doc = Document()
    attrs = 'w:id="{}" w:author="x" w:date="2026-01-01T00:00:00Z"'
    header = doc.sections[0].header.paragraphs[0]._p
    header.append(parse_xml(f"<w:ins {nsdecls('w')} {attrs.format(1)}><w:r><w:t>H</w:t></w:r></w:ins>"))
    body = doc.add_paragraph("本文")._p
    body.append(parse_xml(f"<w:moveFrom {nsdecls('w')} {attrs.format(2)}><w:r><w:t>OLD</w:t></w:r></w:moveFrom>"))
    body.append(parse_xml(f"<w:moveTo {nsdecls('w')} {attrs.format(3)}><w:r><w:t>NEW</w:t></w:r></w:moveTo>"))
    doc.save(src)
    ops.write_text(json.dumps([{"op": "accept_all_changes"}]), encoding="utf-8")
    _ok(_script("docx-edit", "edit_docx.py", src, "--ops-file", ops, "--output", out))
    with zipfile.ZipFile(out) as zf:
        xml = "".join(zf.read(n).decode("utf-8") for n in zf.namelist() if n.startswith(("word/document", "word/header")))
    assert "NEW" in xml and "OLD" not in xml and ">H<" in xml
    assert "<w:ins " not in xml and "w:move" not in xml


def test_docx_replace_with_null_deletes_the_text(tmp_path):
    src, ops = tmp_path / "a.docx", tmp_path / "ops.json"
    doc = Document()
    doc.add_paragraph("残す消す")
    doc.save(src)
    ops.write_text(json.dumps([{"op": "find_replace", "old_text": "消す", "new_text": None}]), encoding="utf-8")
    _ok(_script("docx-edit", "edit_docx.py", src, "--ops-file", ops))
    assert [p.text for p in Document(src).paragraphs] == ["残す"]


def test_docx_read_rejects_a_limit_below_one(tmp_path):
    doc = Document()
    doc.add_paragraph("a")
    doc.save(tmp_path / "a.docx")
    proc = _script("docx-read", "read_docx.py", tmp_path / "a.docx", "--limit", "-1")
    assert proc.returncode == 1 and "--limit" in proc.stderr


def test_pptx_duplicate_slide_accepts_null_insert_after(tmp_path):
    from pptx import Presentation

    src, out, ops = tmp_path / "a.pptx", tmp_path / "b.pptx", tmp_path / "ops.json"
    prs = Presentation()
    prs.slides.add_slide(prs.slide_layouts[0])
    prs.save(src)
    ops.write_text(json.dumps({"operations": [{"op": "duplicate_slide", "slide": 1, "insert_after": None}]}), encoding="utf-8")
    _ok(_script("pptx-edit", "edit_pptx.py", src, out, "--data-file", ops))
    assert len(Presentation(out).slides) == 2


def test_excel_range_on_another_sheet_is_not_a_circular_reference():
    code = (
        "import sys; sys.path.insert(0, sys.argv[1]); from read_excel import _formula_self_references as f; "
        "print(f('=SUM(Data!A1:B5)', 2, 5), f('=SUM(A1:B5)', 2, 5))"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code, str(_SKILLS / "excel-read" / "scripts")], capture_output=True, text=True, encoding="utf-8", timeout=120
    )
    assert _ok(proc).split() == ["False", "True"]


def test_archive_of_a_folder_with_a_junction_to_itself_stores_each_file_once(tmp_path):
    data = tmp_path / "data"
    (data / "sub").mkdir(parents=True)
    (data / "sub" / "a.txt").write_text("a", encoding="utf-8")
    _junction(data / "sub" / "loop", data)
    _ok(_script("archive-tools", "create_archive.py", tmp_path / "o.zip", data))
    with zipfile.ZipFile(tmp_path / "o.zip") as zf:
        assert [n for n in zf.namelist() if n.endswith("a.txt")] == ["data/sub/a.txt"]


def test_pdf_with_a_callout_and_a_cell_longer_than_a_page_is_created(tmp_path):
    long_text = "とても長い文章です。" * 600
    html = tmp_path / "a.html"
    html.write_text(
        f'<div class="callout"><p>{long_text}</p></div><table><tr><th>a</th></tr><tr><td>{long_text}</td></tr></table>', encoding="utf-8"
    )
    _ok(_script("pdf-tools", "create_pdf.py", tmp_path / "a.pdf", "--html-file", html))
    assert (tmp_path / "a.pdf").read_bytes().startswith(b"%PDF")


@pytest.mark.parametrize("description", ["集計: 売上をまとめる", "[社内] 集計 # 月次", "ふつうの説明。"])
def test_scaffolded_skill_is_readable_by_the_app(tmp_path, description):
    from src.skills import scan_skills

    (tmp_path / "official").mkdir()
    drafts = tmp_path / "drafts"
    drafts.mkdir()
    env = {"AGENT_SKILL_DRAFT_DIR": str(drafts), "AGENT_USER": "tanaka", "AGENT_OTHER_USERS_DRAFTS": "hidden",
           "AGENT_SKILL_ROOTS": str(tmp_path / "official"), "PYTHONIOENCODING": "utf-8"}
    _ok(_script("skill-creator", "scaffold_skill.py", "--name", "my-tool", "--description", description, env=env))
    assert [s.description for s in scan_skills([drafts / "tanaka"])] == [description]


# --- サブエージェント ---


@pytest.mark.asyncio
async def test_precompact_note_nudge_does_not_pile_up_in_the_history(monkeypatch):
    from test_subagent_context_management import _PRE_NOTE_MARKER, _FakeConfig, dummy_tool

    config = _FakeConfig()
    config.track_token_usage = True
    config.subagent_token_guard_enabled = True
    config.subagent_token_guard_soft_threshold = 100000
    config.subagent_token_guard_hard_threshold = 200000
    config.context_compaction_subagent_enabled = True
    config.context_compaction_subagent_pre_note_threshold = 1000
    config.context_compaction_subagent_keep_recent_iterations = 3
    config.context_compaction_subagent_min_messages_to_compact = 9999
    counts: list[int] = []

    class _Model:
        def bind_tools(self, tools, tool_choice=None):
            return self

        async def ainvoke(self, messages):
            counts.append(sum(isinstance(m, HumanMessage) and _PRE_NOTE_MARKER in str(m.content) for m in messages))
            if len(counts) >= 5:
                return AIMessage(content="調べた結果をまとめました。対象のファイルは3件あり、すべて確認済みです。")
            msg = AIMessage(content="", tool_calls=[{"name": dummy_tool.name, "args": {"x": f"{len(counts)}"}, "id": f"c{len(counts)}"}])
            msg.usage_metadata = {"input_tokens": 1500, "output_tokens": 0, "total_tokens": 1500}
            return msg

    async def _build(config, role):
        return _Model()

    monkeypatch.setattr(subagent, "build_model", _build)
    await subagent.run_subagent(task="t", tools=[dummy_tool], system_prompt="s", config=config, max_iterations=8)
    assert counts[0] == 0 and max(counts) == 1


# --- 管理画面 ---


def test_skill_lab_text_check_allows_a_character_cut_at_the_boundary(tmp_path):
    path = tmp_path / "a.md"
    path.write_bytes(("aa" + "あ" * 3000).encode("utf-8"))
    assert themes._is_text(path)
    path.write_bytes(b"a\xe3\x81")
    assert not themes._is_text(path)


@pytest.mark.parametrize("content", ["{broken", "[]", "\udcff"])
def test_a_broken_draft_history_does_not_block_importing(tmp_path, content):
    meta = tmp_path / promotion.DRAFT_META_FILENAME
    meta.write_bytes(content.encode("utf-8", "surrogateescape"))
    promotion.mark_imported(tmp_path, "theme1")
    assert json.loads(meta.read_text(encoding="utf-8"))["lab"]["theme_id"] == "theme1"


def test_backup_that_could_not_start_does_not_stay_running(tmp_path, monkeypatch):
    runner = data_backup.BackupManager(
        config_ini_path=tmp_path / "config.ini", instances_root=tmp_path, loader=lambda name: None, audit_log_path=tmp_path / "audit.log"
    )
    runner.settings = lambda: (SimpleNamespace(dest_dir="d"), {})
    monkeypatch.setattr(data_backup, "collect_sources", lambda *a: ([], []))
    monkeypatch.setattr(data_backup, "check_dest", lambda *a: None)

    def _locked(*_a):
        raise PermissionError("audit log is locked")

    monkeypatch.setattr(data_backup.audit, "append", _locked)
    with pytest.raises(PermissionError):
        runner.start("admin")
    assert not runner.running() and runner.job.state == "error"
