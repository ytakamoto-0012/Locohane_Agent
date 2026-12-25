"""Track Changes（変更履歴）用のoxmlヘルパー。

python-docxにはTrack Changes（<w:ins>/<w:del>）用の高レベルAPIが無いため、
create_docx.py の _add_page_number_field と同じ「OxmlElement + qn() で
要素を直接組み立てる」イディオムで実装する。

run_script からは直接実行されない。_ops.py から import して使う。
docx-read/scripts/read_docx.py も count_revisions 用にこのファイルを
sys.path 経由で直接importする（複製ではなく実体を1箇所に集約する1-B方式）。
"""

from __future__ import annotations

import copy
from datetime import datetime, timezone

DEFAULT_AUTHOR = "AI Agent"


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# Word は文の移動を w:moveFrom（元の場所）と w:moveTo（移動先）で記録する。元の場所は削除、移動先は挿入と同じ扱い。
_INSERTED_TAGS = ("w:ins", "w:moveTo")
_DELETED_TAGS = ("w:del", "w:moveFrom")
_MOVE_RANGE_TAGS = ("w:moveFromRangeStart", "w:moveFromRangeEnd", "w:moveToRangeStart", "w:moveToRangeEnd")


def _revision_roots(doc) -> list:
    """変更履歴が入りうる部分（本文と、すべてのヘッダー・フッター）の要素。

    find_replace はヘッダー・フッターも変更履歴付きで置換するため、本文だけを見ると
    件数・受け入れ・却下からヘッダー・フッターの分が漏れる。
    """
    from docx.opc.constants import RELATIONSHIP_TYPE as RT

    roots = [doc.element.body]
    for rel in doc.part.rels.values():
        if rel.reltype in (RT.HEADER, RT.FOOTER) and not rel.is_external:
            roots.append(rel.target_part.element)
    return roots


def _iter_tags(doc, tags: tuple) -> list:
    from docx.oxml.ns import qn

    names = [qn(tag) for tag in tags]
    return [el for root in _revision_roots(doc) for el in root.iter(*names)]


def count_revisions(doc) -> dict:
    """本文・ヘッダー・フッターの挿入／削除（移動を含む）の件数を返す（read_docx.py から利用）。"""
    insertion_count = len(_iter_tags(doc, _INSERTED_TAGS))
    deletion_count = len(_iter_tags(doc, _DELETED_TAGS))
    return {
        "has_pending_revisions": bool(insertion_count or deletion_count),
        "insertion_count": insertion_count,
        "deletion_count": deletion_count,
    }


def _next_revision_id(doc) -> int:
    """文書内の既存 w:ins/w:del の w:id 最大値+1を返す。

    呼び出すたびに文書全体を再走査するが、1回の編集で発行するidは
    せいぜい数十件程度のため実用上問題にならない。直前に追加した
    要素を含めて正しく次のidを算出できるシンプルさを優先する。
    """
    from docx.oxml.ns import qn

    max_id = 0
    for el in _iter_tags(doc, _INSERTED_TAGS + _DELETED_TAGS):
        try:
            max_id = max(max_id, int(el.get(qn("w:id"), "0")))
        except ValueError:
            pass
    return max_id + 1


def _make_revision_wrapper(tag: str, revision_id: int, author: str, date: str):
    from docx.oxml.ns import qn
    from docx.oxml.shared import OxmlElement

    el = OxmlElement(tag)
    el.set(qn("w:id"), str(revision_id))
    el.set(qn("w:author"), author)
    el.set(qn("w:date"), date)
    return el


def _clone_run_shell(orig_r):
    """rPr（書式）だけをコピーした空の<w:r>を返す。"""
    from docx.oxml.ns import qn
    from docx.oxml.shared import OxmlElement

    new_r = OxmlElement("w:r")
    rpr = orig_r.find(qn("w:rPr"))
    if rpr is not None:
        new_r.append(copy.deepcopy(rpr))
    return new_r


def _append_text(run_el, text: str, *, as_delete: bool = False):
    from docx.oxml.ns import qn
    from docx.oxml.shared import OxmlElement

    t = OxmlElement("w:delText" if as_delete else "w:t")
    t.set(qn("xml:space"), "preserve")
    t.text = text
    run_el.append(t)
    return run_el


