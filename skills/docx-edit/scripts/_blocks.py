"""docxの「ブロック」（見出し・段落・箇条書き・表・画像・改ページ）を組み立てる共通ロジック。

同スキル内の _ops.py（既存ファイル編集の append_block op）から import される。
docx-create/scripts/_blocks.py は同名だが独立した別ファイル（新規作成用。
heading/tableをthemeで着色する点などこちらと挙動が異なる。変更してもこちらには
反映されない）。ブロックのJSON仕様は SKILL.md を参照。

run_script からは直接実行されない。
"""

from __future__ import annotations

import sys
from pathlib import Path

DEFAULT_FONT = "游明朝"
HEADING_FONT = "游ゴシック"
# 日本語を含まない文書で、既定フォントの欧文（ascii/hAnsi）側に使うフォント（どの Windows にもある）。
# 游フォントは英語版 Windows に入っていないことがあり、英文まで游明朝で組まれて別フォントへ置き換わるのを避ける。
# 東アジア側（eastAsia）は游フォントのままにする。利用者が font で指定したフォントは置き換えない。
LATIN_FONTS = {DEFAULT_FONT: "Times New Roman", HEADING_FONT: "Arial"}
_use_latin_fonts = False


def use_latin_fonts_unless_japanese(text: str) -> None:
    """text（文書の内容）に日本語（かな・漢字）が無ければ、既定フォントの欧文側を LATIN_FONTS にする。"""
    global _use_latin_fonts
    _use_latin_fonts = not any(
        "\u3040" <= ch <= "\u30ff" or "\u3400" <= ch <= "\u9fff" or "\uf900" <= ch <= "\ufaff" for ch in text
    )


# office_shared/office_theme.py から THEMES / resolve_theme を import する（1-B 相互import方式）
_OFFICE_SHARED = Path(__file__).resolve().parent.parent.parent / "office_shared"
if str(_OFFICE_SHARED) not in sys.path:
    sys.path.append(str(_OFFICE_SHARED))
from office_theme import DEFAULT_THEME, THEMES, resolve_theme  # noqa: E402


# スキーマで w:shd / w:pBdr より後ろに来る兄弟要素。末尾に足すと、既存の段落・セルの w:jc・w:spacing・
# w:vAlign 等より後ろになりスキーマ違反になる（Word は開けても他のアプリ・検証で壊れる）。
_TC_SHD_SUCCESSORS = ("w:noWrap", "w:tcMar", "w:textDirection", "w:tcFitText", "w:vAlign", "w:hideMark",
                      "w:headers", "w:cellIns", "w:cellDel", "w:cellMerge", "w:tcPrChange")
_P_SHD_SUCCESSORS = ("w:tabs", "w:suppressAutoHyphens", "w:kinsoku", "w:wordWrap", "w:overflowPunct",
                     "w:topLinePunct", "w:autoSpaceDE", "w:autoSpaceDN", "w:bidi", "w:adjustRightInd",
                     "w:snapToGrid", "w:spacing", "w:ind", "w:contextualSpacing", "w:mirrorIndents",
                     "w:suppressOverlap", "w:jc", "w:textDirection", "w:textAlignment", "w:textboxTightWrap",
                     "w:outlineLvl", "w:divId", "w:cnfStyle", "w:rPr", "w:sectPr", "w:pPrChange")
_P_BDR_SUCCESSORS = ("w:shd",) + _P_SHD_SUCCESSORS


def _put_child(parent, child, successors: tuple) -> None:
    """同じ名前の既存要素を置き換え、無ければスキーマの順を守って入れる（2回当てても重複しない）。"""
    existing = parent.find(child.tag)
    if existing is not None:
        existing.addprevious(child)
        parent.remove(existing)
        return
    from docx.oxml.ns import qn

    following = next((parent.find(qn(tag)) for tag in successors if parent.find(qn(tag)) is not None), None)
    if following is not None:
        following.addprevious(child)
    else:
        parent.append(child)


def _shd(color_hex: str):
    from docx.oxml.ns import qn
    from docx.oxml.shared import OxmlElement

    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), color_hex)
    return shd


