"""office・PDF・アーカイブ系スキルが、他アプリの作ったファイル・壊れたファイル・珍しい入力で止まらないことの回帰テスト。"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tarfile
import zipfile
from datetime import timedelta
from pathlib import Path

from docx import Document
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls, qn
from PIL import Image
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.util import Inches

_SKILLS = Path(__file__).resolve().parent.parent / "skills"


def _script(skill: str, name: str) -> Path:
    return _SKILLS / skill / "scripts" / name


def _run(script: Path, *args, cwd=None, env_extra=None) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k != "AGENT_SRC_DIR"} | (env_extra or {})
    return subprocess.run(
        [sys.executable, str(script), *map(str, args)], capture_output=True, text=True, encoding="utf-8", cwd=cwd, env=env, timeout=120
    )


def _ok(proc: subprocess.CompletedProcess) -> str:
    assert proc.returncode == 0, proc.stderr
    return proc.stdout


# --- archive-tools ---


def test_overwrite_with_a_broken_member_keeps_the_existing_file(tmp_path):
    archive = tmp_path / "a.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_STORED) as zf:
        zf.writestr("good.txt", "good")
        zf.writestr("broken.txt", "ORIGINALDATA")
    archive.write_bytes(archive.read_bytes().replace(b"ORIGINALDATA", b"XXXXXXXXXXXX", 1))  # CRC を合わなくする
    dest = tmp_path / "out"
    dest.mkdir()
    (dest / "broken.txt").write_text("前からある内容", encoding="utf-8")
    proc = _run(_script("archive-tools", "extract_archive.py"), archive, "--dest", dest, "--overwrite")
    assert "Traceback" not in proc.stderr
    assert (dest / "good.txt").read_text() == "good"
    assert (dest / "broken.txt").read_text(encoding="utf-8") == "前からある内容"
    assert not list(dest.glob("*.partial"))


def test_tar_with_cp932_names_is_extracted(tmp_path):
    archive = tmp_path / "a.tar"
    with tarfile.open(archive, "w", format=tarfile.GNU_FORMAT, encoding="cp932") as tf:
        info = tarfile.TarInfo("資料.txt")
        info.size, info.mtime = 2, -10**10
        tf.addfile(info, io.BytesIO(b"ok"))
    dest = tmp_path / "out"
    _ok(_run(_script("archive-tools", "extract_archive.py"), archive, "--dest", dest))
    assert (dest / "資料.txt").read_text() == "ok"


def test_archiving_only_the_output_itself_is_refused(tmp_path):
    out = tmp_path / "a.zip"
    out.write_bytes(b"keep")
    proc = _run(_script("archive-tools", "create_archive.py"), out, out)
    assert proc.returncode != 0 and "Traceback" not in proc.stderr
    assert out.read_bytes() == b"keep"


# --- docx-edit ---


def _edit_docx(tmp_path, doc, operations) -> Document:
    src, out = tmp_path / "in.docx", tmp_path / "out.docx"
    doc.save(src)
    ops = tmp_path / "ops.json"
    ops.write_text(json.dumps(operations, ensure_ascii=False), encoding="utf-8")
    _ok(_run(_script("docx-edit", "edit_docx.py"), src, "--ops-file", ops, "--output", out))
    return Document(out)


def test_blocks_can_be_added_to_a_document_without_builtin_styles(tmp_path):
    doc = Document()
    doc.add_paragraph("本文")
    for name in ("Table Grid", "List Bullet", "List Number", "Heading 1"):
        element = doc.styles[name].element
        element.getparent().remove(element)
    result = _edit_docx(
        tmp_path,
        doc,
        [
            {"op": "append_block", "block": block}
            for block in (
                {"type": "heading", "text": "見出し", "level": 1},
                {"type": "bullet_list", "items": ["項目"]},
                {"type": "table", "rows": [["列"], ["値"]]},
            )
        ],
    )
    text = "\n".join(p.text for p in result.paragraphs)
    assert "見出し" in text and "項目" in text
    assert result.tables[0].cell(1, 0).text == "値"


def test_rejecting_and_accepting_row_revisions_removes_the_row(tmp_path):
    def _doc(tag: str) -> Document:
        doc = Document()
        table = doc.add_table(rows=2, cols=1)
        table.cell(0, 0).text, table.cell(1, 0).text = "残る", "消える"
        row_props = table.rows[1]._tr.get_or_add_trPr()
        row_props.append(parse_xml(f'<w:{tag} {nsdecls("w")} w:id="1" w:author="user_a" w:date="2026-01-01T00:00:00Z"/>'))
        return doc

    for tag, op in (("ins", "reject_all_changes"), ("del", "accept_all_changes")):
        table = _edit_docx(tmp_path, _doc(tag), [{"op": op}]).tables[0]
        assert [r.cells[0].text for r in table.rows] == ["残る"]


def test_docx_output_extension_is_checked(tmp_path):
    src = tmp_path / "in.docx"
    Document().save(src)
    ops = tmp_path / "ops.json"
    ops.write_text('[{"op": "accept_all_changes"}]', encoding="utf-8")
    proc = _run(_script("docx-edit", "edit_docx.py"), src, "--ops-file", ops, "--output", tmp_path / "out.doc")
    assert proc.returncode == 1 and ".docx" in proc.stderr
    assert not (tmp_path / "out.doc").exists()


# --- pptx ---


def test_duplicated_slide_keeps_its_background(tmp_path):
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.background.fill.solid()
    slide.background.fill.fore_color.rgb = RGBColor(0x11, 0x22, 0x33)
    src, out, ops = tmp_path / "in.pptx", tmp_path / "out.pptx", tmp_path / "ops.json"
    prs.save(src)
    ops.write_text(json.dumps({"operations": [{"op": "duplicate_slide", "slide": 1}]}), encoding="utf-8")
    _ok(_run(_script("pptx-edit", "edit_pptx.py"), src, out, "--data-file", ops))
    slides = Presentation(out).slides
    assert len(slides) == 2
    assert str(slides[1].background.fill.fore_color.rgb) == "112233"


def test_shape_without_a_geometry_can_be_read(tmp_path):
    prs = Presentation()
    box = prs.slides.add_slide(prs.slide_layouts[6]).shapes.add_textbox(Inches(1), Inches(1), Inches(2), Inches(1))
    box.text_frame.text = "他アプリの図形"
    box._element.nvSpPr.cNvSpPr.attrib.pop("txBox", None)
    geometry = box._element.spPr.find(qn("a:prstGeom"))
    box._element.spPr.remove(geometry)
    path = tmp_path / "in.pptx"
    prs.save(path)
    # 結果の JSON の書き出し先（<作業フォルダ>/_tmp_…）を tmp_path の中にする
    env = {"AGENT_DEFAULT_WORKDIR": str(tmp_path / "work")}
    result = json.loads(_ok(_run(_script("pptx-read", "read_pptx.py"), path, env_extra=env)))
    [written] = [v for v in result.values() if isinstance(v, str) and v.endswith(".json")]
    assert "他アプリの図形" in Path(written).read_text(encoding="utf-8")
    _ok(_run(_script("pptx-inspect", "inspect_pptx.py"), path, env_extra=env))


def test_tall_image_fits_in_the_slide(tmp_path):
    Image.new("RGB", (100, 1000), "red").save(tmp_path / "tall.png")
    (tmp_path / "broken.png").write_bytes(b"not an image")
    spec, out = tmp_path / "spec.json", tmp_path / "o.pptx"

    def _create(image: str) -> subprocess.CompletedProcess:
        slide = {"layout": "picture", "title": "図", "image_path": str(tmp_path / image), "caption": "説明"}
        spec.write_text(json.dumps({"slides": [slide]}, ensure_ascii=False), encoding="utf-8")
        return _run(_script("pptx-create", "create_pptx.py"), out, "--data-file", spec)

    _ok(_create("tall.png"))
    prs = Presentation(out)
    [picture] = [s for s in prs.slides[0].shapes if s.shape_type == 13]
    assert picture.top + picture.height <= prs.slide_height
    proc = _create("broken.png")
    assert proc.returncode == 1 and "Traceback" not in proc.stderr


# --- excel ---


def test_cells_with_durations_and_array_formulas_are_json(monkeypatch):
    monkeypatch.syspath_prepend(str(_SKILLS / "office_shared"))
    from excel_common import cell_to_json
    from openpyxl.worksheet.formula import ArrayFormula

    assert cell_to_json(timedelta(hours=30, minutes=5)) == "30:05:00"
    assert cell_to_json(timedelta(seconds=-90)) == "-0:01:30"
    assert cell_to_json(ArrayFormula("A1:A2", "=B1:B2*2")) == "=B1:B2*2"


def test_xlkit_refuses_to_save_as_xls(tmp_path):
    code = "import sys; sys.path[:0]=sys.argv[1:3]\nimport openpyxl, xlkit\nxlkit.save(openpyxl.Workbook(), sys.argv[3], new=True)"
    dirs = (_SKILLS / "excel-edit" / "scripts", _SKILLS / "office_shared")
    proc = subprocess.run([sys.executable, "-c", code, *map(str, dirs), str(tmp_path / "a.xls")], capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode != 0 and ".xlsx" in proc.stderr
    assert not (tmp_path / "a.xls").exists()


# --- pdf-tools・skill-creator ---


def test_full_html_document_does_not_leak_head_and_keeps_images(tmp_path):
    from pypdf import PdfReader

    Image.new("RGB", (50, 50), "blue").save(tmp_path / "i.png")
    html = (
        "<html><head><meta charset='utf-8'><title>TITLETEXT</title><style>p{color:red}</style></head>"
        f"<body><h1>Report</h1><p><img src='{(tmp_path / 'i.png').as_posix()}'></p><p>Body</p></body></html>"
    )
    out = tmp_path / "o.pdf"
    _ok(_run(_script("pdf-tools", "create_pdf.py"), out, "--html", html, cwd=tmp_path))
    reader = PdfReader(out)
    text = "".join(p.extract_text() for p in reader.pages)
    assert "Report" in text and "Body" in text
    assert "TITLETEXT" not in text and "color" not in text
    assert sum(len(p.images) for p in reader.pages) == 1


def test_pdf_text_is_always_encodable():
    code = (
        "import sys; sys.path.insert(0, sys.argv[1]); from read_pdf import _clean; "
        "print([ascii(_clean(t)) for t in ('ok', '\\ud83d', '\\ud83d\\ude00')])"
    )
    proc = subprocess.run([sys.executable, "-c", code, str(_SKILLS / "pdf-tools" / "scripts")], capture_output=True, text=True)
    assert _ok(proc).strip() == str([ascii(t) for t in ("ok", "\ufffd", "😀")])


# --- web-search ---


def test_domain_filters_accept_urls_and_wildcards():
    code = (
        "import sys; sys.path.insert(0, sys.argv[1]); from search_web import _parse_domain_list as p; "
        "print(p('https://Example.com/a, *.example.org, example.net:443'), p('[\"https://example.com\"]'))"
    )
    proc = subprocess.run([sys.executable, "-c", code, str(_SKILLS / "web-search" / "scripts")], capture_output=True, text=True)
    assert _ok(proc).strip() == "['example.com', 'example.org', 'example.net'] ['example.com']"


def test_invalid_domain_list_is_reported_without_a_traceback():
    env = {**os.environ, "TAVILY_API_KEY": "dummy"}
    proc = subprocess.run(
        [sys.executable, str(_script("web-search", "search_web.py")), "q", "--include-domains", "[example.com"],
        capture_output=True, text=True, encoding="utf-8", env=env, timeout=60,
    )  # fmt: skip
    assert proc.returncode == 1
    assert "Traceback" not in proc.stderr and "domains" in proc.stderr