def run_text(r_element) -> str:
    from docx.oxml.ns import qn

    return "".join(t.text or "" for t in r_element.findall(qn("w:t")))


def is_plain_text_run(r_element) -> bool:
    """<w:t>とrPr以外の子（tab/br/field等）を持たないrunのみ対象とする。"""
    from docx.oxml.ns import qn

    allowed = {qn("w:rPr"), qn("w:t")}
    return all(child.tag in allowed for child in r_element)


def apply_tracked_replace_to_run(doc, r_element, old_text: str, new_text: str, occurrence: str, author: str, date: str) -> int:
    """r_element内のold_textをtrack changes付きでnew_textに置き換える。

    マッチ箇所を「前方テキストrun」+「w:delでラップした旧テキストrun」+
    「w:insでラップした新テキストrun（new_textが空でなければ）」+
    「後方テキストrun」に分割し、元runの位置に addprevious で差し込む。
    戻り値は置換件数。
    """
    text = run_text(r_element)
    if old_text not in text:
        return 0

    # w:idは呼び出し時点のdoc全体を1回だけ走査して開始値を決め、以降は
    # ローカルでインクリメントする（新規要素はこの時点でまだツリーに
    # 接続されていないため、要素を作るたびに再走査すると同じidが
    # 採番されてしまう）。
    next_id = _next_revision_id(doc)

    new_elements = []
    cursor = 0
    count = 0
    limit = 1 if occurrence == "first" else None

    while True:
        pos = text.find(old_text, cursor)
        if pos == -1 or (limit is not None and count >= limit):
            break
        if pos > cursor:
            r = _clone_run_shell(r_element)
            _append_text(r, text[cursor:pos])
            new_elements.append(r)

        del_wrap = _make_revision_wrapper("w:del", next_id, author, date)
        next_id += 1
        r = _clone_run_shell(r_element)
        _append_text(r, old_text, as_delete=True)
        del_wrap.append(r)
        new_elements.append(del_wrap)

        if new_text:
            ins_wrap = _make_revision_wrapper("w:ins", next_id, author, date)
            next_id += 1
            r = _clone_run_shell(r_element)
            _append_text(r, new_text)
            ins_wrap.append(r)
            new_elements.append(ins_wrap)

        cursor = pos + len(old_text)
        count += 1

    if count == 0:
        return 0

    if cursor < len(text):
        r = _clone_run_shell(r_element)
        _append_text(r, text[cursor:])
        new_elements.append(r)

    for el in new_elements:
        r_element.addprevious(el)
    r_element.getparent().remove(r_element)
    return count


def _tidy_table(table) -> None:
    """行が無くなった表を取り除く（行の無い w:tbl は、Word が壊れた文書として扱う）。"""
    from docx.oxml.ns import qn
    from docx.oxml.shared import OxmlElement

    if table.tag != qn("w:tbl") or table.find(".//" + qn("w:tr")) is not None:
        return
    parent = table.getparent()
    if parent is None:
        return
    parent.remove(table)
    if parent.tag == qn("w:tc") and parent.find(qn("w:p")) is None:
        parent.append(OxmlElement("w:p"))  # セルには段落が1つ要る


def _merge_with_next_paragraph(paragraph) -> None:
    """段落記号を取り除く（次の段落とつなげる）。つなげる段落が無ければ何もしない。

    Word と同じく、残るのは後ろの段落の記号（＝段落の書式）。中身がもう無い段落は、段落ごと消えることになる。
    """
    from docx.oxml.ns import qn

    p_pr = paragraph.find(qn("w:pPr"))
    if paragraph.getparent() is None or (p_pr is not None and p_pr.find(qn("w:sectPr")) is not None):
        return
    following = paragraph.getnext()
    while following is not None and following.tag in (qn("w:bookmarkStart"), qn("w:bookmarkEnd")):
        following = following.getnext()
    content = [child for child in paragraph if child.tag != qn("w:pPr")]
    if following is None or following.tag != qn("w:p"):
        # 次が表なら、空になった段落だけを消す（セル・本文の最後の段落は残す）
        if following is not None and following.tag == qn("w:tbl") and not content:
            previous = paragraph.getprevious()
            if previous is None or previous.tag != qn("w:tbl"):  # 消すと前後の表がくっつく段落は残す
                paragraph.getparent().remove(paragraph)
        return
    position = 1 if following.find(qn("w:pPr")) is not None else 0
    for offset, child in enumerate(content):
        following.insert(position + offset, child)
    paragraph.getparent().remove(paragraph)


