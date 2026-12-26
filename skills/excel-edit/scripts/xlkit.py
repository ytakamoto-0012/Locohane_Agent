"""excel-edit スキルの補助モジュール。`execute_python_code` で openpyxl を直接書くときに import する。

見た目の統一（見出し・罫線・縞模様・列幅・折り返し・グループ列の結合）と、保存時の
フォント名・折返し行の高さ・点検（lint）をここで引き受ける。モデルが書くのはデータの
組み立てとロジックだけなので、同じ内容を1セル1命令のJSONとして並べるより payload が
小さくなる（2026-11-06 決定論比較: 同一内容で script 766 chars / op list 5,391 chars）。

使い方（SKILL.md 参照）:

    import os, sys
    sys.path.insert(0, os.path.join(os.path.dirname(os.environ["AGENT_SRC_DIR"]), "skills", "excel-edit", "scripts"))
    from xlkit import new_workbook, open_workbook, write_table, write_note, merge_same, kind_colors, add_chart, save

保存時の点検（lint）は同じフォルダの _lint.py、配色テーマは
office_shared/office_theme.py を共有する（excel-read と同じ基準で警告を出すため）。
"""

from __future__ import annotations

import json
import re
import sys
from copy import copy
from dataclasses import dataclass, field
from datetime import date, time, timedelta
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

_SKILLS_DIR = Path(__file__).resolve().parent.parent.parent
_OFFICE_SHARED = _SKILLS_DIR / "office_shared"
if str(_OFFICE_SHARED) not in sys.path:
    sys.path.append(str(_OFFICE_SHARED))

from excel_common import (  # noqa: E402
    _DEFAULT_COLUMN_WIDTH,
    _display_width,
    backup_before_overwrite,
    column_width,
    exceeds_column_width,
    existing_cells,
    existing_rows,
    register_output_path,
)
from office_theme import CHART_PALETTE, THEMES, resolve_theme  # noqa: E402

_CJK_FONT = "Yu Gothic"
_DEFAULT_LATIN_FONTS = {None, "Calibri"}
_CJK_RE = re.compile(r"[\u3000-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff00-\uffef]")

__all__ = [
    "THEMES",
    "Table",
    "add_chart",
    "fill",
    "kind_colors",
    "merge_same",
    "new_workbook",
    "open_workbook",
    "save",
    "write_note",
    "write_table",
]

# 罫線は薄い灰色にして、値と見出しを目立たせる（黒の罫線は表全体が重く見える）
_THIN = Side(style="thin", color="C9CED6")
BORDER = Border(top=_THIN, bottom=_THIN, left=_THIN, right=_THIN)
_GROUP_LINE = Side(style="thin", color="7F8791")  # merge_same でまとめたグループの境目
_DEFAULT_COLORS = {"primary": "1F4E78", "text_on_primary": "FFFFFF"}
_NOTE_COLOR = "595959"
_MAX_AUTO_WIDTH = 60
_TITLE_SIZE = 16
_TITLE_HEIGHT = 32.0
_HEADER_HEIGHT = 27.0
_BODY_HEIGHT = 22.0
# 高さを書いていない行の高さ。日本語版 Excel では 15pt より低くなるため、グラフが重ならないよう低めに数える
_DEFAULT_ROW_HEIGHT = 13.0
# 1行の高さ ÷ 文字サイズ（Yu Gothic 11pt の1行は Excel で 18.75pt）
_LINE_RATIO = 1.65
# 字下げ1つ分の幅（列幅の単位で。安全側に大きめ）
_INDENT_WIDTH = 2
# この表示幅までの文字列だけの列（月・種別・○×など）は中央に揃える
_CENTER_TEXT_WIDTH = 6

# 種別ごとの行の色（淡い色。黒い文字が読める）。kind_colors() が出てきた順に割り当てる
_KIND_FILLS = ["DCE9F7", "FCE8D9", "E1F0DA", "FFF2CC", "EADFF3", "D6EFED", "FADFE6", "E8E8E8"]
_PLACEHOLDERS = {"", "-", "－", "ー", "—", "–", "―"}
_TOTAL_LABELS = {"合計", "総合計", "総計", "計", "total", "grand total"}
# 桁区切りを自動で付ける列の見出し（金額・数量）と、付けない見出し（番号・割合・年など）
_AMOUNT_HEADER = re.compile(
    r"金額|価格|単価|売上|費|料金|額|円|数量|人数|件数|個数|台数|合計|小計|予算|実績|利益|原価|在庫"
    r"|\b(?:amount|price|cost|sales|total|subtotal|qty|quantity|budget|revenue|profit|stock)\b",
    re.IGNORECASE,
)
_NOT_AMOUNT_HEADER = re.compile(
    r"率|比|割合|平均|%|％|番|コード|年度?$|\b(?:ratio|rate|average|avg|no|id|code|year)\b", re.IGNORECASE
)


def _tint(color: str, amount: float) -> str:
    """色を白に近づける（amount=0 で元の色、1 で白）。"""
    return "".join(f"{round(int(color[i : i + 2], 16) * (1 - amount) + 255 * amount):02X}" for i in (0, 2, 4))


def fill(color: str) -> PatternFill:
    """RRGGBB の単色塗り。`cell.fill = fill("FFF2CC")` のように使う。"""
    return PatternFill(fill_type="solid", start_color=color, end_color=color)


