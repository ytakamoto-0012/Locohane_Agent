"""全体のコードチェック（4 回目）で見つけた不具合の回帰テスト（ツール・スキル・設定ダッシュボード）。"""

from __future__ import annotations

import asyncio
import importlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from docx import Document
from docx.oxml import parse_xml
from lxml import etree
from PIL import Image
from pptx import Presentation

from admin import overrides
from src import images, subagent, thread_store, tools
from src.tools._proc_tree import run_with_timeout_async

_ROOT = Path(__file__).resolve().parent.parent
_SKILLS = _ROOT / "skills"


def _run_skill(script: str, *args: object) -> dict:
    """スキルのスクリプトを別プロセスで動かし、標準出力の JSON を返す。"""
    proc = subprocess.run(
        [sys.executable, str(_SKILLS / script), *map(str, args)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        env={**os.environ, "PYTHONIOENCODING": "utf-8", "AGENT_DEFAULT_WORKDIR": str(Path(str(args[0])).parent)},
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return json.loads(proc.stdout)


# --- 画像 ---


def test_16bit_grayscale_keeps_its_brightness() -> None:
    img = Image.new("I;16", (4, 4), 32768)
    assert images._to_resizable(img).getpixel((0, 0)) == 128


@pytest.mark.parametrize("mode", ["1", "P"])
def test_bilevel_and_palette_images_are_smoothed_when_reduced(mode) -> None:
    """細い線が間引きで消えず、薄い線として残る。"""
    img = Image.new("L", (400, 400), 255)
    for x in range(1, 400, 4):
        img.paste(0, (x, 0, x + 1, 400))
    small = images._to_resizable(img.convert(mode)).resize((100, 100)).convert("L")
    assert 100 < small.getpixel((50, 50)) < 250


def test_broken_image_is_refused(tmp_path, monkeypatch) -> None:
    broken = tmp_path / "a.png"
    broken.write_bytes(b"not an image")
    assert images.image_open_error(broken)
    Image.new("RGB", (2, 2)).save(tmp_path / "b.png")
    assert images.image_open_error(tmp_path / "b.png") is None
    module = importlib.import_module("src.tools.analyze_image")
    monkeypatch.setattr(module, "resolve_readable_file", lambda p: (Path(p), ""))
    artifact_text, artifact = module.load_image(str(broken))
    assert artifact is None and "cannot be opened as an image" in artifact_text


# --- ツール ---


def test_provide_download_rejects_empty_list_and_unknown_token() -> None:
    func = tools.provide_download.func
    assert func([]).startswith("Error: file_paths is empty")
    assert func(["@999999"]).startswith("Error:")


def test_notes_accept_broken_characters(tmp_path, monkeypatch) -> None:
    notes = importlib.import_module("src.tools.thread_notes")
    monkeypatch.setattr(notes, "_thread_notes_path", lambda: tmp_path / "notes.md")
    assert not tools.write_thread_note.func(topic="a", content="x\ud83dy").startswith("Error")
    assert "x?y" in (tmp_path / "notes.md").read_text(encoding="utf-8")


def test_cancelled_script_stops_running(tmp_path) -> None:
    """停止した後に、裏で動き続けたスクリプトがファイルを書き換えない。"""
    started, late = tmp_path / "started", tmp_path / "late"
    code = f"import time,pathlib; pathlib.Path({str(started)!r}).touch(); time.sleep(4); pathlib.Path({str(late)!r}).touch()"

    async def main() -> None:
        task = asyncio.create_task(run_with_timeout_async([sys.executable, "-c", code], cwd=str(tmp_path), env=None, timeout=60))
        for _ in range(300):
            if started.exists():
                break
            await asyncio.sleep(0.05)
        assert started.exists()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(main())
    time.sleep(4.5)
    assert not late.exists()


_GUARDED_BODY = """
import os, subprocess, sys, tempfile
def t(name, func):
    try:
        func()
        print(name, "ok")
    except Exception as e:
        print(name, type(e).__name__)
def null():
    with open(os.devnull, "w") as f:
        f.write("x")
t("null", null)
t("DEVNULL", lambda: subprocess.run([sys.executable, "-c", "pass"], stdout=subprocess.DEVNULL, check=True))
t("own", lambda: tempfile.mkdtemp(dir=OWN))
t("mkdtemp", lambda: tempfile.mkdtemp(dir=OUT))
t("named", lambda: tempfile.NamedTemporaryFile(dir=OUT))
"""


def test_python_guard_allows_null_device_and_fails_fast_for_temp_files(tmp_path) -> None:
    own, out = tmp_path / "own", tmp_path / "out"
    own.mkdir()
    out.mkdir()
    script = tmp_path / "s.py"
    preamble = tools._python_fs_guard._python_fs_guard_preamble([own])
    script.write_text(f"{preamble}\nOWN, OUT = {str(own)!r}, {str(out)!r}\n{_GUARDED_BODY}", encoding="utf-8")
    proc = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    assert dict(line.split() for line in proc.stdout.splitlines()) == {
        "null": "ok", "DEVNULL": "ok", "own": "ok", "mkdtemp": "PermissionError", "named": "PermissionError",
    }, proc.stderr
    assert not list(out.iterdir())


def test_unknown_tool_message_has_name_and_error_status() -> None:
    message, followup = asyncio.run(subagent._run_one_tool_call({"name": "nope", "args": {}, "id": "1"}, {}))
    assert (message.name, message.status, followup) == ("nope", "error", None)


def test_thread_name_with_broken_characters_is_saved(tmp_path) -> None:
    async def main() -> str:
        conn = await thread_store.init_db(tmp_path / "t.sqlite")
        try:
            await thread_store.save_thread(conn, "t1", owner="u", name="a\ud83db")
            return (await (await conn.execute("SELECT name FROM threads")).fetchone())[0]
        finally:
            await conn.close()

    assert asyncio.run(main()) == "a\ufffdb"


# --- Word ---

_W = (
    'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
    'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" '
    'xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape" xmlns:v="urn:schemas-microsoft-com:vml"'
)
_BOX = "<w:txbxContent><w:p><w:r><w:t>箱OLD</w:t></w:r></w:p></w:txbxContent>"


@pytest.fixture
def docx_file(tmp_path) -> Path:
    doc = Document()
    end = doc.element.body[-1]
    for xml in (
        f"<w:sdt {_W}><w:sdtPr/><w:sdtContent><w:p><w:r><w:t>枠OLD</w:t></w:r></w:p></w:sdtContent></w:sdt>",
        f'<w:p {_W}><w:r><mc:AlternateContent><mc:Choice Requires="wps"><w:drawing><wps:txbx>{_BOX}</wps:txbx></w:drawing>'
        f"</mc:Choice><mc:Fallback><w:pict><v:textbox>{_BOX}</v:textbox></w:pict></mc:Fallback></mc:AlternateContent></w:r></w:p>",
        f'<w:p {_W}><w:pPr><w:rPr><w:del w:id="5" w:author="a"/></w:rPr></w:pPr><w:r><w:t>前半</w:t></w:r></w:p>',
        f'<w:p {_W}><w:r><w:rPr><w:b/><w:rPrChange w:id="6" w:author="a"><w:rPr><w:i/></w:rPr></w:rPrChange></w:rPr>'
        "<w:t>後半</w:t></w:r></w:p>",
        f'<w:tbl {_W}><w:tblPr/><w:tblGrid><w:gridCol w:w="100"/></w:tblGrid><w:tr><w:trPr><w:del w:id="7" w:author="a"/></w:trPr>'
        '<w:tc><w:p><w:del w:id="8" w:author="a"><w:r><w:delText>x</w:delText></w:r></w:del></w:p></w:tc></w:tr></w:tbl>',
    ):
        end.addprevious(parse_xml(xml))
    doc.add_paragraph("末尾")
    path = tmp_path / "a.docx"
    doc.save(str(path))
    return path


def test_docx_read_and_replace_reach_text_boxes_and_content_controls(docx_file) -> None:
    result = _run_skill("docx-read/scripts/read_docx.py", docx_file)
    assert (result["content_control_count"], result["text_boxes_count"]) == (1, 1)
    out = docx_file.with_name("b.docx")
    ops = json.dumps([{"op": "find_replace", "old_text": "OLD", "new_text": "NEW"}])
    _run_skill("docx-edit/scripts/edit_docx.py", docx_file, "--output", out, "--ops-json", ops)
    xml = Document(str(out)).element.xml
    assert (xml.count("NEW"), xml.count("OLD")) == (3, 0)  # 枠・箱・箱の互換用の写し


@pytest.mark.parametrize(
    ("op", "joined", "tables", "kept", "dropped"),
    [("accept_all_changes", True, 0, "<w:b/>", "<w:i/>"), ("reject_all_changes", False, 1, "<w:i/>", "<w:b/>")],
)
def test_docx_accept_and_reject_resolve_every_change(docx_file, op, joined, tables, kept, dropped) -> None:
    out = docx_file.with_name("c.docx")
    _run_skill("docx-edit/scripts/edit_docx.py", docx_file, "--output", out, "--ops-json", json.dumps([{"op": op}]))
    doc = Document(str(out))
    xml = doc.element.xml
    assert ("前半後半" in [p.text for p in doc.paragraphs]) is joined
    assert len(doc.tables) == tables
    assert kept in xml and dropped not in xml and "rPrChange" not in xml


# --- PowerPoint のセクション ---

_P14 = "http://schemas.microsoft.com/office/powerpoint/2010/main"


@pytest.mark.parametrize(
    "operations",
    [[{"op": "delete_slide", "slide": 1}, {"op": "duplicate_slide", "slide": 3}], [{"op": "reorder_slides", "order": [4, 1, 2, 3]}]],
)
def test_pptx_sections_follow_the_slides(tmp_path, operations) -> None:
    prs = Presentation()
    for i in range(4):
        prs.slides.add_slide(prs.slide_layouts[5]).shapes.title.text = f"s{i}"
    ids = [e.get("id") for e in prs.slides._sldIdLst]
    sections = "".join(
        f'<p14:section name="{n}" id="{{{n * 8}-0000-0000-0000-000000000000}}"><p14:sldIdLst>'
        + "".join(f'<p14:sldId id="{i}"/>' for i in part)
        + "</p14:sldIdLst></p14:section>"
        for n, part in (("A", ids[:2]), ("B", ids[2:]))
    )
    root = prs.part._element
    for old in root.findall("{*}extLst"):
        root.remove(old)
    root.append(
        etree.fromstring(
            '<p:extLst xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
            f'<p:ext uri="{{521415D9-36F7-43E2-AB2F-B90AF26B5E84}}"><p14:sectionLst xmlns:p14="{_P14}">{sections}</p14:sectionLst>'
            "</p:ext></p:extLst>"
        )
    )
    src, out = tmp_path / "s.pptx", tmp_path / "o.pptx"
    prs.save(str(src))
    _run_skill("pptx-edit/scripts/edit_pptx.py", src, out, "--data", json.dumps({"operations": operations}))
    result = Presentation(str(out))
    listed = [i.get("id") for s in result.part._element.iter(f"{{{_P14}}}section") for i in s.iter(f"{{{_P14}}}sldId")]
    assert listed == [e.get("id") for e in result.slides._sldIdLst]


# --- .xls ---


def test_xls_number_with_date_format_that_is_not_a_date(monkeypatch) -> None:
    xlrd = pytest.importorskip("xlrd")
    monkeypatch.syspath_prepend(str(_SKILLS / "excel-read" / "scripts"))
    for name in ("read_excel", "_common"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    module = importlib.import_module("read_excel")
    cells = [
        SimpleNamespace(ctype=xlrd.XL_CELL_DATE, value=20240101.0),
        SimpleNamespace(ctype=xlrd.XL_CELL_DATE, value=45292.0),
        SimpleNamespace(ctype=xlrd.XL_CELL_BLANK, value=""),
    ]
    sheet = SimpleNamespace(nrows=1, ncols=3, visibility=0, cell=lambda r, c: cells[c], row=lambda r: cells, merged_cells=[])
    book = SimpleNamespace(sheet_names=lambda: ["S"], sheet_by_name=lambda n: sheet, datemode=0)
    monkeypatch.setattr(xlrd, "open_workbook", lambda *a, **k: book)
    try:
        result = module._read_xls(Path("a.xls"), "S", 0, 10)
    finally:
        for name in ("read_excel", "_common"):
            sys.modules.pop(name, None)
    text = json.dumps(result, ensure_ascii=False)
    assert "20240101.0" in text and "2024-01-01T00:00:00" in text and "null" in text


# --- 設定ダッシュボード: 壊れた config_overrides.json ---


@pytest.mark.parametrize("broken", [b'{"ui": ', b"\xff\xfe\x00", b"[]"])
def test_broken_overrides_are_reported_and_can_be_restored(tmp_path, monkeypatch, broken) -> None:
    monkeypatch.setenv("COMMON_DATA_DIR", str(tmp_path / "data" / "${instance}"))
    path = tmp_path / "config_overrides.json"
    path.write_bytes(broken)
    with pytest.raises(overrides.ValidationError):
        overrides.read(path)
    backups = tmp_path / "backups"
    backups.mkdir()
    good = backups / "config_overrides_1.json"
    good.write_text('{"ui": {"max_display_messages": "77"}}', encoding="utf-8")
    common = dict(
        path=path, config_ini_path=_ROOT / "config.ini", backup_dir=backups, backup_keep=5,
        audit_log_path=tmp_path / "audit.log", instance_name="test", actor="alice", remote_addr="127.0.0.1",
    )
    bad = backups / "config_overrides_2.json"
    bad.write_bytes(broken)
    with pytest.raises(overrides.ValidationError):
        overrides.restore(backup_file=bad, **common)
    overrides.restore(backup_file=good, **common)
    assert overrides.read(path) == {"ui": {"max_display_messages": "77"}}
