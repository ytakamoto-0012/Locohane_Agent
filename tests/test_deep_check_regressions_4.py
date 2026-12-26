"""全体のコードチェック（5 回目）で見つけた不具合の回帰テスト（ツール・スキル）。"""

from __future__ import annotations

import importlib
import importlib.util
import sys
from pathlib import Path

import pytest
from docx import Document
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls, qn
from PIL import Image

from src import images, workdir_suggest
from src.tools import file_edit_tools
from src.tools._file_tools_common import glob_regex
from src.tools.glob_tool import glob_search
from src.tools.grep_tool import grep_search

# src.tools.dispatch_agent_batch は同名のツールに隠れるので、モジュールとして取り出す
dispatch_agent_batch = importlib.import_module("src.tools.dispatch_agent_batch")
_SKILLS = Path(__file__).resolve().parent.parent / "skills"


def _load_script(monkeypatch, relative: str):
    """スキルのスクリプトを、同じ名前の別スキルのモジュールと混ざらないように読み込む。"""
    path = _SKILLS / relative
    monkeypatch.syspath_prepend(str(path.parent))
    monkeypatch.delitem(sys.modules, "_common", raising=False)
    spec = importlib.util.spec_from_file_location(f"_check5_{path.stem}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    sys.modules.pop("_common", None)  # monkeypatch で消すと、テストの後に戻されて他のテストへ残る
    return module


# --- Edit ---


@pytest.mark.parametrize(
    ("raw", "old", "expected"),
    [
        (b"b\r\na\r\n\r\nc", "\n\n", b"b\r\naXc"),  # 空行だけの指定が、手前の普通の改行に当たらない
        (b"a\r\nb\r\na\r\n\r\nc", "a\n\n", b"a\r\nb\r\nXc"),
        (b"a\rb\ra\r\rc", "a\n\n", b"a\rb\rXc"),
    ],
)
def test_edit_with_a_blank_line_changes_the_right_place(tmp_path, raw, old, expected) -> None:
    path = tmp_path / "a.txt"
    path.write_bytes(raw)
    result = file_edit_tools._edit_locked(path, old, "X", False)
    assert not result.startswith("Error"), result
    assert path.read_bytes() == expected


# --- `[` を含むファイル名 ---


def test_file_names_with_brackets_are_found_as_written(tmp_path, monkeypatch) -> None:
    for name in ("report[1].txt", "report1.txt", "report2.txt"):
        (tmp_path / name).write_text("hello", encoding="utf-8")

    def names(paths) -> set[str]:
        return {Path(p).name for p in paths}

    both = {"report[1].txt", "report1.txt"}
    assert names(glob_search(tmp_path, "report[1].txt")["files"]) == both
    assert names(glob_search(tmp_path, "*[1].*")["files"]) == both
    assert names(m["path"] for m in grep_search(tmp_path, "hello", glob="**/report[1].txt")["matches"]) == both
    assert names(m["path"] for m in grep_search(tmp_path, "hello", glob="report[1].txt")["matches"]) == both

    monkeypatch.setattr(dispatch_agent_batch, "_search_excluded_tmp_dir_names", lambda _base: frozenset())
    monkeypatch.setattr(dispatch_agent_batch.skill_drafts, "unreadable_dirs", lambda *_a: [])
    assert names(dispatch_agent_batch._list_target_files(tmp_path, "report[1].txt")) == both
    assert names(dispatch_agent_batch._list_target_files(tmp_path, "**/report[1].txt")) == both


@pytest.mark.filterwarnings("error")
def test_glob_regex_character_classes() -> None:
    assert glob_regex("a[[]1].txt").match("a[1].txt")
    assert glob_regex("a[!1].txt").match("a2.txt") and not glob_regex("a[!1].txt").match("a1.txt")


# --- 画像・作業フォルダ ---


@pytest.mark.parametrize("suffix", [".png", ".jpg"])
def test_truncated_image_is_reported(tmp_path, suffix) -> None:
    whole = tmp_path / f"whole{suffix}"
    Image.effect_noise((300, 300), 80).convert("RGB").save(whole)
    assert images.image_open_error(whole) is None
    cut = tmp_path / f"cut{suffix}"
    data = whole.read_bytes()
    cut.write_bytes(data[: len(data) // 2])
    assert images.image_open_error(cut)


def test_unknown_home_folder_gives_no_suggestions(monkeypatch) -> None:
    def no_home(_self):
        raise RuntimeError("Could not determine home directory.")

    monkeypatch.setattr(Path, "expanduser", no_home)
    assert workdir_suggest.suggest_work_dirs("~someone/") == []


# --- スキル ---


def test_pdf_callout_keeps_the_space_between_blocks(monkeypatch) -> None:
    from reportlab.lib import colors

    create_pdf = _load_script(monkeypatch, "pdf-tools/scripts/create_pdf.py")
    create_pdf.register_jp_fonts("あ")
    styles = create_pdf._build_styles(colors.blue)

    def height(html: str) -> float:
        builder = create_pdf._DOMBuilder()
        builder.feed(html)
        flowables = create_pdf._build_flowables(builder.root.children, styles, colors.blue, 450)
        return flowables[0].wrap(450, 700)[1]

    one = height('<div class="callout"><p>あ</p></div>')
    two = height('<div class="callout"><p>あ</p><p>い</p></div>')
    line = one - 16  # 囲みの上下の余白は 8pt ずつ
    assert two > one + line + 1


def test_reject_format_change_keeps_the_move_mark(monkeypatch) -> None:
    track = _load_script(monkeypatch, "docx-edit/scripts/_track_changes.py")
    doc = Document()
    p = doc.add_paragraph("移動")
    p._p.insert(0, parse_xml(
        f'<w:pPr {nsdecls("w")}><w:rPr><w:moveFrom w:id="1" w:author="a"/><w:b/>'
        '<w:rPrChange w:id="2" w:author="a"><w:rPr/></w:rPrChange></w:rPr></w:pPr>'
    ))
    track._resolve_format_changes(doc, accept=False)
    mark = p._p.pPr.find(qn("w:rPr"))
    assert [c.tag for c in mark] == [qn("w:moveFrom")]
