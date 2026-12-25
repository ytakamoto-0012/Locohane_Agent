"""docxファイルを読み込み、段落・表・文書プロパティを JSON で出力する。

docx-tools スキルの実行スクリプト（progressive disclosure 第3段階）。
run_script から
    python read_docx.py <docx_path> [--offset N] [--limit N]
の形で呼ばれる。

read_file.py の offset/limit と同じ考え方を段落単位に適用し、
1回の呼び出しで返す段落数の上限を設けて巨大な出力を避ける
（表は全件返す。読み込みのみで書き込みは行わないため python-docx の
「既存ファイルへの変更」という性質は関係ない）。

.doc（レガシーのバイナリ形式）は python-docx が非対応のため扱えない。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# office_shared/docx_common.py から共有ヘルパーを import する（1-B 相互import方式）
_OFFICE_SHARED = Path(__file__).resolve().parent.parent.parent / "office_shared"
if str(_OFFICE_SHARED) not in sys.path:
    sys.path.append(str(_OFFICE_SHARED))
from docx_common import setup_utf8_stdio, summarize_result, write_json_result  # noqa: E402


def _length_cm(value) -> float | None:
    """python-docxのLength（EMU）をcm単位のfloatへ変換する（None時はNoneのまま）。"""
    return round(value.cm, 2) if value is not None else None


# 段落の中で文字を包む要素。python-docx の paragraph.text は w:r と w:hyperlink の文字しか返さないため、
# 未確定の挿入（w:ins）・入力欄（w:sdt）等の文字が抜ける。削除（w:del・w:moveFrom）は含めない。
_INLINE_WRAPPERS = {"ins", "moveTo", "sdt", "sdtContent", "smartTag", "customXml", "fldSimple", "hyperlink"}
_FALLBACK_TAG = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"


def _paragraph_text(p) -> str:
    """段落（w:p の要素）の文字。未確定の挿入・コンテンツコントロールの中の文字も含める。"""
    parts: list[str] = []
    for child in p:
        tag = child.tag.rsplit("}", 1)[-1] if isinstance(child.tag, str) else ""
        if tag == "r":
            parts.append(child.text)
        elif tag in _INLINE_WRAPPERS:
            parts.append(_paragraph_text(child))
    return "".join(parts)


def _block_text(element) -> str:
    """段落・表が並ぶ要素（w:sdtContent・w:txbxContent）の文字を、段落と表の行ごとに改行で並べる。"""
    lines: list[str] = []
    for child in element:
        tag = child.tag.rsplit("}", 1)[-1] if isinstance(child.tag, str) else ""
        if tag == "p":
            lines.append(_paragraph_text(child))
        elif tag == "tbl":
            for row in child:
                if row.tag == child.tag[:-3] + "tr":
                    cells = [c for c in row if c.tag == child.tag[:-3] + "tc"]
                    lines.append(" | ".join(_block_text(c).replace("\n", " ") for c in cells))
        elif tag in ("sdt", "sdtContent", "customXml"):
            lines.append(_block_text(child))
    return "\n".join(lines)


def _cell_text(cell) -> str:
    """表のセルの文字を、セルの中の表（入れ子の表）も含めて文書順に返す。

    python-docx の cell.text はセル直下の段落だけを連結し、入れ子の表の文字を落とす。
    入れ子の表は1行を「 | 」区切りの1行にして、段落と同じく改行で並べる。
    """
    from docx.table import Table

    lines: list[str] = []
    for child in cell._tc.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            lines.append(_paragraph_text(child))
        elif tag == "tbl":
            for row in Table(child, cell).rows:
                lines.append(" | ".join(_cell_text(c).replace("\n", " ") for c in row.cells))
        elif tag == "sdt":
            lines.append(_block_text(child))
    return "\n".join(lines)


def main() -> int:
    setup_utf8_stdio()
    parser = argparse.ArgumentParser()
    parser.add_argument("docx_path")
    parser.add_argument("--offset", type=int, default=0)
    parser.add_argument("--limit", type=int, default=300)
    args = parser.parse_args()
    if args.limit < 1:
        print(f"--limit must be 1 or more: {args.limit}", file=sys.stderr)
        return 1

    path = Path(args.docx_path)
    if not path.exists():
        print(f"File not found: {args.docx_path}", file=sys.stderr)
        return 1
    if path.is_dir():
        print(f"The specified path is a directory (files only): {args.docx_path}", file=sys.stderr)
        return 1
    if path.suffix.lower() == ".doc":
        print(
            "The extension is .doc (the legacy binary format). This skill supports only .docx. "
            "Open it in Microsoft Word, convert it to .docx with \"Save As\", and try again.",
            file=sys.stderr,
        )
        return 1
    if path.suffix.lower() != ".docx":
        print(f"The extension is not .docx: {args.docx_path}", file=sys.stderr)
        return 1

    from docx import Document
    from docx.opc.exceptions import PackageNotFoundError

    try:
        doc = Document(str(path))
    except PackageNotFoundError:
        print(f"Could not load it as .docx (it may be broken or an unsupported format): {args.docx_path}", file=sys.stderr)
        return 1
    except OSError as e:
        print(f"Failed to read the file: {e}", file=sys.stderr)
        return 1

    all_paragraphs = [{"index": i, "style": p.style.name if p.style is not None else None, "text": _paragraph_text(p._p)} for i, p in enumerate(doc.paragraphs)]
    total_paragraphs = len(all_paragraphs)
    offset = max(args.offset, 0)
    selected = all_paragraphs[offset : offset + args.limit]

    tables = [[[_cell_text(cell) for cell in row.cells] for row in table.rows] for table in doc.tables]

    # paragraphsとtablesは別々のフラットリストで返るため、両者の文書内での
    # 前後関係（どの段落とどの表が隣接しているか）が分からない。表の直前/直後に
    # 段落を挿入したい等、位置関係が必要な編集の判断材料として、本文（body）
    # 直下の子要素を文書順に並べたインデックスを別途返す。
    from docx.oxml.ns import qn

    p_index_by_elm = {p._p: i for i, p in enumerate(doc.paragraphs)}
    t_index_by_elm = {t._tbl: i for i, t in enumerate(doc.tables)}
    body_order = []
    for child in doc.element.body:
        if child.tag == qn("w:p") and child in p_index_by_elm:
            body_order.append({"type": "paragraph", "index": p_index_by_elm[child]})
        elif child.tag == qn("w:tbl") and child in t_index_by_elm:
            body_order.append({"type": "table", "index": t_index_by_elm[child]})
        elif child.tag == qn("w:sdt"):
            # コンテンツコントロール（目次・表紙・入力欄）の中身は paragraphs・tables に出てこない
            text = _block_text(child)
            if text.strip():
                body_order.append({"type": "content_control", "text": text})
    content_control_count = sum(1 for item in body_order if item["type"] == "content_control")

    # テキストボックスの文字も paragraphs に出てこない（古い Word 向けの写し mc:Fallback は同じ文字なので省く）
    text_boxes = []
    for box in doc.element.body.iter(qn("w:txbxContent")):
        text = _block_text(box)
        if not text.strip() or next(box.iterancestors(_FALLBACK_TAG), None) is not None:
            continue
        anchor = next((p_index_by_elm[a] for a in box.iterancestors(qn("w:p")) if a in p_index_by_elm), None)
        text_boxes.append({"paragraph_index": anchor, "text": text})

    # docx-edit/scripts/_track_changes.py を import する（1-B 相互import方式）
    _DOCX_EDIT_SCRIPTS = Path(__file__).resolve().parent.parent.parent / "docx-edit" / "scripts"
    if str(_DOCX_EDIT_SCRIPTS) not in sys.path:
        sys.path.append(str(_DOCX_EDIT_SCRIPTS))
    from _track_changes import count_revisions

    track_changes = count_revisions(doc)

    props = doc.core_properties
    core_properties = {
        "title": props.title or None,
        "author": props.author or None,
        "created": props.created.isoformat() if props.created else None,
        "modified": props.modified.isoformat() if props.modified else None,
    }

    # セクション（ページ設定）情報を取得
    sections_info = []
    for section in doc.sections:
        info = {
            "page_width_cm": _length_cm(section.page_width),
            "page_height_cm": _length_cm(section.page_height),
            "left_margin_cm": _length_cm(section.left_margin),
            "right_margin_cm": _length_cm(section.right_margin),
            "top_margin_cm": _length_cm(section.top_margin),
            "bottom_margin_cm": _length_cm(section.bottom_margin),
        }
        # ヘッダー・フッターの文字列（docx-edit の find_replace はここも置換する）。前のセクションと同じものは省く
        for key, part in (("header_text", section.header), ("footer_text", section.footer)):
            if part.is_linked_to_previous:
                continue
            text = "\n".join(p.text for p in part.paragraphs if p.text.strip())
            if text:
                info[key] = text
        sections_info.append(info)

    # 表の列幅を取得
    table_column_widths_list = []
    for table in doc.tables:
        col_widths = []
        for col in table.columns:
            width_cm = _length_cm(col.width) if col.width is not None else None
            col_widths.append(width_cm)
        table_column_widths_list.append(col_widths)

    # 挿入画像の幅・高さを取得（image_indexはdoc.inline_shapesの0始まり通し番号で、
    # docx-editのset_image_sizeが受け取るimage_indexと完全に一致する）
    inline_images = []
    for idx, inline_shape in enumerate(doc.inline_shapes):
        inline_images.append(
            {
                "image_index": idx,
                "width_cm": _length_cm(inline_shape.width) if inline_shape.width is not None else None,
                "height_cm": _length_cm(inline_shape.height) if inline_shape.height is not None else None,
            }
        )

    # 警告を生成
    warnings = []
    if sections_info:
        first_section = sections_info[0]
        page_width_cm = first_section["page_width_cm"]
        left_margin_cm = first_section["left_margin_cm"]
        right_margin_cm = first_section["right_margin_cm"]

        if page_width_cm is not None and left_margin_cm is not None and right_margin_cm is not None:
            usable_width_cm = page_width_cm - left_margin_cm - right_margin_cm

            # 表の列幅チェック
            for table_idx, col_widths in enumerate(table_column_widths_list, 1):
                if all(w is not None for w in col_widths):
                    total_width = sum(col_widths)
                    if total_width > usable_width_cm:
                        msg = f"The total column width of table {table_idx} ({total_width:.2f}cm) " f"exceeds the usable page width ({usable_width_cm:.2f}cm)"
                        warnings.append(msg)

            # 挿入画像のサイズチェック
            for img in inline_images:
                width_cm = img["width_cm"]
                if width_cm is not None and width_cm > usable_width_cm:
                    msg = (
                        f"The width ({width_cm:.2f}cm) of the inserted image (image_index={img['image_index']}) "
                        f"exceeds the page width ({usable_width_cm:.2f}cm)"
                    )
                    warnings.append(msg)

    result = {
        "path": str(path),
        "total_paragraphs": total_paragraphs,
        "start_index": offset if selected else None,
        "end_index": offset + len(selected) - 1 if selected else None,
        "paragraphs": selected,
        "table_count": len(tables),
        "tables": tables,
        "body_order": body_order,
        "core_properties": core_properties,
        "track_changes": track_changes,
        "sections": sections_info,
        "table_column_widths": table_column_widths_list,
        "inline_images": inline_images,
    }
    omitted = ["paragraphs", "tables", "body_order"]
    if text_boxes:
        result["text_boxes"] = text_boxes
        omitted.append("text_boxes")
    if warnings:
        result["warnings"] = warnings
    summary = summarize_result(result, omitted)
    if content_control_count:
        summary["content_control_count"] = content_control_count
    summary.update(write_json_result(result, "docx_read", path))
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