def kind_colors(values) -> dict:
    """種別 → 行の色（淡い RRGGBB）の辞書。`row_fills=[colors[r[2]] for r in rows]` のように使う。

    出てきた順に決まった色を割り当てる。空・「-」と、9種類目以降は None（色なし。同じ色を
    別の種別に使い回すと見分けられないため）。
    """
    colors: dict = {}
    used = 0
    for value in values:
        if value in colors:
            continue
        if value is None or str(value).strip() in _PLACEHOLDERS or used >= len(_KIND_FILLS):
            colors[value] = None
            continue
        colors[value] = _KIND_FILLS[used]
        used += 1
    return colors


def new_workbook() -> Workbook:
    """シートが1枚も無い新しいブック。最初に `wb.create_sheet(名前)` でシートを作る。

    xlkit で一から組み立てたブックだと分かる印を付ける。保存時の日本語フォントの判定は
    save() の new ではなくこの印で決める（2026-11-07 evals xlkit run3: 修正のため同じ
    スクリプトを実行し直した worker が、既にあるファイルへ new=False で保存したところ
    Yu Gothic が付かず Calibri に戻った）。
    """
    wb = Workbook()
    wb.remove(wb.active)
    wb._xlkit_built_new = True
    return wb


def open_workbook(path) -> Workbook:
    """既存ファイルを開く。`.xlsm` はマクロを保ったまま開く（keep_vba=True）。

    開いた時点のセル（番地と配置の書式）を記録しておき、save() の仕上げ（フォント名・折返し行の
    高さ）は、その後に書いたセル・配置を変えたセルの行だけに行う。元からあるセルのフォントや、
    Excel が自動で合わせている行の高さを、触っていないシートまで書き換えないため。
    """
    path = Path(path)
    wb = load_workbook(path, keep_vba=path.suffix.lower() == ".xlsm")
    wb._xlkit_opened = True
    for ws in wb.worksheets:
        ws._xlkit_loaded = {key: cell._style.alignmentId for key, cell in ws._cells.items()}
        ws._xlkit_loaded_charts = list(ws._charts)  # 元からあるグラフの体裁は変えない
        for chart in ws._charts:
            # openpyxl は角丸の設定を読み落とし、書かずに保存すると Excel が角丸で表示する
            if chart.roundedCorners is None:
                chart.roundedCorners = False
    return wb


@dataclass
class Table:
    """write_table が書いた範囲（行・列は1始まり）。"""

    title_row: int | None
    header_row: int | None
    first_row: int  # 本体の最初の行
    last_row: int  # 本体の最後の行
    first_col: int
    last_col: int
    total_row: int | None = None  # 合計行（最後の行）。無ければ None
    color: str = _DEFAULT_COLORS["primary"]  # 見出しの色
    headers: list = field(default_factory=list)
    row_fills: list | None = None

    def column_letter(self, offset: int) -> str:
        """表の左から offset 番目（0始まり）の列の文字。"""
        return get_column_letter(self.first_col + offset)