def _remove_row_or_element(revision) -> None:
    """取り除く側の変更履歴を消す。表の行の挿入・削除の印（w:trPr の中）なら行ごと、段落記号の印なら段落をつなげる。"""
    from docx.oxml.ns import qn

    parent = revision.getparent()
    holder = parent.getparent()
    if parent.tag == qn("w:trPr") and holder is not None and holder.getparent() is not None:
        table = holder.getparent()
        table.remove(holder)
        _tidy_table(table)
        return
    parent.remove(revision)
    if parent.tag == qn("w:rPr") and holder is not None and holder.tag == qn("w:pPr") and holder.getparent() is not None:
        _merge_with_next_paragraph(holder.getparent())


def _unwrap(revision) -> None:
    """残す側の変更履歴の印だけを外し、中身をその場に残す。"""
    for child in list(revision):
        revision.addprevious(child)
    revision.getparent().remove(revision)


def _remove_move_ranges(doc) -> None:
    for marker in _iter_tags(doc, _MOVE_RANGE_TAGS):
        marker.getparent().remove(marker)


# 書式だけの変更履歴（w:rPrChange 等）。中に変更前の書式を持つ。
_FORMAT_CHANGE_TAGS = ("w:rPrChange", "w:pPrChange", "w:tblPrChange", "w:trPrChange", "w:tcPrChange", "w:sectPrChange",
                       "w:tblGridChange", "w:tblPrExChange")
# 変更前の書式に含まれず、却下しても今のものを残す子要素
_KEPT_ON_FORMAT_REJECT = ("w:rPr", "w:sectPr", "w:ins", "w:del", "w:moveFrom", "w:moveTo", "w:headerReference", "w:footerReference")


def _resolve_format_changes(doc, *, accept: bool) -> int:
    """書式の変更履歴を受け入れる（印を外すだけ）か、却下する（変更前の書式へ戻す）。件数を返す。"""
    from docx.oxml.ns import qn

    changes = _iter_tags(doc, _FORMAT_CHANGE_TAGS)
    kept = {qn(tag) for tag in _KEPT_ON_FORMAT_REJECT}
    for change in changes:
        current = change.getparent()
        current.remove(change)
        old = next(iter(change), None)
        if accept or old is None:
            continue
        keep = [child for child in current if child.tag in kept]
        for child in list(current):
            current.remove(child)
        restored = [child for child in old if child.tag not in kept]
        # 参照（w:sectPr の先頭）は前、段落記号の書式・セクション・行の印（末尾）は後ろに置くのがスキーマの順
        references = [c for c in keep if c.tag in (qn("w:headerReference"), qn("w:footerReference"))]
        for child in [*references, *restored, *(c for c in keep if c not in references)]:
            current.append(child)
    return len(changes)


def _result(verb: str, inserted: list, deleted: list, formatted: int) -> dict:
    result = {f"{verb}_ins": len(inserted), f"{verb}_del": len(deleted)}
    if formatted:
        result[f"{verb}_format"] = formatted
    return result


def accept_all_changes(doc) -> dict:
    formatted = _resolve_format_changes(doc, accept=True)
    inserted = _iter_tags(doc, _INSERTED_TAGS)
    for el in inserted:
        _unwrap(el)
    deleted = _iter_tags(doc, _DELETED_TAGS)
    for el in deleted:
        _remove_row_or_element(el)
    _remove_move_ranges(doc)
    return _result("accepted", inserted, deleted, formatted)


def reject_all_changes(doc) -> dict:
    from docx.oxml.ns import qn

    formatted = _resolve_format_changes(doc, accept=False)
    inserted = _iter_tags(doc, _INSERTED_TAGS)
    for el in inserted:
        _remove_row_or_element(el)
    deleted = _iter_tags(doc, _DELETED_TAGS)
    for el in deleted:
        for del_text in list(el.iter(qn("w:delText"))):
            del_text.tag = qn("w:t")
        _unwrap(el)
    _remove_move_ranges(doc)
    return _result("rejected", inserted, deleted, formatted)