def _set_cell_shading(cell, color_hex: str) -> None:
    _put_child(cell._tc.get_or_add_tcPr(), _shd(color_hex), _TC_SHD_SUCCESSORS)


def _set_paragraph_shading(paragraph, color_hex: str) -> None:
    _put_child(paragraph._p.get_or_add_pPr(), _shd(color_hex), _P_SHD_SUCCESSORS)


def _set_paragraph_left_border(paragraph, color_hex: str) -> None:
    from docx.oxml.ns import qn
    from docx.oxml.shared import OxmlElement

    pPr = paragraph._p.get_or_add_pPr()
    pBdr = pPr.find(qn("w:pBdr"))
    if pBdr is None:
        pBdr = OxmlElement("w:pBdr")
        _put_child(pPr, pBdr, _P_BDR_SUCCESSORS)
    left = OxmlElement("w:left")
    left.set(qn("w:val"), "single")
    left.set(qn("w:sz"), "24")
    left.set(qn("w:space"), "8")
    left.set(qn("w:color"), color_hex)
    # pBdr の子の順は top, left, bottom, right, ...
    old = pBdr.find(qn("w:left"))
    if old is not None:
        old.addprevious(left)
        pBdr.remove(old)
    else:
        top = pBdr.find(qn("w:top"))
        if top is not None:
            top.addnext(left)
        else:
            pBdr.insert(0, left)


def _set_east_asian_font(font_obj, element, font_name: str) -> None:
    from docx.oxml.ns import qn
    from docx.oxml.shared import OxmlElement

    font_obj.name = LATIN_FONTS.get(font_name, font_name) if _use_latin_fonts else font_name
    rPr = element.get_or_add_rPr() if hasattr(element, "get_or_add_rPr") else element
    r_fonts = rPr.find(qn("w:rFonts"))
    if r_fonts is None:
        r_fonts = OxmlElement("w:rFonts")
        rPr.append(r_fonts)
    r_fonts.set(qn("w:eastAsia"), font_name)


def _apply_run_props(run, run_spec: dict) -> None:
    # keyの存在とNone判定を明示（False/0 の明示指定でも正しく適用する）
    for bool_key in ("bold", "italic", "underline"):
        if bool_key in run_spec and run_spec[bool_key] is not None:
            setattr(run, bool_key, bool(run_spec[bool_key]))

    from docx.shared import Pt, RGBColor

    if "size_pt" in run_spec and run_spec["size_pt"] is not None:
        run.font.size = Pt(float(run_spec["size_pt"]))
    if run_spec.get("color"):
        run.font.color.rgb = RGBColor.from_string(str(run_spec["color"]).lstrip("#").upper())
    if run_spec.get("font"):
        _set_east_asian_font(run.font, run._element, str(run_spec["font"]))


def _ensure_style(doc, name: str) -> bool:
    """文書に無い組み込みスタイルを python-docx の既定テンプレートから写す。使えるようになれば True。

    Word は使っていない組み込みスタイル（"Table Grid"・"List Bullet" 等）を文書に保存しないので、
    既存の文書には無いことが多い。
    """
    import copy

    from docx import Document
    from docx.oxml.ns import qn

    if name in doc.styles:
        return True
    template = Document().styles
    if name not in template:
        return False
    source = template[name].element
    if source.find(".//" + qn("w:numPr")) is not None:
        return False  # 番号の定義（numbering.xml）は写せない。呼び出し側で記号を付ける
    element = copy.deepcopy(source)
    known_ids = {s.style_id for s in doc.styles}
    if element.get(qn("w:styleId")) in known_ids:
        return False
    for tag in ("w:basedOn", "w:next", "w:link"):
        ref = element.find(qn(tag))
        if ref is not None and ref.get(qn("w:val")) not in known_ids:
            element.remove(ref)
    doc.styles.element.append(element)
    return True