def write_table(
    ws,
    rows: list[list[object]],
    top_left: str = "A1",
    *,
    title: str | None = None,
    header: bool = True,
    theme: str | None = None,
    banded: bool = True,
    row_fills: list[str | None] | None = None,
    number_formats: dict[int, str] | None = None,
    freeze: bool = True,
    total_row: bool | None = None,
) -> Table:
    """見出し付きの表を書いて体裁を整え、書いた範囲を返す。

    Args:
        ws: 書き込み先のシート。
        rows: 行のリスト。header=True なら rows[0] が見出し行。
        top_left: 表（title があればタイトル行）の左上のセル。
        title: 表の上に1行置くタイトル（表の幅で結合・大きめの太字・見出しと同じ色）。
        header: rows[0] を見出しとして装飾するか。
        theme: 配色テーマ名（THEMES のキー。既定は濃紺の見出し）。
        banded: 本体の1行おきに見出しの色をごく薄くした色を付けるか。row_fills で色を付けた行には付けない。
        row_fills: 本体の各行の塗り（RRGGBB または None）。要素数は本体の行数（見出しを除く）。
        number_formats: {列の位置(0始まり): 表示形式} 例 {3: "#,##0"}。書かなかった列のうち、見出しが
            金額・数量の列と合計行で合計している列には、値が整数なら "#,##0" を付ける（付けたくなければ "General" を渡す）。
        freeze: 見出しの下で枠を固定するか。
        total_row: 最後の行を合計行として太字・塗り・上の線で目立たせるか。省略すると、
            最後の行の左から2列以内に「合計」「総計」「計」「Total」があれば合計行とみなす。
    """
    from openpyxl.utils.cell import coordinate_from_string, column_index_from_string

    rows = [list(r) if r is not None else [] for r in rows]
    col_letter, start_row = coordinate_from_string(top_left)
    first_col = column_index_from_string(col_letter)
    width = max((len(r) for r in rows), default=1)
    last_col = first_col + width - 1
    body_count = len(rows) - (1 if header and rows else 0)
    if row_fills is not None and len(row_fills) != body_count:
        raise ValueError(f"row_fills has {len(row_fills)} items but the table body has {body_count} rows (header excluded)")

    colors = resolve_theme(theme) if theme else _DEFAULT_COLORS
    row = start_row
    title_row = None
    if title is not None:
        title_row = row
        cell = ws.cell(row=row, column=first_col, value=title)
        cell.font = Font(bold=True, size=_TITLE_SIZE, color=colors["primary"])
        cell.alignment = Alignment(vertical="center", wrap_text=True)
        if last_col > first_col:
            ws.merge_cells(start_row=row, start_column=first_col, end_row=row, end_column=last_col)
        row += 1

    header_row = None
    body = rows
    if header and rows:
        header_row = row
        edge, divider = Side(style="thin", color=colors["primary"]), Side(style="thin", color="FFFFFF")
        header_border = Border(top=edge, bottom=edge, left=divider, right=divider)
        for offset, value in enumerate(rows[0]):
            cell = ws.cell(row=row, column=first_col + offset, value=value)
            cell.font = Font(bold=True, color=colors["text_on_primary"])
            cell.fill = fill(colors["primary"])
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            cell.border = header_border
        body = rows[1:]
        row += 1

    headers = [str(h) if h is not None else "" for h in rows[0]] if header and rows else []
    centered = {c for c in range(width) if _is_short_text_column(body, c)}
    if total_row is None:
        total_row = len(body) > 1 and any(
            isinstance(v, str) and v.strip().lower() in _TOTAL_LABELS for v in body[-1][:2]
        )
    formats = {**_amount_formats(headers, body, has_total=bool(total_row)), **(number_formats or {})}
    numeric = {c for c in range(width) if c in formats or any(_is_number(r[c]) for r in body if c < len(r))}
    band = _tint(colors["primary"], 0.95)
    first_row = row
    total_border = Border(top=Side(style="medium", color=colors["primary"]), bottom=_THIN, left=_THIN, right=_THIN)
    for index, values in enumerate(body):
        color = row_fills[index] if row_fills is not None else None
        is_total = bool(total_row) and index == len(body) - 1
        if color is None and is_total:
            color = _tint(colors["primary"], 0.85)
        elif color is None and banded and index % 2 == 1:
            color = band
        for offset in range(width):
            value = values[offset] if offset < len(values) else None
            cell = ws.cell(row=row, column=first_col + offset, value=value)
            cell.border = total_border if is_total else BORDER
            cell.alignment = _body_alignment(value, centered=offset in centered, numeric=offset in numeric)
            if is_total:
                cell.font = Font(bold=True)
            if color:
                cell.fill = fill(color)
            if offset in formats:
                cell.number_format = formats[offset]
        row += 1
    last_row = row - 1

    _autofit(ws, rows, first_col)
    _wrap_overflowing(ws, header_row or first_row, last_row, first_col, last_col)
    if title_row is not None:
        _fit_text_height(ws, title_row, first_col, last_col, title, size=_TITLE_SIZE, minimum=_TITLE_HEIGHT)
    if freeze and header_row is not None and not ws.freeze_panes:
        # 行だけを固定する（表が B 列以降から始まっても左の列は固定しない）。同じシートに表を縦に
        # 並べたとき、後の表の見出しで固定し直すと上の表まで丸ごと固定されてスクロールできないため、最初の表で決める。
        ws.freeze_panes = f"A{first_row}"
    table = Table(
        title_row,
        header_row,
        first_row,
        last_row,
        first_col,
        last_col,
        total_row=last_row if total_row and body else None,
        color=colors["primary"],
        headers=headers,
        row_fills=list(row_fills) if row_fills is not None else None,
    )
    tables = getattr(ws, "_xlkit_tables", None)
    if tables is None:
        tables = []
        ws._xlkit_tables = tables
    tables.append(table)
    return table


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_formula(value: object) -> bool:
    return isinstance(value, str) and value.startswith("=")


def _amount_formats(headers: list[str], body: list[list[object]], *, has_total: bool) -> dict[int, str]:
    """見出しが金額・数量の列と、合計行で合計している列のうち、値がすべて整数（または整数だけを使う数式）の列に付ける桁区切り。

    小数になりうる列に "#,##0" を付けると端数が見えなくなるため、小数・割り算・平均を含む列には付けない。
    """
    formats: dict[int, str] = {}
    has_decimals = any(isinstance(v, float) and not v.is_integer() for r in body for v in r)
    for offset, name in enumerate(headers):
        total = body[-1][offset] if has_total and offset < len(body[-1]) else None
        summed = _is_number(total) or (_is_formula(total) and "SUM" in total.upper())
        if _NOT_AMOUNT_HEADER.search(name) or not (summed or _AMOUNT_HEADER.search(name)):
            continue
        values = [r[offset] for r in body if offset < len(r) and r[offset] is not None]
        numbers = [v for v in values if _is_number(v)]
        formulas = [v for v in values if _is_formula(v)]
        others = [v for v in values if not _is_number(v) and not _is_formula(v)]
        if not (numbers or formulas) or any(str(v).strip() not in _PLACEHOLDERS for v in others):
            continue
        if any(isinstance(v, float) and not v.is_integer() for v in numbers):
            continue
        if numbers:  # 値の列の合計（=SUM(B3:B6)）は、その列が整数なら整数になる
            formulas = [f for f in formulas if not re.fullmatch(r"=SUM\([A-Z0-9:$]+\)", f, re.IGNORECASE)]
        if formulas and (has_decimals or any(re.search(r"[/.%&\"]|AVERAGE", f, re.IGNORECASE) for f in formulas)):
            continue
        formats[offset] = "#,##0"
    return formats


def _is_short_text_column(body: list[list[object]], offset: int) -> bool:
    values = [r[offset] for r in body if offset < len(r) and r[offset] is not None]
    return bool(values) and all(
        isinstance(v, str) and not _is_formula(v) and "\n" not in v and _display_width(v) <= _CENTER_TEXT_WIDTH
        for v in values
    )


def _body_alignment(value: object, *, centered: bool, numeric: bool) -> Alignment:
    """値の種類に合わせた配置（数値は右、日付と短い語は中央、文は左。左右は1字下げて罫線から離す）。"""
    if _is_number(value) or (numeric and (_is_formula(value) or str(value).strip() in _PLACEHOLDERS)):
        return Alignment(horizontal="right", vertical="center", indent=1)
    if _is_formula(value):
        return Alignment(vertical="center")  # 結果が数値か文字列か分からないので Excel に任せる
    if centered or isinstance(value, (bool, date, time, timedelta)):
        return Alignment(horizontal="center", vertical="center")
    return Alignment(horizontal="left", vertical="center", indent=1)


