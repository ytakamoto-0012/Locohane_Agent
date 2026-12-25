"""xlkit（excel-edit スキル）のグラフの体裁。

openpyxl 3.1 のグラフは、書かれていない項目を Excel が既定で補うため、そのままでは軸が表示されない・
タイトルがグラフに重なる・1系列の折れ線が点ごとに色分けされる。`style_chart()` は作り手が
指定しなかった項目だけを埋める（指定済みの色・軸・表示形式は変えない）。

run_script からは直接実行されない。xlkit から import して使う。
"""

from __future__ import annotations

from copy import copy

from openpyxl.chart.data_source import NumFmt
from openpyxl.chart.label import DataLabelList
from openpyxl.chart.marker import DataPoint, Marker
from openpyxl.chart.shapes import GraphicalProperties
from openpyxl.chart.text import RichText
from openpyxl.drawing.line import LineProperties
from openpyxl.drawing.text import CharacterProperties, Font as DrawingFont, Paragraph, ParagraphProperties
from openpyxl.utils import range_boundaries

_GRID = "E3E6EA"
_AXIS = "BFC5CC"
_TEXT = "595959"
_TITLE_TEXT = "333333"
_LINE_WIDTH = 28575  # 2.25pt（EMU）
_MAX_MARKED_POINTS = 24  # これより点が多い折れ線にはマーカーを付けない（つぶれて見えるため）
_DEFAULT_GAP_WIDTH = 150


def _char(size: float, color: str, font: str | None, *, bold: bool = False) -> CharacterProperties:
    props = CharacterProperties(sz=int(size * 100), b=bold, solidFill=color)
    if font:
        props.latin = DrawingFont(typeface=font)
        props.ea = DrawingFont(typeface=font)
    return props


def _rich(size: float, color: str, font: str | None) -> RichText:
    props = _char(size, color, font)
    return RichText(p=[Paragraph(pPr=ParagraphProperties(defRPr=props), endParaRPr=copy(props))])


def _style_title(title, size: float, color: str, font: str | None, *, bold: bool) -> None:
    if title is None:
        return
    if title.overlay is None:
        title.overlay = False
    rich = title.tx.rich if title.tx is not None else None
    for paragraph in (rich.p if rich is not None else None) or []:
        for run in paragraph.r or []:
            if run.rPr is None:
                run.rPr = _char(size, color, font, bold=bold)


def _style_axis(axis, font: str | None, *, value_axis: bool) -> None:
    if axis is None:
        return
    if axis.delete is None:
        axis.delete = False
    if axis.txPr is None:
        axis.txPr = _rich(9, _TEXT, font)
    if axis.spPr is None:
        line = LineProperties(noFill=True) if value_axis else LineProperties(solidFill=_AXIS)
        axis.spPr = GraphicalProperties(ln=line)
    if axis.majorGridlines is not None and axis.majorGridlines.spPr is None:
        axis.majorGridlines.spPr = GraphicalProperties(ln=LineProperties(solidFill=_GRID, w=9525))
    if value_axis and axis.numFmt is None:
        axis.numFmt = NumFmt(formatCode="General", sourceLinked=True)
    _style_title(axis.title, 9, _TEXT, font, bold=False)


def _point_count(series) -> int:
    source = series.val or getattr(series, "yVal", None)
    ref = source.numRef.f if source is not None and source.numRef is not None else None
    if not ref:
        return 0
    try:
        min_col, min_row, max_col, max_row = range_boundaries(ref.rsplit("!", 1)[-1])
    except (ValueError, TypeError):
        return 0
    return max(max_row - min_row, max_col - min_col) + 1


def _has_color(props) -> bool:
    return props is not None and (props.solidFill is not None or props.gradFill is not None or props.noFill)


