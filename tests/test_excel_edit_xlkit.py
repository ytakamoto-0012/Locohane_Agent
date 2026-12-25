"""excel-edit スキルの補助モジュール xlkit のテスト。"""

import json
import sys
from pathlib import Path

import openpyxl
import pytest

_SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "skills" / "excel-edit" / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from xlkit import add_chart, kind_colors, merge_same, new_workbook, open_workbook, save, write_table  # noqa: E402


@pytest.fixture(autouse=True)
def _without_path_memory(monkeypatch):
    monkeypatch.delenv("AGENT_SRC_DIR", raising=False)


def _rgb(cell) -> str | None:
    if cell.fill.fill_type != "solid":
        return None
    return str(cell.fill.fgColor.rgb)[-6:]


def test_write_table_title_header_body_and_row_fills(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("AGENT_SRC_DIR", raising=False)
    wb = new_workbook()
    assert wb.sheetnames == []
    ws = wb.create_sheet("週間")
    body = [["4月", "第1週", "打ち合わせ"], ["4月", "第2週", "行事"], ["4月", "第3週", "片付け"], ["5月", "第1週", "-"]]
    t = write_table(ws, [["月", "週", "種別"]] + body, "A1", title="2026年 予定", row_fills=["E1D5E7", "DAEEF3", "E2EFDA", None])
    assert (t.title_row, t.header_row, t.first_row, t.last_row) == (1, 2, 3, 6)
    assert "A1:C1" in {str(r) for r in ws.merged_cells.ranges}
    assert ws["A2"].font.bold and _rgb(ws["A2"]) == "1F4E78"
    # 明示した色は縞模様で上書きされない
    assert [_rgb(ws.cell(row=r, column=1)) for r in range(3, 7)] == ["E1D5E7", "DAEEF3", "E2EFDA", "F4F6F8"]
    assert ws["B4"].border.top.style == "thin"
    assert ws.freeze_panes == "A3"
    # 全角は2文字として列幅を取る
    assert ws.column_dimensions["C"].width >= 12

    merged = merge_same(ws, "A", t.first_row, t.last_row)
    assert merged == ["A3:A5"]
    assert ws["A3"].alignment.vertical == "center"
    assert ws["A6"].alignment.vertical == "center"  # 1行だけのグループも縦中央

    out = tmp_path / "s.xlsx"
    result = save(wb, out, new=True)
    printed = json.loads(capsys.readouterr().out.strip())
    assert printed["path"] == str(out.resolve()) == result["path"]
    assert "backup" not in result
    assert openpyxl.load_workbook(out)["週間"]["C3"].value == "打ち合わせ"


def test_row_fills_length_mismatch_raises():
    ws = new_workbook().create_sheet("S")
    with pytest.raises(ValueError, match="row_fills"):
        write_table(ws, [["a"], [1], [2]], row_fills=["FFFFFF"])


def test_save_new_refuses_existing_and_edit_makes_backup(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("AGENT_SRC_DIR", raising=False)
    out = tmp_path / "b.xlsx"
    wb = new_workbook()
    wb.create_sheet("S")["A1"] = 1
    save(wb, out, new=True)
    with pytest.raises(FileExistsError):
        save(wb, out, new=True)
    wb2 = open_workbook(out)
    wb2["S"]["A1"] = 2
    result = save(wb2, out)
    assert Path(result["backup"]).exists()
    assert openpyxl.load_workbook(out)["S"]["A1"].value == 2


def test_save_warns_about_unmerged_runs_in_group_column(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("AGENT_SRC_DIR", raising=False)
    wb = new_workbook()
    ws = wb.create_sheet("S")
    t = write_table(ws, [["月", "x"], ["4月", 1], ["4月", 2], ["5月", 3], ["5月", 4]])
    ws.merge_cells(f"A{t.first_row}:A{t.first_row + 1}")
    result = save(wb, tmp_path / "w.xlsx", new=True)
    assert any("not merged" in w for w in result.get("warnings", []))


def test_save_rejects_new_xlsm_and_empty_workbook(tmp_path):
    wb = new_workbook()
    with pytest.raises(ValueError, match="no sheets"):
        save(wb, tmp_path / "e.xlsx", new=True)
    wb.create_sheet("S")
    with pytest.raises(ValueError, match="xlsm"):
        save(wb, tmp_path / "m.xlsm", new=True)


def test_write_note_merges_wraps_and_sets_height():
    from xlkit import write_note

    ws = new_workbook().create_sheet("S")
    t = write_table(ws, [["月", "内容", "備考"], ["4月", "a", "b"]])
    long_text = "前提: 準備・段取り・片付け・打ち合わせの時期は過去記録に無いため、一般的な基準による仮定です。" * 2
    write_note(ws, t.last_row + 2, long_text, last_col=t.last_col)
    row = t.last_row + 2
    assert f"A{row}:C{row}" in {str(r) for r in ws.merged_cells.ranges}
    assert ws.cell(row=row, column=1).alignment.wrap_text
    assert ws.row_dimensions[row].height > 15


def test_save_sets_cjk_font_for_new_workbook_with_japanese_text(tmp_path):
    wb = new_workbook()
    ws = wb.create_sheet("月別")
    write_table(ws, [["月", "予定"], ["4月", "打ち合わせ"]])
    save(wb, tmp_path / "jp.xlsx", new=True)

    saved = openpyxl.load_workbook(tmp_path / "jp.xlsx")["月別"]
    assert saved["A1"].font.name == "Yu Gothic"
    assert saved["B2"].font.name == "Yu Gothic"


def test_save_keeps_calibri_for_new_workbook_without_japanese_text(tmp_path):
    wb = new_workbook()
    ws = wb.create_sheet("S")
    write_table(ws, [["month", "plan"], ["April", "meeting"]])
    save(wb, tmp_path / "en.xlsx", new=True)

    saved = openpyxl.load_workbook(tmp_path / "en.xlsx")["S"]
    assert saved["A1"].font.name == "Calibri"


def test_save_names_fonts_of_existing_workbook_with_the_sheet_dominant_name(tmp_path):
    path = tmp_path / "book.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "S"
    ws["A1"] = "既存"
    ws["A1"].font = openpyxl.styles.Font(name="Meiryo")
    wb.save(path)

    wb2 = open_workbook(path)
    ws2 = wb2["S"]
    ws2["A2"] = "追記"  # openpyxlが作った名前なしのフォント
    save(wb2, path)

    saved = openpyxl.load_workbook(path)["S"]
    assert saved["A1"].font.name == "Meiryo"
    assert saved["A2"].font.name == "Meiryo"


def test_save_sets_heights_of_wrapped_data_rows(tmp_path):
    wb = new_workbook()
    ws = wb.create_sheet("S")
    long_text = "反省点：" + "あ" * 40  # 表示幅88（自動列幅の上限60を超える）
    t = write_table(ws, [["項目", "内容"], ["短い", "短い"], ["長い", long_text]])
    wrapped_row = t.last_row
    save(wb, tmp_path / "h.xlsx", new=True)

    saved = openpyxl.load_workbook(tmp_path / "h.xlsx")["S"]
    assert saved.cell(row=wrapped_row, column=2).alignment.wrap_text
    assert saved.row_dimensions[wrapped_row].height > 15


def test_save_keeps_an_explicit_row_height(tmp_path):
    wb = new_workbook()
    ws = wb.create_sheet("S")
    t = write_table(ws, [["項目", "内容"], ["a", "b"], ["c", "長テキスト長テキスト長テキスト長テキスト長テキスト長テキスト"]])
    wrapped_row = t.last_row
    ws.row_dimensions[wrapped_row].height = 20
    save(wb, tmp_path / "h2.xlsx", new=True)

    saved = openpyxl.load_workbook(tmp_path / "h2.xlsx")["S"]
    assert saved.row_dimensions[wrapped_row].height == 20


def test_rebuilt_new_workbook_saved_over_existing_file_still_gets_cjk_font(tmp_path):
    # 2026-11-07 evals xlkit run3: 実行し直したスクリプトが new=False で上書きすると Calibri に戻っていた
    path = tmp_path / "re.xlsx"
    for _ in range(2):
        wb = new_workbook()
        write_table(wb.create_sheet("月別"), [["月", "予定"], ["4月", "打ち合わせ"]])
        save(wb, path, new=not path.exists())

    saved = openpyxl.load_workbook(path)["月別"]
    assert saved["A1"].font.name == "Yu Gothic"
    assert saved["B2"].font.name == "Yu Gothic"


def test_existing_workbook_without_any_named_font_gets_cjk_font_on_new_cells_only(tmp_path):
    path = tmp_path / "plain.xlsx"
    wb = openpyxl.Workbook()
    wb.active.title = "S"
    wb.active["A1"] = "既存の日本語"
    wb.save(path)

    wb2 = open_workbook(path)
    wb2["S"]["A2"] = "追記"
    save(wb2, path)

    saved = openpyxl.load_workbook(path)["S"]
    # 元からあるセルのフォントは変えない（開いた後に書いたセルだけに名前を付ける）
    assert saved["A1"].font.name == "Calibri"
    assert saved["A2"].font.name == "Yu Gothic"


def test_save_of_an_existing_workbook_leaves_untouched_cells_sheets_and_rows_alone(tmp_path):
    from openpyxl.styles import Alignment, Font

    path = tmp_path / "user.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "編集する"
    ws["A1"] = "見出し"
    ws["A1"].font = Font(name="Meiryo")
    ws["B1"] = 1234
    ws["B1"].font = Font(name="Calibri")  # 日本語のブックで、数字だけ意図して Calibri にしたセル
    other = wb.create_sheet("触らない")
    other["A1"] = "とても長い説明の文がここに入っていて、折り返して表示される"
    other["A1"].alignment = Alignment(wrap_text=True)  # 高さは Excel の自動調整（未設定）
    wb.save(path)

    wb2 = open_workbook(path)
    wb2["編集する"]["A2"] = "追記した行"
    save(wb2, path)

    saved = openpyxl.load_workbook(path)
    assert saved["編集する"]["B1"].font.name == "Calibri"
    assert saved["編集する"]["A2"].font.name == "Meiryo"
    assert saved["触らない"]["A1"].font.name == "Calibri"
    assert saved["触らない"].row_dimensions[1].height is None


def test_save_sets_the_height_of_an_existing_row_whose_alignment_was_changed(tmp_path):
    from openpyxl.styles import Alignment

    path = tmp_path / "user.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "S"
    ws.column_dimensions["A"].width = 10
    ws["A1"] = "とても長い説明の文がここに入っていて、折り返して表示される"
    wb.save(path)

    wb2 = open_workbook(path)
    wb2["S"]["A1"].alignment = Alignment(wrap_text=True)
    save(wb2, path)

    assert openpyxl.load_workbook(path)["S"].row_dimensions[1].height is not None


def test_save_of_a_sparse_existing_sheet_does_not_create_empty_cells(tmp_path):
    path = tmp_path / "sparse.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws["A1"] = "見出し"
    ws["CV50000"] = "x"
    wb.save(path)

    wb2 = open_workbook(path)
    save(wb2, path)

    # 範囲内の全セル（約500万）を作っていれば、ここが数百万になり、保存に数十秒かかっていた
    assert len(wb2.active._cells) == 2


def test_save_as_xlsx_drops_the_macros_of_a_workbook_opened_with_keep_vba(tmp_path):
    import zipfile

    source = tmp_path / "book.xlsx"
    wb = openpyxl.Workbook()
    wb.active["A1"] = "x"
    wb.save(source)
    wb2 = openpyxl.load_workbook(source, keep_vba=True)  # .xlsm を open_workbook した状態と同じ
    assert wb2.vba_archive is not None

    out = tmp_path / "out.xlsx"
    result = save(wb2, out, new=True)

    with zipfile.ZipFile(out) as z:
        content_types = z.read("[Content_Types].xml").decode("utf-8")
    assert "macroEnabled" not in content_types
    assert any("macros" in w for w in result["warnings"])


def test_save_new_overwrites_its_own_output_of_this_conversation(tmp_path, monkeypatch):
    import xlkit

    path = tmp_path / "own.xlsx"
    monkeypatch.setattr(xlkit, "_own_outputs_file", lambda: tmp_path / "outputs.json")

    wb = new_workbook()
    wb.create_sheet("S")["A1"] = 1
    save(wb, path, new=True)
    wb = new_workbook()
    wb.create_sheet("S")["A1"] = 2
    result = save(wb, path, new=True)

    assert "replaced" in result and "backup" not in result
    assert openpyxl.load_workbook(path)["S"]["A1"].value == 2
    wb = open_workbook(path)
    wb["S"]["A1"] = 3
    result = save(wb, path, new=False)
    assert "replaced" in result and "backup" not in result
    assert openpyxl.load_workbook(path)["S"]["A1"].value == 3
    assert not list(tmp_path.glob("own.bak_*"))


def test_save_treats_a_file_changed_after_xlkit_saved_it_as_the_users(tmp_path, monkeypatch):
    import os
    import xlkit

    path = tmp_path / "changed.xlsx"
    monkeypatch.setattr(xlkit, "_own_outputs_file", lambda: tmp_path / "outputs.json")
    wb = new_workbook()
    wb.create_sheet("S")["A1"] = 1
    save(wb, path, new=True)
    other = openpyxl.Workbook()
    other.active["A1"] = "user edit"
    other.save(path)
    os.utime(path, ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns + 10_000_000))

    with pytest.raises(FileExistsError):
        save(_one_sheet(), path, new=True)
    result = save(open_workbook(path), path, new=False)
    assert "backup" in result


def _one_sheet():
    wb = new_workbook()
    wb.create_sheet("S")["A1"] = 9
    return wb


def test_save_fits_a_wide_table_to_one_landscape_page_and_repeats_the_header(tmp_path):
    wb = new_workbook()
    ws = wb.create_sheet("S")
    long = "長い説明" * 20
    write_table(ws, [["月", "内容", "備考"], ["4月", long, long]], "A1", title="予定")
    result = save(wb, tmp_path / "p.xlsx", new=True)

    saved = openpyxl.load_workbook(tmp_path / "p.xlsx")["S"]
    assert saved.page_setup.orientation == "landscape"
    assert saved.sheet_properties.pageSetUpPr.fitToPage
    assert saved.page_setup.fitToWidth == 1 and saved.page_setup.fitToHeight == 0
    assert saved.print_title_rows == "$2:$2"
    assert result["sheets"][0]["print"]["orientation"] == "landscape"


def test_save_keeps_a_narrow_table_portrait_and_an_explicit_print_setup(tmp_path):
    wb = new_workbook()
    narrow = wb.create_sheet("N")
    write_table(narrow, [["月", "x"], ["4月", 1]])
    explicit = wb.create_sheet("E")
    write_table(explicit, [["月", "x"], ["4月", 1]])
    explicit.page_setup.orientation = "landscape"
    plain = wb.create_sheet("P")
    plain["A1"] = "no table"
    save(wb, tmp_path / "q.xlsx", new=True)

    saved = openpyxl.load_workbook(tmp_path / "q.xlsx")
    assert saved["N"].page_setup.orientation == "portrait"
    assert saved["E"].page_setup.orientation == "landscape"
    assert not saved["E"].sheet_properties.pageSetUpPr.fitToPage
    assert saved["P"].page_setup.orientation is None


def test_save_warns_about_a_long_note_wrapped_in_one_narrow_cell(tmp_path):
    from openpyxl.styles import Alignment

    wb = new_workbook()
    ws = wb.create_sheet("S")
    ws["A1"] = "前提: 週は月曜始まり。予定日は過去5年の中央値から推定し、画像由来の値は要確認。" * 2
    ws["A1"].alignment = Alignment(wrap_text=True)
    write_table(ws, [["月", "週", "内容"], ["4月", "W1", "a"]], "A3")
    result = save(wb, tmp_path / "n.xlsx", new=True)
    assert any("write_note" in w and "A1" in w for w in result.get("warnings", []))


def test_save_does_not_warn_about_notes_written_with_write_note(tmp_path):
    from xlkit import write_note

    wb = new_workbook()
    ws = wb.create_sheet("S")
    t = write_table(ws, [["月", "週", "内容"], ["4月", "W1", "a"]])
    write_note(ws, t.last_row + 2, "前提: 週は月曜始まり。" * 6, last_col=t.last_col)
    result = save(wb, tmp_path / "n2.xlsx", new=True)
    assert not any("write_note" in w for w in result.get("warnings", []))


def test_save_warns_about_a_typed_weekday_that_does_not_match_the_date(tmp_path):
    # 2026-11-07 evals xlkit run2: 注記の「2027/1/1(日)」（実際は金曜）が再検証で NG になった
    from xlkit import write_note

    wb = new_workbook()
    ws = wb.create_sheet("S")
    t = write_table(ws, [["週", "日付"], ["第1週", "2026-12-28(月)〜2027-01-03(日)"]])
    write_note(ws, t.last_row + 2, "凡例: 2026-12-28(月)開始の週(2027/1/1(日)まで)。実施日2027年2月3日（水）", last_col=t.last_col)
    result = save(wb, tmp_path / "w.xlsx", new=True)
    weekday_warnings = [w for w in result.get("warnings", []) if "weekday" in w]
    assert len(weekday_warnings) == 1
    assert "2027/1/1(日)" in weekday_warnings[0] and "is 金" in weekday_warnings[0]
    assert "2026-12-28" not in weekday_warnings[0] and "2月3日" not in weekday_warnings[0]


def test_save_existing_book_keeps_untouched_column_widths(tmp_path):
    """列の幅を読んだだけで、未設定の列が幅13で保存されていた（openpyxl の column_dimensions[...] の既定）。"""
    from openpyxl.styles import Alignment

    path = tmp_path / "user.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    for r in range(1, 4):
        ws.cell(r, 1, f"v{r}")
    ws.column_dimensions["D"].width = 30
    wb.save(path)

    wb = open_workbook(path)
    ws = wb.active
    ws["A6"] = "これは長い注記の文章でありセルの幅を超えて折り返されるはずのテキストです"
    ws["A6"].alignment = Alignment(wrap_text=True)
    ws.merge_cells("A6:C6")
    save(wb, path)

    saved = openpyxl.load_workbook(path).active
    assert {k: d.width for k, d in saved.column_dimensions.items()} == {"D": 30.0}
    assert saved.row_dimensions[6].height and saved.row_dimensions[6].height > 15


def test_write_table_freezes_rows_only_and_first_table_wins(tmp_path):
    wb = new_workbook()
    ws = wb.create_sheet("S")
    write_table(ws, [["h1", "h2"], [1, 2]], "C2")
    assert ws.freeze_panes == "A3"
    write_table(ws, [["h1", "h2"], [1, 2]], "C10")
    assert ws.freeze_panes == "A3"


def test_write_table_number_column_is_wide_enough_for_separators(tmp_path):
    wb = new_workbook()
    ws = wb.create_sheet("S")
    write_table(ws, [["n"], [123456789]], "A1", number_formats={0: "#,##0"})
    assert ws.column_dimensions["A"].width >= len("123,456,789") + 1


def test_write_table_aligns_by_value_type_and_styles_the_total_row():
    from datetime import date

    ws = new_workbook().create_sheet("S")
    rows = [["月", "売上金額", "利益率", "年度", "摘要", "日付"]]
    rows += [["4月", 1200000, 0.25, 2026, "これは説明の文です", date(2026, 4, 1)], ["5月", None, 0.5, 2026, "-", None]]
    rows.append(["合計", "=SUM(B2:B3)", None, None, None, None])
    t = write_table(ws, rows)

    assert [ws.cell(2, c).alignment.horizontal for c in range(1, 7)] == ["center", "right", "right", "right", "left", "center"]
    assert [ws.cell(2, c).number_format for c in (2, 3, 4)] == ["#,##0", "General", "General"]
    assert ws["B4"].number_format == "#,##0" and ws["B4"].alignment.horizontal == "right"
    assert t.total_row == 4 and ws["A4"].font.bold and ws["A4"].border.top.style == "medium"
    assert not ws["A3"].font.bold
    # 指定した表示形式と total_row=False を優先する
    t = write_table(ws, rows, "A10", number_formats={1: "General"}, total_row=False)
    assert ws["B11"].number_format == "General" and t.total_row is None


def test_amount_format_is_not_added_where_it_could_hide_decimals():
    ws = new_workbook().create_sheet("S")
    write_table(ws, [["単価", "金額", "数量", "番号"], [1.5, "=A2*C2", 1000, 1000], [2, "=A3*C3", 2000, 1001]])
    assert [ws.cell(2, c).number_format for c in range(1, 5)] == ["General", "General", "#,##0", "General"]


def test_kind_colors_are_distinct_and_skip_placeholders():
    colors = kind_colors(["会議", "行事", "会議", "-", None] + [f"k{i}" for i in range(8)])
    used = [c for c in colors.values() if c]
    assert len(used) == len(set(used)) == 8
    assert colors["-"] is None and colors[None] is None and colors["k7"] is None


def test_merge_same_uses_a_neutral_group_color_and_read_table_still_reads_the_row_colors(tmp_path):
    from xlspec import Book

    wb = new_workbook()
    ws = wb.create_sheet("S")
    fills = ["DCE9F7", "FCE8D9", "E1F0DA"]
    t = write_table(ws, [["月", "予定"], ["4月", "a"], ["4月", "b"], ["5月", "c"]], row_fills=fills)
    merge_same(ws, "A", t.first_row, t.last_row)
    assert _rgb(ws["A2"]) == _rgb(ws["A4"]) not in fills
    assert ws["B4"].border.top.color.rgb == ws["B3"].border.bottom.color.rgb != ws["B2"].border.top.color.rgb
    save(wb, tmp_path / "g.xlsx", new=True)
    rows = Book(tmp_path / "g.xlsx").table("S")
    assert [r["_fill"] for r in rows[:2]] == fills[:2]

    # 色がグループごとに付いているときは、その色を残す
    t = write_table(ws, [["月", "予定"], ["4月", "a"], ["4月", "b"], ["5月", "c"]], "D1", row_fills=["DCE9F7", "DCE9F7", "E1F0DA"])
    merge_same(ws, "D", t.first_row, t.last_row)
    assert [_rgb(ws["D2"]), _rgb(ws["D4"])] == ["DCE9F7", "E1F0DA"]


def test_add_chart_leaves_out_the_total_row_and_save_styles_it(tmp_path):
    wb = new_workbook()
    ws = wb.create_sheet("S")
    t = write_table(ws, [["月", "売上", "原価"], ["4月", 10, 5], ["5月", 20, 8], ["合計", "=SUM(B2:B3)", "=SUM(C2:C3)"]])
    bar = add_chart(ws, t, "column", "月", ["売上", 2], title="比較", stacked=True)
    line = add_chart(ws, t, "line", 0, "売上")
    assert bar.anchor == "E1" and line.anchor.startswith("E") and int(line.anchor[1:]) > 10
    assert bar.ser[0].val.numRef.f == "'S'!$B$2:$B$3"
    with pytest.raises(ValueError, match="No column"):
        add_chart(ws, t, "line", "月", "利益")
    save(wb, tmp_path / "c.xlsx", new=True)

    assert bar.x_axis.delete is False and bar.y_axis.delete is False
    assert bar.title.overlay is False and bar.overlap == 100
    assert bar.ser[0].graphicalProperties.solidFill != bar.ser[1].graphicalProperties.solidFill
    assert line.legend is None and line.varyColors is False
    assert ws.sheet_view.showGridLines is False
    assert openpyxl.load_workbook(tmp_path / "c.xlsx")["S"].page_setup.orientation == "landscape"


def test_save_keeps_explicit_chart_settings_and_charts_of_an_existing_file(tmp_path):
    from openpyxl.chart import BarChart, Reference

    def plain_chart(ws):
        chart = BarChart()
        chart.add_data(Reference(ws, min_col=1, min_row=1, max_row=3), titles_from_data=True)
        return chart

    path = tmp_path / "user.xlsx"
    wb = openpyxl.Workbook()
    for r, v in enumerate(["x", 1, 2], start=1):
        wb.active.cell(r, 1, v)
    wb.active.add_chart(plain_chart(wb.active), "C1")
    wb.save(path)

    wb = open_workbook(path)
    old, new = wb.active._charts[0], plain_chart(wb.active)
    new.ser[0].graphicalProperties.solidFill = "FF0000"
    new.x_axis.delete = True
    wb.active.add_chart(new, "C20")
    save(wb, path)
    assert old.ser[0].graphicalProperties.solidFill is None and old.gapWidth == 150
    assert old.roundedCorners is False
    assert new.ser[0].graphicalProperties.solidFill.srgbClr == "FF0000" and new.x_axis.delete is True
    assert new.y_axis.delete is False
    assert wb.active.sheet_view.showGridLines is None