def write_note(ws, row: int, text: str, first_col: int = 1, last_col: int | None = None, *, bold: bool = False) -> None:
    """表の外に置く1行の文（前提・注記・凡例）を書く。

    表の幅（first_col〜last_col）で結合し、折り返して、全文が見える行の高さにする。
    1セルに書くだけだと、列幅を超えた部分が切れて見えなかった
    （2026-11-04 evals 001: 前提・注記の行が A 列だけに入り、表示が切れて検証NG）。
    """
    last_col = last_col or first_col
    cell = ws.cell(row=row, column=first_col, value=text)
    cell.alignment = Alignment(vertical="top", wrap_text=True)
    cell.font = Font(bold=True) if bold else Font(size=10, color=_NOTE_COLOR)
    if last_col > first_col:
        ws.merge_cells(start_row=row, start_column=first_col, end_row=row, end_column=last_col)
    _fit_text_height(ws, row, first_col, last_col, text, size=11 if bold else 10)


def merge_same(ws, column: str | int, first_row: int, last_row: int) -> list[str]:
    """列の中で同じ値が縦に続く部分を結合し、上下中央に揃える。結合した範囲を返す。

    月・分類などのグループ列を、行を組み立てた後でまとめて結合するのに使う
    （結合範囲を手で数えない）。値の無いセルは前の値の続きとはみなさない。
    write_table の表の中の列なら、グループの色を揃え（下記 _style_groups）、境目の線を少し濃くする。
    """
    col = column if isinstance(column, int) else _column_index(column)
    letter = get_column_letter(col)
    merged: list[str] = []
    table = next(
        (
            t
            for t in reversed(getattr(ws, "_xlkit_tables", None) or [])
            if t.first_col <= col <= t.last_col and t.first_row <= first_row and last_row <= t.last_row
        ),
        None,
    )
    groups: list[tuple[int, int]] = []
    start = first_row
    for r in range(first_row + 1, last_row + 2):
        value = ws.cell(row=r, column=col).value if r <= last_row else object()
        if value is not None and value == ws.cell(row=start, column=col).value:
            continue
        if r - 1 > start and ws.cell(row=start, column=col).value is not None:
            ws.merge_cells(f"{letter}{start}:{letter}{r - 1}")
            merged.append(f"{letter}{start}:{letter}{r - 1}")
        anchor = ws.cell(row=start, column=col)
        alignment = copy(anchor.alignment)
        alignment.vertical = "center"
        anchor.alignment = alignment
        if start != (table.total_row if table is not None else None):
            groups.append((start, r - 1))
        start = r
    if table is not None:
        _style_groups(ws, table, col, groups)
    return merged


def _style_groups(ws, table: Table, col: int, groups: list[tuple[int, int]]) -> None:
    """結合したグループのセルの塗りを揃え、グループの境目の線を濃くする。

    縞模様や種別の色のままだと、グループの先頭の行の色がグループ全体の色に見える
    （例: 5月の先頭が「作業」の緑なら、5月全体が緑になる）。行の色がグループごとに付いている
    （どのグループも中の全行が同じ色）ときは、その色を残す。
    """
    fills = [set(table.row_fills[s - table.first_row : e - table.first_row + 1]) for s, e in groups] if table.row_fills else []
    colored_by_group = any(e > s for s, e in groups) and bool(fills) and all(len(f) == 1 and None not in f for f in fills)
    for start, _end in groups:
        if not colored_by_group:
            ws.cell(row=start, column=col).fill = fill(_tint(table.color, 0.9))
        if col != table.first_col or start == table.first_row:
            continue
        for c in range(table.first_col, table.last_col + 1):
            for r, side in ((start - 1, "bottom"), (start, "top")):
                cell = ws.cell(row=r, column=c)
                border = copy(cell.border)
                setattr(border, side, _GROUP_LINE)
                cell.border = border


_CHART_KINDS = ("column", "bar", "line", "area", "pie")