def _add_heading(doc, block: dict, theme: dict):
    # 既存文書へのappend_blockでは、その文書自身のWordテーマ（組み込み
    # 見出しスタイルが参照する色）をそのまま尊重する。theme引数はここでは
    # 使わない（callout等、文書側に対応物が無い新規要素にのみ使う）。
    level = max(0, min(int(block.get("level", 1)), 9))
    if _ensure_style(doc, "Title" if level == 0 else f"Heading {level}"):
        doc.add_heading(str(block.get("text", "")), level=level)
    else:
        doc.add_paragraph().add_run(str(block.get("text", ""))).bold = True


def _add_paragraph(doc, block: dict, theme: dict):
    from docx.enum.text import WD_ALIGN_PARAGRAPH

    align_map = {
        "left": WD_ALIGN_PARAGRAPH.LEFT,
        "center": WD_ALIGN_PARAGRAPH.CENTER,
        "right": WD_ALIGN_PARAGRAPH.RIGHT,
        "justify": WD_ALIGN_PARAGRAPH.JUSTIFY,
    }
    para = doc.add_paragraph()
    if block.get("alignment") in align_map:
        para.alignment = align_map[block["alignment"]]

    runs = block.get("runs")
    if runs:
        for run_spec in runs:
            run = para.add_run(str(run_spec.get("text", "")))
            _apply_run_props(run, run_spec)
    else:
        run = para.add_run(str(block.get("text", "")))
        _apply_run_props(run, block)


def _add_list(doc, block: dict, theme: dict, style_name: str):
    if _ensure_style(doc, style_name):
        for item in block.get("items") or []:
            doc.add_paragraph(str(item), style=style_name)
        return
    # 箇条書きのスタイルが無い文書では、記号・番号を文字で付ける
    for i, item in enumerate(block.get("items") or [], 1):
        doc.add_paragraph(f"{i}. {item}" if style_name == "List Number" else f"・{item}")


def _add_table(doc, block: dict, theme: dict):
    # heading同様、theme引数は使わず太字のみ（既存文書に配色を押し付けない）。
    # 後から配色したい場合は set_table_style op を明示的に呼ぶ。
    rows = block.get("rows") or []
    if not rows:
        raise ValueError("table.rows is empty (at least 1 row is needed)")
    n_cols = max(len(r) for r in rows)
    table = doc.add_table(rows=len(rows), cols=n_cols)
    if _ensure_style(doc, "Table Grid"):
        table.style = "Table Grid"
    header_row = bool(block.get("header_row"))
    for i, row in enumerate(rows):
        for j in range(n_cols):
            value = row[j] if j < len(row) else ""
            cell = table.cell(i, j)
            cell.text = "" if value is None else str(value)
            if header_row and i == 0:
                for para in cell.paragraphs:
                    for run in para.runs:
                        run.bold = True


def _add_image(doc, block: dict, theme: dict):
    from docx.shared import Cm

    image_path = Path(str(block.get("path", "")))
    if not image_path.is_file():
        raise ValueError(f"Image file not found: {block.get('path')}")
    kwargs = {}
    if block.get("width_cm"):
        kwargs["width"] = Cm(float(block["width_cm"]))
    if block.get("height_cm"):
        kwargs["height"] = Cm(float(block["height_cm"]))
    doc.add_picture(str(image_path), **kwargs)


def _add_callout(doc, block: dict, theme: dict):
    """左に太いアクセント罫線＋薄い塗りの強調ボックス段落（docx-createのcalloutと同じ）。"""
    para = doc.add_paragraph()
    _set_paragraph_shading(para, theme["secondary"])
    _set_paragraph_left_border(para, theme["primary"])
    run = para.add_run(str(block.get("text", "")))
    _apply_run_props(run, block)


BLOCK_HANDLERS = {
    "heading": _add_heading,
    "paragraph": _add_paragraph,
    "bullet_list": lambda doc, b, theme: _add_list(doc, b, theme, "List Bullet"),
    "number_list": lambda doc, b, theme: _add_list(doc, b, theme, "List Number"),
    "table": _add_table,
    "image": _add_image,
    "callout": _add_callout,
    "page_break": lambda doc, b, theme: doc.add_page_break(),
}