def _style_line_series(series, color: str) -> None:
    props = series.graphicalProperties
    if props is None:
        props = series.graphicalProperties = GraphicalProperties()
    if props.ln is None:
        props.ln = LineProperties()
    if props.ln.noFill:  # 点だけの散布図など、線を消してある
        return
    if props.ln.solidFill is None:
        props.ln.solidFill = color
        if props.ln.w is None:
            props.ln.w = _LINE_WIDTH
        # openpyxl は symbol の無い Marker を最初から入れておくので、それも「指定なし」とみなす
        if series.marker is None or (series.marker.symbol is None and not _has_color(series.marker.spPr)):
            if _point_count(series) <= _MAX_MARKED_POINTS:
                fill = GraphicalProperties(solidFill=color, ln=LineProperties(solidFill="FFFFFF"))
                series.marker = Marker(symbol="circle", size=7, spPr=fill)
            else:
                series.marker = Marker(symbol="none")
    if series.smooth is None:
        series.smooth = False


def _style_pie(chart, palette: list[str], font: str | None) -> None:
    for series in chart.ser:
        count = _point_count(series)
        if not series.dPt and 0 < count <= len(palette):
            series.dPt = [
                DataPoint(
                    idx=i, spPr=GraphicalProperties(solidFill=palette[i], ln=LineProperties(solidFill="FFFFFF", w=19050))
                )
                for i in range(count)
            ]
    if chart.dLbls is None and not any(s.dLbls is not None for s in chart.ser):
        labels = DataLabelList(showPercent=True, showVal=False, showSerName=False, showCatName=False, showLegendKey=False)
        labels.numFmt = "0%"
        if chart.tagname == "pieChart":
            labels.position = "outEnd"
        labels.txPr = _rich(9, _TEXT, font)
        chart.dLbls = labels


def style_chart(chart, *, single_color: str, palette: list[str], font: str | None) -> None:
    """グラフ1つ（`bar + line` の組み合わせを含む）の、指定されていない体裁を埋める。

    Args:
        single_color: 系列が1つのときの色（表の見出しと同じ色）。
        palette: 系列が2つ以上のときの色（順に使う。系列がこれより多ければ残りは Excel に任せる）。
        font: 文字のフォント名（None なら Excel の既定）。
    """
    parts = list(chart._charts)
    all_series = [s for part in parts for s in part.ser]
    colors = [single_color] if len(all_series) == 1 else palette
    is_pie = any(part.tagname in ("pieChart", "doughnutChart", "pie3DChart", "ofPieChart") for part in parts)

    if chart.roundedCorners is None:
        chart.roundedCorners = False
    if chart.graphical_properties is None:
        chart.graphical_properties = GraphicalProperties(solidFill="FFFFFF", ln=LineProperties(solidFill=_GRID))
    _style_title(chart.title, 13, _TITLE_TEXT, font, bold=True)

    index = 0
    for part in parts:
        if is_pie:
            _style_pie(part, palette, font)
            continue
        if part.varyColors is None:
            part.varyColors = False
        if part.tagname == "barChart":
            if part.gapWidth in (None, _DEFAULT_GAP_WIDTH):
                part.gapWidth = 60
            if part.overlap is None and part.grouping in ("stacked", "percentStacked"):
                part.overlap = 100
        for series in part.ser:
            color = colors[index] if index < len(colors) else None
            index += 1
            if color is None:
                continue
            if part.tagname in ("lineChart", "scatterChart"):
                _style_line_series(series, color)
            elif part.tagname in ("barChart", "areaChart") and not _has_color(series.graphicalProperties):
                series.graphicalProperties = GraphicalProperties(solidFill=color, ln=LineProperties(noFill=True))
        _style_axis(getattr(part, "x_axis", None), font, value_axis=part.tagname == "scatterChart")
        _style_axis(getattr(part, "y_axis", None), font, value_axis=True)

    legend = chart.legend
    if legend is not None:
        if len(all_series) == 1 and not is_pie:
            chart.legend = None
        else:
            if legend.overlay is None:
                legend.overlay = False
            if legend.position == "r" and not is_pie:
                legend.position = "b"
            if legend.txPr is None:
                legend.txPr = _rich(9, _TEXT, font)