def add_chart(
    ws,
    table: Table,
    kind: str,
    x: int | str,
    y: int | str | list[int | str],
    *,
    title: str | None = None,
    anchor: str | None = None,
    stacked: bool = False,
    to=None,
    width: float = 16.0,
    height: float = 8.0,
):
    """write_table の表からグラフを作って置き、openpyxl のグラフを返す（体裁は save が整える）。

    Args:
        ws: 表のあるシート。
        table: write_table の戻り値。合計行はグラフに含めない。
        kind: "column"（縦棒）・"bar"（横棒）・"line"・"area"・"pie"。
        x: 項目（横軸）の列。見出しの文字列か、表の左からの位置（0始まり）。
        y: 値の列（1つか、そのリスト）。
        anchor: 置く場所の左上のセル。省略すると表の右に、2つ目以降はその下に並べる。
        stacked: 積み上げにするか（column / bar / area）。
        to: 別のシートに置くとき、そのシート（省略すると ws）。
        width, height: 大きさ（cm）。
    """
    from openpyxl.chart import AreaChart, BarChart, LineChart, PieChart, Reference
    from openpyxl.chart.series_factory import SeriesFactory

    if kind not in _CHART_KINDS:
        raise ValueError(f"Unsupported chart kind: {kind!r} (supported: {', '.join(_CHART_KINDS)})")
    columns = [_table_column(table, c) for c in (y if isinstance(y, (list, tuple)) else [y])]
    if kind == "pie" and len(columns) != 1:
        raise ValueError("A pie chart takes one y column")
    last_row = table.last_row - 1 if table.total_row == table.last_row else table.last_row
    if last_row < table.first_row:
        raise ValueError("The table has no body rows to chart")

    chart = {"column": BarChart, "bar": BarChart, "line": LineChart, "area": AreaChart, "pie": PieChart}[kind]()
    if kind in ("column", "bar"):
        chart.type = "col" if kind == "column" else "bar"
    if kind == "bar":  # 表と同じ順（上から下）に並べ、値の軸は下に残す
        chart.x_axis.scaling.orientation = "maxMin"
        chart.y_axis.crosses = "max"
    if stacked and kind in ("column", "bar", "area"):
        chart.grouping = "stacked"
    for col in columns:
        first = table.header_row if table.header_row is not None else table.first_row
        values = Reference(ws, min_col=col, min_row=first, max_row=last_row)
        chart.series.append(SeriesFactory(values, title_from_data=table.header_row is not None))
    chart.set_categories(Reference(ws, min_col=_table_column(table, x), min_row=table.first_row, max_row=last_row))
    chart.title = title
    chart.width, chart.height = width, height

    target = to if to is not None else ws
    placed = getattr(target, "_xlkit_next_chart", None)
    if anchor is None:
        if placed is not None:
            anchor = placed
        elif target is ws:
            anchor = f"{get_column_letter(table.last_col + 2)}{table.title_row or table.header_row or table.first_row}"
        else:
            anchor = "A1" if not target._cells else f"A{target.max_row + 2}"
    target.add_chart(chart, anchor)
    target._xlkit_next_chart = _cell_below(target, anchor, height)
    return chart


def _table_column(table: Table, column: int | str) -> int:
    """見出しの文字列か表の左からの位置（0始まり）を、シートの列番号にする。"""
    if isinstance(column, str):
        if column not in table.headers:
            raise ValueError(f"No column {column!r} in the table (headers: {', '.join(table.headers)})")
        column = table.headers.index(column)
    if not 0 <= column <= table.last_col - table.first_col:
        raise ValueError(f"Column position {column} is outside the table (0 to {table.last_col - table.first_col})")
    return table.first_col + column


def _cell_below(ws, anchor: str, height_cm: float) -> str:
    """anchor に置いた高さ height_cm のグラフの下に、1行空けた位置のセル。"""
    from openpyxl.utils.cell import coordinate_from_string

    letter, row = coordinate_from_string(anchor)
    minimums = _table_row_heights(ws)
    remaining = height_cm / 2.54 * 72
    while remaining > 0:
        dim = ws.row_dimensions.get(row)  # [row] で引くと無い行の定義を作る
        remaining -= (dim.height if dim is not None else None) or minimums.get(row, _DEFAULT_ROW_HEIGHT)
        row += 1
    return f"{letter}{row + 1}"


def _table_row_heights(ws) -> dict[int, float]:
    """write_table で書いた見出し・本体の行の、最小の高さ。"""
    heights: dict[int, float] = {}
    for t in getattr(ws, "_xlkit_tables", None) or []:
        for r in range(t.first_row, t.last_row + 1):
            heights[r] = max(heights.get(r, 0.0), _BODY_HEIGHT)
        if t.header_row is not None:
            heights[t.header_row] = _HEADER_HEIGHT
    return heights


def save(wb, path, *, new: bool = False) -> dict:
    """保存して点検する。結果（パス・シートごとの要約・警告）を JSON で表示して返す。

    Args:
        wb: 保存するブック。
        path: 保存先（作業ディレクトリの中）。
        new: 新規作成なら True。既存ファイルを上書きする場合（new=False）は、
            保存前に同じフォルダへ `<名前>.bak_<日時>` としてバックアップを取る。
            new=True で既にファイルがあればエラー（取り違えて上書きしないため）。
            どちらも、同じ会話で xlkit が保存したファイル（自分の出力）なら、エラーにも
            バックアップにもせずそのまま上書きする。
    """
    from _lint import lint_sheet, sheet_summary

    path = Path(path).resolve()
    if path.suffix.lower() not in (".xlsx", ".xlsm"):
        # openpyxl は拡張子を見ずに xlsx の中身を書くため、.xls 等では Excel で開けないファイルになる
        raise ValueError(f"Save to a .xlsx (or .xlsm) path, not {path.suffix or 'a path without an extension'}: {path}")
    # 同じ会話で xlkit が保存したファイルは、修正のためにスクリプトを実行し直した結果なので、
    # そのまま上書きする（バックアップも取らない。2026-11-07 evals xlkit run1: 修正の worker が
    # 自分の出力を new=False で9回上書きし、.bak が9個たまった）。ユーザーのファイルは今までどおり
    # new=True なら拒否、new=False ならバックアップを取る。
    replaced_own_output = path.exists() and _is_own_output(path)
    if new and path.exists() and not replaced_own_output:
        raise FileExistsError(f"{path} already exists. Open it with open_workbook() and save with new=False to edit it")
    if path.suffix.lower() == ".xlsm" and getattr(wb, "vba_archive", None) is None:
        raise ValueError("Saving as .xlsm needs a workbook opened from an existing .xlsm with open_workbook() (keeps the macros)")
    if not wb.sheetnames:
        raise ValueError("The workbook has no sheets. Create one with wb.create_sheet(name)")
    warnings: list[str] = []
    if path.suffix.lower() != ".xlsm" and getattr(wb, "vba_archive", None) is not None:
        # マクロ付きのまま .xlsx へ保存すると、中身はマクロ有効ブックの形式になり Excel で開けない。
        # Excel の「マクロなしのブックとして保存」と同じく、マクロを外して保存する。
        wb.vba_archive = None
        warnings.append(
            f"{path.name}: the macros (VBA) of the .xlsm were not saved because the file is not .xlsm. "
            "To keep them, save to a .xlsm path"
        )
    backup = None if new or replaced_own_output else backup_before_overwrite(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    finalize_sheets(wb, new=new)
    wb.save(path)
    _remember_own_output(path)

    for ws in wb.worksheets:
        warnings.extend(lint_sheet(ws))
    result: dict = {"path": str(path), "sheets": [sheet_summary(ws) for ws in wb.worksheets]}
    if backup is not None:
        result["backup"] = str(backup)
    if replaced_own_output:
        result["replaced"] = "rebuilt the file this conversation saved before"
    ref = register_output_path(path, description="excel-edit output")
    if ref:
        result["ref"] = ref
    if warnings:
        result["warnings"] = warnings
    print(json.dumps(result, ensure_ascii=False))
    return result


def finalize_sheets(wb, *, new: bool) -> None:
    """保存直前に、フォント名・折返し行の高さ・印刷設定を確定させる（書かなかった分を埋める）。

    openpyxl はフォント名を書かなければ Calibri のまま、折返しセルがあっても行の高さを
    設定しない。どちらも開くアプリ・レンダリングで見え方が変わり、点検（lint）と検証役が
    NG にして修正往復が増えていた（2026-11-06 bench001: 臂3回で日本語フォント 0/3、
    折返し行の高さ欠落の中央値 37.5）。ここで固定すれば recipe を覚えていなくても出る。
    明示的に設定したフォント名・行の高さ・印刷設定は変えない。

    日本語フォントにするのは、xlkit で一から組み立てたブック（new_workbook() の印か new=True）と、
    既存ブックでも名前の付いたフォントが1つも無い（openpyxl 等で作られ、誰もフォントを
    選んでいない）ブックに日本語がある場合。既存ブックに名前の付いたフォントがあれば、
    シート（無ければブック）で一番多い名前に揃える（元ファイルの見た目を変えない）。

    既存ブック（open_workbook() で開いたもの）では、開いた後に書いたセルのフォントと、それらの
    セル・配置を変えたセルがある行の高さだけを整える。元からあるセル・触っていないシートは変えない。
    open_workbook() を通さずに load_workbook() で開いたブックは、write_table で表を書いたシートだけを整える。
    """
    built_new = new or bool(getattr(wb, "_xlkit_built_new", False))
    has_cjk = _workbook_has_cjk(wb)
    workbook_names = [name for ws in wb.worksheets for name in _named_fonts(ws)]
    if built_new:
        fallback = _CJK_FONT if has_cjk else None
    elif workbook_names:
        fallback = max(set(workbook_names), key=workbook_names.count)
    else:
        fallback = _CJK_FONT if has_cjk else "Calibri"
    opened = bool(getattr(wb, "_xlkit_opened", False))
    for ws in wb.worksheets:
        font_keys, height_rows = _finalize_targets(ws, built_new=built_new, opened=opened)
        if font_keys is not _SKIP:
            _finalize_fonts(ws, _CJK_FONT if built_new and has_cjk else None, fallback, font_keys)
            _fit_wrapped_row_heights(ws, height_rows)
        _fit_print_setup(ws)
        tables = getattr(ws, "_xlkit_tables", None)
        if tables and not hasattr(ws, "_xlkit_loaded") and ws.sheet_view.showGridLines is None:
            ws.sheet_view.showGridLines = False  # 表の罫線だけを見せる（元からあるシートの表示は変えない）
        _style_new_charts(ws, tables, (_CJK_FONT if has_cjk else None) if built_new else fallback)


def _style_new_charts(ws, tables: list[Table] | None, font: str | None) -> None:
    """このブックを開いた後に足したグラフの、指定されていない体裁を整える。"""
    loaded = getattr(ws, "_xlkit_loaded_charts", None)
    if loaded is None and not (tables or getattr(ws.parent, "_xlkit_built_new", False) or getattr(ws.parent, "_xlkit_opened", False)):
        return  # load_workbook() で開いたブックは、元からあるグラフを見分けられない
    from _charts import style_chart

    color = tables[0].color if tables else _DEFAULT_COLORS["primary"]
    for chart in ws._charts:
        if not any(chart is c for c in loaded or []):
            style_chart(chart, single_color=color, palette=CHART_PALETTE, font=font)


# _finalize_targets が「このシートは整えない」を表す印
_SKIP = object()


def _finalize_targets(ws, *, built_new: bool, opened: bool):
    """(フォント名を付けるセルの番地の集合, 高さを合わせる行の集合) を返す。None は「すべて」、_SKIP は「整えない」。"""
    if built_new:
        return None, None
    loaded = getattr(ws, "_xlkit_loaded", None)
    if loaded is None:
        # open_workbook() の後に作ったシートはすべて新しい。load_workbook() で開いたブックは表を書いたシートだけ。
        if opened or getattr(ws, "_xlkit_tables", None):
            return None, None
        return _SKIP, _SKIP
    font_keys = {key for key in ws._cells if key not in loaded}
    height_rows = {
        key[0] for key, cell in ws._cells.items() if key not in loaded or loaded[key] != cell._style.alignmentId
    }
    return font_keys, height_rows


def _own_outputs_file() -> Path | None:
    """この会話で xlkit が保存したファイルの記録（`_tmp_<thread_id>/xlkit/outputs.json`）。

    パスメモリーの説明文では判定できない（xlkit が "excel-edit output" と登録した直後に、
    execute_python_code の新規ファイル登録が同じパスの説明を上書きする。2026-11-07 evals xlkit
    run2: 自分の出力と判定できず、実行し直した save(new=True) が FileExistsError になった）ため、
    xlkit 自身の記録を会話の一時フォルダに置く。会話の外（テスト・手動実行）では None。
    """
    import os

    if not (os.environ.get("AGENT_EXEC_TMP_NAME") or os.environ.get("AGENT_THREAD_ID")):
        return None
    src_dir = os.environ.get("AGENT_SRC_DIR")
    if not src_dir:
        return None
    if src_dir not in sys.path:
        sys.path.insert(0, src_dir)
    try:
        import path_memory
    except ImportError:
        return None
    return path_memory.exec_tmp_dir("xlkit") / "outputs.json"


def _load_own_outputs(record: Path) -> dict:
    try:
        data = json.loads(record.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _file_signature(path: Path) -> list[int]:
    stat = path.stat()
    return [stat.st_size, stat.st_mtime_ns]


def _is_own_output(path: Path) -> bool:
    """この会話で xlkit が保存し、その後だれも書き換えていないファイルか。"""
    record = _own_outputs_file()
    if record is None or not path.exists():
        return False
    return _load_own_outputs(record).get(str(path.resolve())) == _file_signature(path)


def _remember_own_output(path: Path) -> None:
    record = _own_outputs_file()
    if record is None:
        return
    outputs = _load_own_outputs(record)
    outputs[str(path.resolve())] = _file_signature(path)
    try:
        record.write_text(json.dumps(outputs, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


# 用紙（A4・余白 0.7 インチ）に 100% で入る列幅の合計の目安（列幅の単位で）。
_PORTRAIT_WIDTH = 94
_LANDSCAPE_WIDTH = 140


def _fit_print_setup(ws) -> None:
    """write_table で表を書いたシートの印刷設定を、表が読める形にそろえる（設定済みなら変えない）。

    openpyxl の既定（縦・100%）のままだと、列幅の広い表は横に何ページにも分かれて
    印刷される（2026-11-07 evals xlkit run2: 列幅60の列が2つある表が月間3頁・週間6頁に
    分かれると検証役が指摘）。横幅を1ページに収め（縦は成り行き）、表が縦向きの用紙に
    収まらない幅なら横向きにし、最初の表の見出し行を各ページの先頭に繰り返す。
    """
    tables = getattr(ws, "_xlkit_tables", None)
    if not tables:
        return
    props = ws.sheet_properties.pageSetUpPr
    if ws.page_setup.orientation is not None or ws.page_setup.fitToWidth is not None or (props is not None and props.fitToPage):
        return
    first_col = min(t.first_col for t in tables)
    last_col = max(t.last_col for t in tables)
    width = _print_width(ws, first_col, last_col)
    beside = any(_chart_column(chart) > last_col for chart in ws._charts)  # 表の右にグラフがある
    ws.page_setup.orientation = "landscape" if width > _PORTRAIT_WIDTH or beside else "portrait"
    if ws.print_options.horizontalCentered is None:
        ws.print_options.horizontalCentered = True
    if props is None:
        from openpyxl.worksheet.properties import PageSetupProperties

        ws.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)
    else:
        props.fitToPage = True
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    header_row = tables[0].header_row
    if header_row is not None and not ws.print_title_rows:
        ws.print_title_rows = f"{header_row}:{header_row}"


def _chart_column(chart) -> int:
    """グラフの左上のセルの列番号。"""
    from openpyxl.utils.cell import coordinate_from_string

    anchor = chart.anchor
    if isinstance(anchor, str):
        return _column_index(coordinate_from_string(anchor)[0])
    start = getattr(anchor, "_from", None)
    return start.col + 1 if start is not None else 0


def _print_width(ws, first_col: int, last_col: int) -> float:
    return sum(column_width(ws, c) or _DEFAULT_COLUMN_WIDTH for c in range(first_col, last_col + 1))


def _column_index(letter: str) -> int:
    from openpyxl.utils import column_index_from_string

    return column_index_from_string(letter)


def _autofit(ws, rows: list[list[object]], first_col: int) -> None:
    """全角を2文字と数えた幅に合わせて列幅を広げる（狭めない・上限60）。

    数値は桁区切り・通貨記号の分を足した幅で数える（そのままの桁数だと "#,##0" で ### になる）。
    """
    widths: dict[str, float] = {}
    for values in rows:
        for offset, value in enumerate(values):
            letter = get_column_letter(first_col + offset)
            widths[letter] = max(widths.get(letter, 0.0), _value_width(value))
    for letter, width in widths.items():
        target = min(max(width + 4, 8), _MAX_AUTO_WIDTH)
        current = column_width(ws, letter)
        if current is None:
            ws.column_dimensions[letter].width = max(target, _DEFAULT_COLUMN_WIDTH)
        elif target > current:
            ws.column_dimensions[letter].width = target


def _value_width(value: object) -> float:
    if _is_formula(value):
        return min(_display_width(value), 14)  # 表示されるのは結果なので、長い数式に合わせて広げない
    if not _is_number(value):
        return max((_display_width(line) for line in str(value).split("\n")), default=0.0) if value is not None else 0.0
    text = f"{value:,.2f}" if isinstance(value, float) and not value.is_integer() else f"{int(value):,}"
    return len(text) + 1


def _wrap_overflowing(ws, min_row: int, max_row: int, min_col: int, max_col: int) -> None:
    """列幅の上限でも収まらない文字列のセルに折り返しを付ける。"""
    for col in range(min_col, max_col + 1):
        width = column_width(ws, col)
        for r in range(min_row, max_row + 1):
            cell = ws.cell(row=r, column=col)
            if not isinstance(cell.value, str) or cell.alignment.wrap_text:
                continue
            usable = width - _INDENT_WIDTH * int(cell.alignment.indent or 0) if width is not None else None
            if "\n" in cell.value or exceeds_column_width(cell.value, usable):
                alignment = copy(cell.alignment)
                alignment.wrap_text = True
                cell.alignment = alignment


def _fit_text_height(
    ws, row: int, min_col: int, max_col: int, text: str, *, size: float = 11, minimum: float = 0.0
) -> None:
    """折り返したタイトル・注記が隠れない行の高さにする（縮めない）。"""
    import math

    total = sum(column_width(ws, c) or _DEFAULT_COLUMN_WIDTH for c in range(min_col, max_col + 1))
    # 列幅は 11pt の文字で数えるため、大きい文字はその分だけ幅を取るものとして数える
    lines = sum(max(1, math.ceil(_display_width(part) * size / 11 / max(total - 1, 1))) for part in str(text).split("\n"))
    height = min(max(size * _LINE_RATIO * lines + 4, minimum), 409)
    current = ws.row_dimensions[row].height
    if current is None or height > current:
        ws.row_dimensions[row].height = height


def _workbook_has_cjk(wb) -> bool:
    for ws in wb.worksheets:
        for cell in existing_cells(ws):
            if isinstance(cell.value, str) and _CJK_RE.search(cell.value):
                return True
    return False


def _named_fonts(ws) -> list[str]:
    """シートのセルに明示的に付いたフォント名（既定の Calibri・名前なしを除く）。"""
    return [
        cell.font.name
        for cell in existing_cells(ws)
        if cell.font is not None and cell.font.name not in _DEFAULT_LATIN_FONTS
    ]


def _finalize_fonts(ws, cjk_font: str | None, fallback: str | None, keys: set | None = None) -> None:
    """openpyxl が名前を書かなかったフォント（既定の Calibri）に名前を付ける。

    cjk_font（xlkit で組み立てた日本語のブック）があればそれへ、無ければそのシートで明示的に
    名前の付いたフォントの中で一番多い名前に、それも無ければ fallback（finalize_sheets が
    ブック全体から決めた名前）に揃える。名前の付いたフォント（元ファイル由来のもの）は変えない。
    既定フォントはモデルが選んだ名前ではないため、Calibri のまま残るとシート内でそのセルだけ
    違う名前に見える。keys を渡したら、その番地のセル（開いた後に書いたセル）だけを変える。
    """
    names = _named_fonts(ws)
    target = cjk_font or (max(set(names), key=names.count) if names else (fallback or "Calibri"))
    for cell in existing_cells(ws):
        if keys is not None and (cell.row, cell.column) not in keys:
            continue
        font = cell.font
        if font is None or font.name not in _DEFAULT_LATIN_FONTS or font.name == target:
            continue
        if cell.value is None and not cell.has_style:
            continue
        new_font = copy(font)
        new_font.name = target
        if new_font.size is None:
            new_font.size = 11
        cell.font = new_font


def _fit_wrapped_row_heights(ws, rows: set | None = None) -> None:
    """高さ未設定の行のうち、折り返すセルがある行に、収まる行数分の高さを付ける（明示した高さは変えない）。

    rows を渡したら、その行（開いた後に書いた・配置を変えたセルがある行）だけを見る。
    write_table で書いた表の行には、折り返しが無くても余白のある最小の高さを付ける。
    """
    import math

    merged_width: dict[tuple[int, int], int] = {}
    covered: set[tuple[int, int]] = set()
    for rng in ws.merged_cells.ranges:
        if rng.min_row != rng.max_row:
            # 縦に結合したセルは複数行に広がるので、1行の高さを決める材料にしない
            for r in range(rng.min_row, rng.max_row + 1):
                for c in range(rng.min_col, rng.max_col + 1):
                    covered.add((r, c))
            continue
        merged_width[(rng.min_row, rng.min_col)] = rng.max_col
        for c in range(rng.min_col + 1, rng.max_col + 1):
            covered.add((rng.min_row, c))

    def col_width(col: int) -> float:
        return column_width(ws, col) or _DEFAULT_COLUMN_WIDTH

    minimums = _table_row_heights(ws)
    for r, row in existing_rows(ws):
        if rows is not None and r not in rows and r not in minimums:
            continue
        if ws.row_dimensions[r].height is not None:
            continue
        lines_needed = 1
        size = 11.0
        for cell in row:
            if (r, cell.column) in covered or not isinstance(cell.value, str) or not cell.alignment.wrap_text:
                continue
            end_col = merged_width.get((r, cell.column), cell.column)
            width = sum(col_width(c) for c in range(cell.column, end_col + 1))
            usable = max(width - 1 - _INDENT_WIDTH * int(cell.alignment.indent or 0), 1)
            lines = sum(max(1, math.ceil(_display_width(part) / usable)) for part in cell.value.split("\n"))
            if lines > lines_needed:
                lines_needed = lines
                size = float(cell.font.size or 11) if cell.font is not None else 11.0
        if lines_needed > 1:
            height = round(lines_needed * size * _LINE_RATIO + 4, 1)
            ws.row_dimensions[r].height = min(max(height, minimums.get(r, 0.0)), 409)
        elif r in minimums:
            ws.row_dimensions[r].height = minimums[r]
