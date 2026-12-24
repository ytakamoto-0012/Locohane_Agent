"""B-rep の形（CadQuery / OCP）→ ビューア用データ。cadquery が要る（サブプロセスで import する）。

- 面・エッジ・頂点の番号は、形全体に対する ``TopExp.MapShapes_s`` の順（0 始まり）。CadQuery の
  ``shape.Faces()`` / ``Workplane.faces().vals()`` と同じ順になる（tests/test_cad_export_mesh.py で確認）。
- 面に属さないエッジ・エッジに属さない頂点は ``"free": true``（ワイヤーやスケッチだけの形、DXF の開いた線・点）。
- STEP / IGES は XCAF で読み、アセンブリの部品（名前・配置・色）を「部品」として残す。DXF はレイヤーを部品とする。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Iterator

import numpy as np

import cadquery as cq
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepGProp import BRepGProp
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.Bnd import Bnd_Box
from OCP.GCPnts import GCPnts_TangentialDeflection
from OCP.GeomAbs import GeomAbs_CurveType, GeomAbs_SurfaceType
from OCP.GProp import GProp_GProps
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_REVERSED, TopAbs_VERTEX
from OCP.TopExp import TopExp
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS, TopoDS_Shape
from OCP.TopTools import TopTools_IndexedMapOfShape

from . import timing
from .features import model_digest, recognize_features
from .mesh_data import TooManyTrianglesError, build_viewer_data, hex_color, rnd, vec
from .profile_holes import recognize_profile_holes

# セレクタ候補を計算する上限（面・エッジ・頂点それぞれの数）。超えたら候補を付けない（時間がかかるため）。
SELECTOR_HINT_MAX_ENTITIES = 2000
# 読み込んだ CAD ファイルで B-rep の正しさの検査（BRepCheck_Analyzer）をする面の数の上限。超えたら省く
# （部品の多いアセンブリでは 1 万面あたり 10 秒ほどかかる。検査は CadQuery のコードで作った形の確認が主な目的なので、
# コードの形は面の数によらず検査する）。
BREP_CHECK_MAX_FILE_FACES = 5000
# 三角形に分ける前に正確な外接箱を求める面の数の上限（超えたら頂点の外接箱で分ける細かさを決める。shapes_to_viewer_data）。
EXACT_BBOX_MAX_FACES = 2000
# ">Z[k]" のような何番目かのセレクタを試す段数の上限（軸ごと）。
_NTH_SELECTOR_LEVELS = 12


@dataclass
class Part:
    """アセンブリの部品（STEP/IGES の XCAF の葉、DXF のレイヤー、コード実行では 1 つ）。"""

    name: str
    path: str
    shape: TopoDS_Shape
    color: tuple[int, int, int] | None = None
    # 部品の中の面ごとの色（XCAF で面に色が付いている場合）。キーは TopoDS_Face（配置後）。
    face_colors: list[tuple[TopoDS_Shape, tuple[int, int, int]]] = field(default_factory=list)
    # DXF のレイヤーの設定（色・線種・非表示・フリーズ・ロック）。ビューアのサイドバーに出し、
    # 非表示・フリーズのレイヤーは最初から隠す。DXF 以外は None。
    layer: dict[str, Any] | None = None
    # STEP / IGES（XCAF）の部品だけ: 形の定義のラベル、アセンブリの中のインスタンスのラベル（無ければ None）、
    # 製品の名前（インスタンスの名前と違うことがある）、配置、ラベルを持つ XCAF の文書（ラベルを使う間は生かしておく）。
    label: Any = None
    instance: Any = None
    product: str = ""
    loc: Any = None
    doc: Any = None


@dataclass
class Options:
    linear_deflection_ratio: float = 0.005
    angular_deflection_deg: float = 20.0
    # 三角形の辺の最小の長さ（モデルの単位）。角度の許容差は面の大きさによらず効くので、細かくすると小さいフィレット・穴まで
    # 1 周 360°÷角度 に分けて三角形が爆発的に増える。これより短い辺は作らない。0 以下なら OCCT 任せ（linear の 1/10 程度）。
    min_mesh_size: float = 1.0
    max_triangles: int = 3_000_000
    # CadQuery のセレクタの候補を求めるか（比べる前の形のように、選ばせない形では求めない）。
    selector_hints: bool = True
    # ゼブラ・曲率の表示に使う頂点ごとの法線と主曲率を求めるか（src/cad/analysis.py。比べる前の形・基準モデルでは求めない）。
    surface_analysis: bool = True
    # surface_analysis のときの角度の許容差（度）。ゼブラの縞は三角形の中で法線を線形に補間して描くので、
    # 表示用の角度が粗いと曲面の縞が三角形の辺で折れてガタガタになる。angular_deflection_deg 以上か 0 以下なら効かない。
    analysis_angular_deflection_deg: float = 0.1


class CadLoadError(ValueError):
    """CAD ファイルが読めない・形が空。"""


# ---------------------------------------------------------------------------
# 読み込み
# ---------------------------------------------------------------------------


def load_cad_file(path: str | Path, fmt: str) -> tuple[list[Part], str]:
    """B-rep 系の CAD ファイルを部品の一覧として読む。戻り値は (部品, 単位)。"""
    path = str(path)
    if fmt in ("STEP", "IGES"):
        return _load_xcaf(path, fmt), "mm"
    if fmt == "BREP":
        return [Part("model", "model", cq.importers.importBrep(path).val().wrapped)], "unknown"
    if fmt == "BIN":
        return [Part("model", "model", cq.importers.importBin(path).val().wrapped)], "unknown"
    if fmt == "DXF":
        return _load_dxf(path), "unknown"
    raise CadLoadError(f"Unsupported format: {fmt}")


def _label_name(label) -> str:
    from OCP.TDataStd import TDataStd_Name

    # 属性が無いラベルに FindAttribute を呼ぶと OCP がプロセスごと落ちることがあるので、先に有無を見る。
    if not label.IsAttribute(TDataStd_Name.GetID_s()):
        return ""
    attr = TDataStd_Name()
    if label.FindAttribute(TDataStd_Name.GetID_s(), attr):
        from .step_p21 import repair_mojibake

        # CadQuery が書いた STEP の日本語名は二重の UTF-8 になっている（step_p21.repair_mojibake）。
        return repair_mojibake(attr.Get().ToExtString())
    return ""


def _label_color(color_tool, label) -> tuple[int, int, int] | None:
    from OCP.Quantity import Quantity_Color, Quantity_TOC_sRGB
    from OCP.XCAFDoc import XCAFDoc_ColorType

    color = Quantity_Color()
    for kind in (XCAFDoc_ColorType.XCAFDoc_ColorSurf, XCAFDoc_ColorType.XCAFDoc_ColorGen):
        if color_tool.GetColor_s(label, kind, color):
            r, g, b = color.Values(Quantity_TOC_sRGB)
            return (round(r * 255), round(g * 255), round(b * 255))
    return None


def _load_xcaf(path: str, fmt: str) -> list[Part]:
    """STEP / IGES を XCAF で読み、アセンブリの葉（部品）を配置済みの形で返す。"""
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.TCollection import TCollection_ExtendedString
    from OCP.TDF import TDF_Label, TDF_LabelSequence
    from OCP.TDocStd import TDocStd_Document
    from OCP.XCAFDoc import XCAFDoc_DocumentTool

    if fmt == "STEP":
        from OCP.STEPCAFControl import STEPCAFControl_Reader as Reader
    else:
        from OCP.IGESCAFControl import IGESCAFControl_Reader as Reader

    doc = TDocStd_Document(TCollection_ExtendedString("XmlOcaf"))
    reader = Reader()
    reader.SetColorMode(True)
    reader.SetNameMode(True)
    reader.SetLayerMode(True)
    if fmt == "STEP":
        # GD&T（寸法・幾何公差・データム）と検証プロパティ（体積・面積・重心）も読む。
        # ユーザー定義属性は Python から一覧できず、材料は OCCT が製品に付いた文字列の属性を名前によらず材料と
        # みなしてしまうので、どちらもここでは読まず src/cad/step_p21.py で P21 から読む（保存時もそちらで書く）。
        reader.SetGDTMode(True)
        reader.SetMatMode(False)
        reader.SetPropsMode(True)
    if reader.ReadFile(path) != IFSelect_RetDone:
        raise CadLoadError(f"Could not read the {fmt} file: {path}")
    timing.mark("read_file")
    if not reader.Transfer(doc):
        raise CadLoadError(f"Could not convert the {fmt} file to shapes: {path}")
    timing.mark("transfer")
    shape_tool = XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())
    color_tool = XCAFDoc_DocumentTool.ColorTool_s(doc.Main())

    parts: list[Part] = []

    def walk(label, loc: TopLoc_Location, names: list[str], inherited: tuple[int, int, int] | None) -> None:
        name = _label_name(label)
        own_color = _label_color(color_tool, label) or inherited
        instance = None
        if shape_tool.IsReference_s(label):
            instance = label
            ref = TDF_Label()
            shape_tool.GetReferredShape_s(label, ref)
            loc = loc.Multiplied(shape_tool.GetLocation_s(label))
            ref_name = _label_name(ref)
            label = ref
            name = name or ref_name
            # インスタンス（配置）に付いた色は、定義の色より優先する（同じ部品を何回も使うとき、配置ごとに色を変えられる。
            # ビューアの「保存」も、何回も使う部品の色はインスタンスに付ける。step_xcaf.export_step_xcaf）。
            own_color = _label_color(color_tool, instance) or _label_color(color_tool, ref) or inherited
        path_names = [*names, name or f"part{len(parts) + 1}"]
        if shape_tool.IsAssembly_s(label):
            comps = TDF_LabelSequence()
            shape_tool.GetComponents_s(label, comps, False)
            for i in range(1, comps.Length() + 1):
                walk(comps.Value(i), loc, path_names, own_color)
            return
        shape = shape_tool.GetShape_s(label)
        if shape.IsNull():
            return
        located = shape.Moved(loc) if not loc.IsIdentity() else shape
        part = Part(
            path_names[-1], "/".join(path_names), located, own_color,
            label=label, instance=instance, product=_label_name(label) or path_names[-1], loc=loc, doc=doc,
        )
        # 面（サブシェイプ）単位の色。
        subs = TDF_LabelSequence()
        shape_tool.GetSubShapes_s(label, subs)
        for i in range(1, subs.Length() + 1):
            sub_label = subs.Value(i)
            sub_color = _label_color(color_tool, sub_label)
            if sub_color is None:
                continue
            sub_shape = shape_tool.GetShape_s(sub_label)
            sub_located = sub_shape.Moved(loc) if not loc.IsIdentity() else sub_shape
            part.face_colors.append((sub_located, sub_color))
        parts.append(part)

    roots = TDF_LabelSequence()
    shape_tool.GetFreeShapes(roots)
    for i in range(1, roots.Length() + 1):
        walk(roots.Value(i), TopLoc_Location(), [], None)
    if not parts:
        raise CadLoadError(f"The {fmt} file has no shapes: {path}")
    if fmt == "IGES":
        for part in parts:
            _sew(part)
    return parts


def _sew(part: Part) -> None:
    """IGES の面を縫い合わせる（IGES は面どうしのつながりを持たないことが多く、そのままでは
    隣り合う面がエッジ・頂点を共有せず、同じ位置に別々のエッジが重なって選びにくいため）。"""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Sewing

    sewing = BRepBuilderAPI_Sewing()
    sewing.Add(part.shape)
    sewing.Perform()
    sewed = sewing.SewedShape()
    if sewed.IsNull():
        return
    part.face_colors = [(sewing.Modified(s) if sewing.IsModified(s) else s, c) for s, c in part.face_colors]
    part.shape = sewed


# ブロック参照の入れ子をたどる深さの上限（自分自身を含む壊れたブロックで止まらなくならないように）。
_DXF_MAX_BLOCK_DEPTH = 16


def _dxf_flatten(entities: Any, layer: str | None = None, depth: int = 0) -> Iterator[tuple[str, Any]]:
    """DXF の要素を (レイヤー, 要素) に開く。ブロック参照（INSERT。配列を含む）は中の要素を置いた位置で、POLYLINE は線・円弧で返す。

    ブロックの中のレイヤー "0" の要素は、CAD と同じくブロック参照のレイヤーに属する。
    """
    for el in entities:
        own = el.dxf.get("layer", "0")
        name = layer if layer is not None and own == "0" else own
        kind = el.dxftype()
        try:
            if kind == "INSERT":
                if depth >= _DXF_MAX_BLOCK_DEPTH:
                    continue
                for ref in el.multi_insert() if el.mcount > 1 else (el,):
                    yield from _dxf_flatten(ref.virtual_entities(), name, depth + 1)
            elif kind in ("POLYLINE", "LWPOLYLINE"):
                for sub in el.virtual_entities():
                    yield name, sub
            else:
                yield name, el
        except Exception:  # noqa: BLE001 - 壊れた要素 1 つで図面全体を読めなくしない
            continue


def _dxf_edges(el: Any) -> list[cq.Edge]:
    """線の要素 1 つを CadQuery のエッジにする（描けない種類・つぶれた線は空）。"""
    from cadquery.occ_impl.importers.dxf import DXF_CONVERTERS

    kind = el.dxftype()
    if kind in ("CIRCLE", "ARC") and tuple(el.dxf.extrusion) != (0.0, 0.0, 1.0):
        # 裏向き（押し出し方向が -Z 等）の円・円弧の座標は要素ごとの座標系で書かれているので、図面の座標に直す。
        # CadQuery の変換は向きを見ないので、左右が逆の位置に出てしまう。
        try:
            if kind == "CIRCLE":
                center = el.ocs().to_wcs(el.dxf.center)
                return [cq.Edge.makeCircle(el.dxf.radius, cq.Vector(*center), cq.Vector(*el.dxf.extrusion))]
            a0 = el.dxf.start_angle
            sweep = (el.dxf.end_angle - a0) % 360 or 360
            if sweep == 360:
                return [cq.Edge.makeCircle(el.dxf.radius, cq.Vector(*el.ocs().to_wcs(el.dxf.center)), cq.Vector(*el.dxf.extrusion))]
            pts = [cq.Vector(*p) for p in el.vertices([a0, a0 + sweep / 2, a0 + sweep])]
            return [cq.Edge.makeThreePointArc(*pts)]
        except Exception:  # noqa: BLE001 - つぶれた円弧
            return []
    if kind not in DXF_CONVERTERS:
        return []
    edges = list(DXF_CONVERTERS[kind](el))
    if kind == "SPLINE" and not edges:
        # 通過点だけのスプラインと、閉じた印が付いているが両端の節点が重なったスプラインは、CadQuery の変換が捨てる。
        try:
            spline = el.copy()
            if not len(spline.control_points):
                spline.apply_construction_tool(el.construction_tool())
            spline.closed = False
            edges = list(DXF_CONVERTERS[kind](spline))
        except Exception:  # noqa: BLE001 - 点が足りない等
            return []
    return edges


def _dxf_wires(edges: list[cq.Edge], tol: float) -> list[cq.Shape]:
    """端の合うエッジをつないだワイヤー（cadquery の _dxf_convert と同じつなぎ方）。"""
    from OCP.ShapeAnalysis import ShapeAnalysis_FreeBounds
    from OCP.TopTools import TopTools_HSequenceOfShape

    if not edges:
        return []
    edges_in, wires_out = TopTools_HSequenceOfShape(), TopTools_HSequenceOfShape()
    for e in edges:
        edges_in.Append(e.wrapped)
    ShapeAnalysis_FreeBounds.ConnectEdgesToWires_s(edges_in, tol, False, wires_out)
    return [cq.Shape.cast(w) for w in wires_out]


def _load_dxf(path: str) -> list[Part]:
    """DXF をレイヤーごとの部品として読む。閉じた輪郭は面、開いた線は単独カーブ、POINT は単独の点。ブロック参照は中の要素に開く。"""
    import ezdxf
    from cadquery.occ_impl.shapes import sortWiresByBuildOrder

    doc = ezdxf.readfile(path)
    parts: list[Part] = []
    by_layer: dict[str, list[Any]] = {}
    for name, el in _dxf_flatten(doc.modelspace()):
        by_layer.setdefault(name, []).append(el)
    for layer, entities in by_layer.items():
        shapes: list[cq.Shape] = []
        wires = _dxf_wires([e for el in entities for e in _dxf_edges(el)], 1e-6)
        closed = [w for w in wires if w.IsClosed()]
        shapes.extend(w for w in wires if not w.IsClosed())
        if closed:
            for wire_set in sortWiresByBuildOrder(closed):
                try:
                    shapes.append(cq.Face.makeFromWires(wire_set[0], wire_set[1:]))
                except Exception:  # noqa: BLE001 - 面を張れない輪郭は線のまま見せる
                    shapes.extend(wire_set)
        for el in entities:
            if el.dxftype() == "POINT":
                shapes.append(cq.Vertex.makeVertex(*el.dxf.location.xyz))
        if shapes:
            settings, color = _dxf_layer_settings(doc, layer)
            parts.append(Part(layer, layer, cq.Compound.makeCompound(shapes).wrapped, color, layer=settings))
    if not parts:
        raise CadLoadError(f"The DXF file has no lines, curves or points that can be shown: {path}")
    return parts


def _dxf_layer_settings(doc, name: str) -> tuple[dict[str, Any], tuple[int, int, int] | None]:
    """DXF のレイヤー表の設定と、形に付ける色（ACI 7 = 白/黒は背景で変わる色なので付けない）。"""
    from ezdxf.colors import aci2rgb

    settings: dict[str, Any] = {"color": None, "aci": None, "linetype": None, "off": False, "frozen": False, "locked": False}
    if not doc.layers.has_entry(name):
        return settings, None
    entry = doc.layers.get(name)
    rgb = entry.rgb
    aci = entry.color
    if rgb is None and aci not in (None, 0, 7, 256):
        rgb = tuple(aci2rgb(aci))
    color = tuple(int(c) for c in rgb) if rgb is not None else None
    settings.update(
        color=hex_color(color) if color else None,
        aci=aci,
        linetype=entry.dxf.get("linetype"),
        off=bool(entry.is_off()),
        frozen=bool(entry.is_frozen()),
        locked=bool(entry.is_locked()),
    )
    return settings, color


def to_shape(obj: Any) -> cq.Shape | None:
    """CadQuery コードの結果（Workplane・Shape・Sketch・Assembly・Vector・Location・それらのリスト）を形にする。"""
    if obj is None:
        return None
    if isinstance(obj, cq.Shape):
        return obj
    if isinstance(obj, TopoDS_Shape):
        return cq.Shape.cast(obj)
    if isinstance(obj, cq.Assembly):
        return obj.toCompound()
    if isinstance(obj, cq.Sketch):
        faces = getattr(obj, "_faces", None)
        return cq.Shape.cast(faces.wrapped) if faces is not None else None
    if isinstance(obj, cq.Vector):
        return cq.Vertex.makeVertex(obj.x, obj.y, obj.z)
    if isinstance(obj, cq.Location):
        return to_shape(cq.Vector(obj.toTuple()[0]))
    if isinstance(obj, cq.Workplane):
        return to_shape(list(obj.vals()))
    if isinstance(obj, (list, tuple)):
        shapes = [s for s in (to_shape(o) for o in obj) if s is not None]
        if not shapes:
            return None
        return shapes[0] if len(shapes) == 1 else cq.Compound.makeCompound(shapes)
    return None


# ---------------------------------------------------------------------------
# ビューア用データ
# ---------------------------------------------------------------------------


def _index_map(shape: TopoDS_Shape, kind) -> TopTools_IndexedMapOfShape:
    m = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, kind, m)
    return m


def _adjacency(
    parent_map: TopTools_IndexedMapOfShape, kind, child_map: TopTools_IndexedMapOfShape, seam_of: bool = False
) -> tuple[list[list[int]], list[bool]]:
    """子（エッジ・頂点）ごとの、それを含む親（面・エッジ）の ID の一覧（昇順）。

    親ごとに子の小さな索引を作って逆に引く。``TopExp.MapShapesAndAncestors_s`` の結果の形のリストを Python で回すと
    1 件ごとに遅く（部品の多い STEP で数十秒かかった）、こちらは同じ結果を数十分の一の時間で出す。
    seam_of=True（親が面）のときは、その面の継ぎ目（円筒・球を閉じるため同じ面に 2 回属するエッジ）かも返す。
    """
    children: list[list[int]] = [[] for _ in range(child_map.Extent())]
    seam = [False] * child_map.Extent()
    for pi in range(1, parent_map.Extent() + 1):
        parent = parent_map.FindKey(pi)
        face = TopoDS.Face_s(parent) if seam_of else None
        sub = _index_map(parent, kind)
        for j in range(1, sub.Extent() + 1):
            child = sub.FindKey(j)
            ci = child_map.FindIndex(child) - 1
            if ci < 0:
                continue
            children[ci].append(pi - 1)
            if face is not None and BRep_Tool.IsClosed_s(TopoDS.Edge_s(child), face):
                seam[ci] = True
    return children, seam


def _diag(shape: TopoDS_Shape, *, exact: bool) -> float:
    """外接箱の対角の長さ。

    exact=True: 正確な外接箱（BRepBndLib.AddOptimal）。三角形に分けた後なら三角形を使うのですぐ終わる。
    exact=False: 頂点の点の外接箱（速い）。ふつうの形は角が頂点なので正確な値とほぼ同じになる。曲面が頂点の外へ大きく
    張り出す形（球・トーラス・継ぎ目だけの円筒など）で頂点の箱が形の定義からの粗い箱の半分に満たないときは、粗い箱を使う。
    """
    if exact:
        box = Bnd_Box()
        BRepBndLib.AddOptimal_s(shape, box)
        return _box_diag(box)
    points = Bnd_Box()
    vertices = _index_map(shape, TopAbs_VERTEX)
    for i in range(1, vertices.Extent() + 1):
        points.Add(BRep_Tool.Pnt_s(TopoDS.Vertex_s(vertices.FindKey(i))))
    rough = Bnd_Box()
    BRepBndLib.Add_s(shape, rough, False)
    by_points, by_geometry = _box_diag(points, 0.0), _box_diag(rough)
    return by_points if by_points >= by_geometry * 0.5 else by_geometry


def _box_diag(box: Bnd_Box, empty: float = 1.0) -> float:
    if box.IsVoid():
        return empty
    x0, y0, z0, x1, y1, z1 = box.Get()
    return math.sqrt((x1 - x0) ** 2 + (y1 - y0) ** 2 + (z1 - z0) ** 2) or empty


def _surface_props(f: TopoDS_Shape) -> tuple[float, tuple[float, float, float]]:
    """面の (面積, 重心)。CadQuery の Face.Area() と Face.Center() は同じ積分を別々にするので、1 回で両方を取る。"""
    props = GProp_GProps()
    BRepGProp.SurfaceProperties_s(f, props)
    c = props.CentreOfMass()
    return props.Mass(), (c.X(), c.Y(), c.Z())


def _pnt(p) -> list[float]:
    return vec((p.X(), p.Y(), p.Z()))


def _dir(d) -> list[float]:
    return vec((d.X(), d.Y(), d.Z()))


_SURFACE_NAMES = {
    GeomAbs_SurfaceType.GeomAbs_Plane: "PLANE",
    GeomAbs_SurfaceType.GeomAbs_Cylinder: "CYLINDER",
    GeomAbs_SurfaceType.GeomAbs_Cone: "CONE",
    GeomAbs_SurfaceType.GeomAbs_Sphere: "SPHERE",
    GeomAbs_SurfaceType.GeomAbs_Torus: "TORUS",
    GeomAbs_SurfaceType.GeomAbs_BezierSurface: "BEZIER",
    GeomAbs_SurfaceType.GeomAbs_BSplineSurface: "BSPLINE",
    GeomAbs_SurfaceType.GeomAbs_SurfaceOfRevolution: "REVOLUTION",
    GeomAbs_SurfaceType.GeomAbs_SurfaceOfExtrusion: "EXTRUSION",
    GeomAbs_SurfaceType.GeomAbs_OffsetSurface: "OFFSET",
}
_CURVE_NAMES = {
    GeomAbs_CurveType.GeomAbs_Line: "LINE",
    GeomAbs_CurveType.GeomAbs_Circle: "CIRCLE",
    GeomAbs_CurveType.GeomAbs_Ellipse: "ELLIPSE",
    GeomAbs_CurveType.GeomAbs_Hyperbola: "HYPERBOLA",
    GeomAbs_CurveType.GeomAbs_Parabola: "PARABOLA",
    GeomAbs_CurveType.GeomAbs_BezierCurve: "BEZIER",
    GeomAbs_CurveType.GeomAbs_BSplineCurve: "BSPLINE",
    GeomAbs_CurveType.GeomAbs_OffsetCurve: "OFFSET",
}


class _Repeats:
    """同じ形（TShape）を配置だけ変えて何度も使っている面・エッジ・部品を見つけ、2 個目以降の計算を 1 個目の結果の移動で済ませる。

    部品の多いアセンブリでは、同じ部品（ボルト等）の面の面積・法線・体積の積分や三角形の取り出しを配置ごとに繰り返すのが
    開く時間の大きな部分になるため。1 個目と、繰り返しの無い形は今までどおり直接求める。
    """

    def __init__(self) -> None:
        self._map = TopTools_IndexedMapOfShape()
        self._first: dict[tuple[int, Any], tuple[TopLoc_Location, Any]] = {}
        # 同じ部品の面・エッジは続けて並ぶので、最後に求めた移動を使い回す。
        self._last: tuple[TopLoc_Location, TopLoc_Location, tuple[np.ndarray, np.ndarray] | None] | None = None

    def key(self, shape: TopoDS_Shape) -> tuple[int, Any]:
        """配置を除いた形の番号と向き（向きが違えば法線・三角形の回り方が変わるので別の形とみなす）。"""
        return self._map.Add(shape.Located(TopLoc_Location())), shape.Orientation()

    def find(self, key: tuple[int, Any], shape: TopoDS_Shape) -> tuple[Any, np.ndarray, np.ndarray] | None:
        """1 個目があれば (その結果, 回転 3×3, 平行移動) を返す。移動が拡大・鏡映を含むときは None（直接求める）。"""
        hit = self._first.get(key)
        if hit is None:
            return None
        loc0, value = hit
        loc = shape.Location()
        if self._last is None or not (self._last[0].IsEqual(loc0) and self._last[1].IsEqual(loc)):
            self._last = (loc0, loc, _rigid_motion(loc0, loc))
        motion = self._last[2]
        return None if motion is None else (value, *motion)

    def add(self, key: tuple[int, Any], shape: TopoDS_Shape, value: Any) -> None:
        self._first.setdefault(key, (shape.Location(), value))


def _rigid_motion(loc0: TopLoc_Location, loc: TopLoc_Location) -> tuple[np.ndarray, np.ndarray] | None:
    """配置 loc0 の形を loc へ動かす (回転 3×3, 平行移動)。拡大・鏡映を含めば None。"""
    trsf = loc.Transformation().Multiplied(loc0.Transformation().Inverted())
    if trsf.IsNegative() or abs(trsf.ScaleFactor() - 1.0) > 1e-9:
        return None
    m = np.array([[trsf.Value(r, c) for c in range(1, 5)] for r in range(1, 4)])
    rot = m[:, :3]
    if np.abs(rot - np.eye(3)).max() < 1e-12:
        rot = np.eye(3)
    return rot, m[:, 3]


# 面・エッジの情報のうち、配置で動く点と向き。
_POINT_KEYS = ("center", "axisOrigin", "apex", "sphereCenter", "circleCenter", "ellipseCenter", "start", "end")
_DIRECTION_KEYS = ("normal", "normalAtCenter", "axisDirection", "direction")


def _moved_info(info: dict[str, Any], new_id: int, rot: np.ndarray, shift: np.ndarray) -> dict[str, Any]:
    """面・エッジの情報を剛体で動かした写し（長さ・面積・半径はそのまま。外接箱は呼び出し側で直す）。"""
    out = dict(info)
    out["id"] = new_id
    for k in _POINT_KEYS:
        if k in out:
            out[k] = vec(rot @ np.array(out[k]) + shift)
    for k in _DIRECTION_KEYS:
        if k in out:
            out[k] = vec(rot @ np.array(out[k]))
    return out


def _moved_face_info(info: dict[str, Any], face_id: int, f: TopoDS_Shape, rot: np.ndarray, shift: np.ndarray) -> dict[str, Any]:
    out = _moved_info(info, face_id, rot, shift)
    if "normal" in out:
        # 丸めた法線を回すと、原点から遠い平面の planeOffset の誤差が大きくなるので、面から求め直す。
        out["normal"] = vec(_plane_normal(f, BRepAdaptor_Surface(TopoDS.Face_s(f))))
    if out.get("planeOffset") is not None:
        out["planeOffset"] = rnd(float(np.dot(out["normal"], out["center"])))
    if np.array_equal(rot, np.eye(3)):
        box = info["bbox"]
        out["bbox"] = {"min": vec(np.add(box["min"], shift)), "max": vec(np.add(box["max"], shift)), "size": list(box["size"])}
    else:
        # 曲面の外接箱は回すと大きさが変わるので求め直す。
        out["bbox"] = _box_info(cq.Face(TopoDS.Face_s(f)).BoundingBox())
    return out


def _box_info(bb: Any) -> dict[str, Any]:
    return {"min": vec((bb.xmin, bb.ymin, bb.zmin)), "max": vec((bb.xmax, bb.ymax, bb.zmax)), "size": vec((bb.xlen, bb.ylen, bb.zlen))}


def _volume(shape: cq.Shape, repeats: _Repeats) -> float:
    """体積（同じ形の 2 個目以降は 1 個目の値。剛体の移動で変わらない）。"""
    key = repeats.key(shape.wrapped)
    hit = repeats.find(key, shape.wrapped)
    if hit is not None:
        return hit[0]
    value = shape.Volume()
    repeats.add(key, shape.wrapped, value)
    return value


def _face_info(face_id: int, f: TopoDS_Shape) -> tuple[dict[str, Any], float]:
    """面の情報と、丸める前の面積（形全体の表面積の合計に使う）。"""
    face = cq.Face(TopoDS.Face_s(f))
    adaptor = BRepAdaptor_Surface(face.wrapped)
    stype = adaptor.GetType()
    info: dict[str, Any] = {"id": face_id, "kind": "face", "geomType": _SURFACE_NAMES.get(stype, "OTHER")}
    area, center_xyz = _surface_props(face.wrapped)
    info["area"] = rnd(area)
    center = cq.Vector(*center_xyz)
    info["center"] = vec(center_xyz)
    try:
        if stype == GeomAbs_SurfaceType.GeomAbs_Plane:
            info["normal"] = vec(_plane_normal(face.wrapped, adaptor))
        else:
            info["normalAtCenter"] = vec(face.normalAt(center).toTuple())
    except Exception:  # noqa: BLE001 - 退化した面は法線を出さない
        pass
    if stype == GeomAbs_SurfaceType.GeomAbs_Plane:
        info["planeOffset"] = rnd(float(np.dot(info["normal"], info["center"]))) if "normal" in info else None
    elif stype == GeomAbs_SurfaceType.GeomAbs_Cylinder:
        cyl = adaptor.Cylinder()
        info.update(radius=rnd(cyl.Radius()), axisOrigin=_pnt(cyl.Location()), axisDirection=_dir(cyl.Axis().Direction()))
        concave = _cylinder_concave(face.wrapped, adaptor, cyl)
        if concave is not None:
            # true = 内向き（穴の内側の面）、false = 外向き（丸棒・ボスの外側の面）。
            info["concave"] = concave
    elif stype == GeomAbs_SurfaceType.GeomAbs_Cone:
        cone = adaptor.Cone()
        info.update(
            refRadius=rnd(cone.RefRadius()),
            semiAngleDeg=rnd(math.degrees(cone.SemiAngle())),
            apex=_pnt(cone.Apex()),
            axisDirection=_dir(cone.Axis().Direction()),
        )
    elif stype == GeomAbs_SurfaceType.GeomAbs_Sphere:
        sph = adaptor.Sphere()
        info.update(radius=rnd(sph.Radius()), sphereCenter=_pnt(sph.Location()))
    elif stype == GeomAbs_SurfaceType.GeomAbs_Torus:
        tor = adaptor.Torus()
        info.update(
            majorRadius=rnd(tor.MajorRadius()),
            minorRadius=rnd(tor.MinorRadius()),
            axisOrigin=_pnt(tor.Location()),
            axisDirection=_dir(tor.Axis().Direction()),
        )
    info["bbox"] = _box_info(face.BoundingBox())
    return info, area


def _plane_normal(face: TopoDS_Shape, adaptor: BRepAdaptor_Surface) -> tuple[float, float, float]:
    """平面の外向きの法線。どこでも同じなので、面の中心を面へ投影し直す normalAt を使わずに求める。"""
    axes = adaptor.Plane().Position()
    n = axes.XDirection().Crossed(axes.YDirection())
    if face.Orientation() == TopAbs_REVERSED:
        n.Reverse()
    return _xyz(n)


def _cylinder_concave(face: TopoDS_Shape, adaptor: BRepAdaptor_Surface, cyl) -> bool | None:
    """円柱面の外向きの法線（面の向きを考える）が軸の方を向いていれば True（穴）、外を向いていれば False。"""
    from OCP.BRepLProp import BRepLProp_SLProps

    try:
        u = (adaptor.FirstUParameter() + adaptor.LastUParameter()) / 2
        v = (adaptor.FirstVParameter() + adaptor.LastVParameter()) / 2
        props = BRepLProp_SLProps(adaptor, u, v, 1, 1e-9)
        if not props.IsNormalDefined():
            return None
        n = np.array(_xyz(props.Normal()))
        if face.Orientation() == TopAbs_REVERSED:
            n = -n
        p = np.array(_xyz(props.Value()))
        o = np.array(_xyz(cyl.Location()))
        d = np.array(_xyz(cyl.Axis().Direction()))
        radial = (p - o) - d * float((p - o) @ d)
        return bool(float(n @ radial) < 0)
    except Exception:  # noqa: BLE001 - 求められなければ付けない
        return None


def _edge_info(edge_id: int, e: TopoDS_Shape) -> dict[str, Any]:
    edge = cq.Edge(TopoDS.Edge_s(e))
    info: dict[str, Any] = {"id": edge_id, "kind": "edge"}
    if BRep_Tool.Degenerated_s(edge.wrapped):
        info.update(geomType="DEGENERATED", length=0.0)
        return info
    adaptor = BRepAdaptor_Curve(edge.wrapped)
    ctype = adaptor.GetType()
    info["geomType"] = _CURVE_NAMES.get(ctype, "OTHER")
    info["length"] = rnd(edge.Length())
    info["start"] = vec(edge.startPoint().toTuple())
    info["end"] = vec(edge.endPoint().toTuple())
    info["closed"] = bool(edge.IsClosed())
    if ctype == GeomAbs_CurveType.GeomAbs_Line:
        d = np.subtract(info["end"], info["start"])
        n = float(np.linalg.norm(d))
        if n > 0:
            info["direction"] = vec(d / n)
    elif ctype == GeomAbs_CurveType.GeomAbs_Circle:
        circ = adaptor.Circle()
        info.update(radius=rnd(circ.Radius()), circleCenter=_pnt(circ.Location()), axisDirection=_dir(circ.Axis().Direction()))
    elif ctype == GeomAbs_CurveType.GeomAbs_Ellipse:
        el = adaptor.Ellipse()
        info.update(majorRadius=rnd(el.MajorRadius()), minorRadius=rnd(el.MinorRadius()), ellipseCenter=_pnt(el.Location()))
    return info


# min_mesh_size で粗く分ける小さい円筒・球・トーラス・円錐の面の、角度の許容差の上限（度。以前の表示の既定と同じ）。
SMALL_FACE_MAX_ANGLE_DEG = 20.0
# min_mesh_size の上限（モデルの対角に対する比）。対角 5 mm の部品なら 0.05。
MIN_MESH_DIAG_RATIO = 0.01


def _mesh_params(lin: float, ang: float, min_size: float):
    from OCP.IMeshTools import IMeshTools_Parameters

    params = IMeshTools_Parameters()
    params.Deflection = lin
    params.Angle = ang
    params.Relative = False
    params.InParallel = True
    if min_size > 0:
        params.MinSize = min_size
    return params


def _face_radius(face: TopoDS_Shape) -> float | None:
    """円筒・球・トーラス（細い方）・円錐（面の範囲で一番大きい半径）の面の半径。ほかの面は None。"""
    try:
        adaptor = BRepAdaptor_Surface(TopoDS.Face_s(face))
        stype = adaptor.GetType()
        if stype == GeomAbs_SurfaceType.GeomAbs_Cylinder:
            return adaptor.Cylinder().Radius()
        if stype == GeomAbs_SurfaceType.GeomAbs_Sphere:
            return adaptor.Sphere().Radius()
        if stype == GeomAbs_SurfaceType.GeomAbs_Torus:
            return adaptor.Torus().MinorRadius()
        if stype == GeomAbs_SurfaceType.GeomAbs_Cone:
            # 基準の位置の半径ではなく、面の範囲で一番大きい半径（頂点の近くを基準にした大きく広がる円錐を
            # 小さい面とみなして粗く分けないように）。半径は v に沿って RefRadius + v·sin(半頂角) で変わる。
            cone = adaptor.Cone()
            k = math.sin(cone.SemiAngle())
            r0 = cone.RefRadius()
            return max(abs(r0 + adaptor.FirstVParameter() * k), abs(r0 + adaptor.LastVParameter() * k))
    except Exception:  # noqa: BLE001 - 半径が求まらない面は細かい角度のまま
        return None
    return None


def mesh_shape(shape: TopoDS_Shape, lin: float, ang: float, min_size: float = 0.0) -> None:
    """形を三角形に分ける（並列）。lin は弦の許容差（モデルの単位）、ang は角度の許容差（ラジアン）、
    min_size は三角形の辺の最小の長さ（モデルの単位。0 以下なら OCCT 任せ）。

    OCCT の MinSize は B スプラインなどの自由曲面には効くが、円・円筒などの解析的な曲線・曲面の分割には効かない
    （小さい丸穴・フィレットも 1 周 360°÷角度 に分かれる）。そこで、半径 r の円筒・球・トーラス・円錐の面のうち
    辺が min_size より短くなる面（r × ang < min_size）を、先に角度 min_size / r（上限 SMALL_FACE_MAX_ANGLE_DEG）で分けておく。
    続けて形全体を分けると、分け済みの面はそのまま、その縁のエッジの分け方も隣の面で使われる（境目に隙間はできない）。
    """
    if min_size > 0 and ang > 0:
        from OCP.BRep import BRep_Builder
        from OCP.TopoDS import TopoDS_Compound

        cap = math.radians(SMALL_FACE_MAX_ANGLE_DEG)
        groups: dict[int, list[TopoDS_Shape]] = {}
        face_map = _index_map(shape, TopAbs_FACE)
        for i in range(1, face_map.Extent() + 1):
            face = face_map.FindKey(i)
            r = _face_radius(face)
            if r is not None and r > 0 and r * ang < min_size:
                # 角度は 1° 刻みでまとめ、まとめごとに 1 回（並列）で分ける。
                deg = max(1, round(math.degrees(min(min_size / r, cap))))
                groups.setdefault(deg, []).append(face)
        builder = BRep_Builder()
        for deg, faces in groups.items():
            if deg <= math.degrees(ang):
                continue
            compound = TopoDS_Compound()
            builder.MakeCompound(compound)
            for face in faces:
                builder.Add(compound, face)
            BRepMesh_IncrementalMesh(compound, _mesh_params(lin, math.radians(deg), min_size))
    BRepMesh_IncrementalMesh(shape, _mesh_params(lin, ang, min_size))


def _count_triangles(face_map: TopTools_IndexedMapOfShape, n_faces: int) -> int:
    """メッシュ済みの面の三角形の数の合計（頂点を取り出さないので速い）。"""
    total = 0
    for i in range(1, n_faces + 1):
        tri = BRep_Tool.Triangulation_s(TopoDS.Face_s(face_map.FindKey(i)), TopLoc_Location())
        if tri is not None:
            total += tri.NbTriangles()
    return total


def _triangulate_face(f: TopoDS_Shape) -> tuple[np.ndarray, np.ndarray]:
    """メッシュ済みの面の (頂点 (k,3), 三角形 (t,3)) を返す（三角形が無ければ空）。"""
    loc = TopLoc_Location()
    tri = BRep_Tool.Triangulation_s(TopoDS.Face_s(f), loc)
    if tri is None:
        return np.zeros((0, 3)), np.zeros((0, 3), dtype=np.int64)
    trsf = loc.Transformation()
    nodes = np.array([_xyz(tri.Node(i).Transformed(trsf)) for i in range(1, tri.NbNodes() + 1)])
    tris = np.array([tri.Triangle(i).Get() for i in range(1, tri.NbTriangles() + 1)], dtype=np.int64) - 1
    if f.Orientation() == TopAbs_REVERSED:
        tris = tris[:, [0, 2, 1]]
    return nodes, tris


def _face_differentials(f: TopoDS_Shape, n_nodes: int) -> tuple[np.ndarray, np.ndarray]:
    """メッシュ済みの面の各頂点での、正確な単位法線 (k,3) と主曲率 (k,2)（凸 = 正）。求まらない頂点は NaN。

    OCP の BRepLProp_SLProps は面の向きを見ない（外向きの法線に対して凸のとき負）ので、反転した面
    （TopAbs_REVERSED）は法線を反転し、曲率の符号を「表側に対して凸 = 正」にそろえる。BRepAdaptor_Surface は
    面の配置（Location）を含むので、法線は世界座標。
    """
    from OCP.BRepLProp import BRepLProp_SLProps

    normals = np.full((n_nodes, 3), np.nan)
    curv = np.full((n_nodes, 2), np.nan)
    face = TopoDS.Face_s(f)
    tri = BRep_Tool.Triangulation_s(face, TopLoc_Location())
    if tri is None or tri.NbNodes() != n_nodes or not tri.HasUVNodes():
        return normals, curv
    sign = -1.0 if f.Orientation() == TopAbs_REVERSED else 1.0
    try:
        props = BRepLProp_SLProps(BRepAdaptor_Surface(face), 2, 1e-9)
    except Exception:  # noqa: BLE001 - 評価できない面はメッシュから推定する
        return normals, curv
    for i in range(n_nodes):
        uv = tri.UVNode(i + 1)
        try:
            props.SetParameters(uv.X(), uv.Y())
            if props.IsNormalDefined():
                d = props.Normal()
                normals[i] = (sign * d.X(), sign * d.Y(), sign * d.Z())
            if props.IsCurvatureDefined():
                # OCP は外向きの法線に対して凸のとき負。表側の向きで「凸 = 正」にする（反転した面は符号がそのまま）。
                curv[i] = (-sign * props.MaxCurvature(), -sign * props.MinCurvature())
        except Exception:  # noqa: BLE001 - 特異点（球の極など）は NaN のまま（メッシュから推定する）
            continue
    return normals, curv


def _xyz(p) -> tuple[float, float, float]:
    return (p.X(), p.Y(), p.Z())


def _polyline(e: TopoDS_Shape, lin: float, ang: float, min_len: float = 0.0) -> np.ndarray:
    """エッジを折れ線の点列にする（退化したエッジは空）。

    min_len は線分の長さの下限（三角形の辺の最小の長さ min_mesh_size と同じ）。ゼブラ用の細かい角度（0.1° 等）だけで分けると、
    小さな穴の縁 1 周が数千点になり、ビューア用データの大半がエッジの座標になっていた（面 700・三角形 5 万の形で 160MB）。
    """
    edge = TopoDS.Edge_s(e)
    if BRep_Tool.Degenerated_s(edge):
        return np.zeros((0, 3))
    adaptor = BRepAdaptor_Curve(edge)
    disc = GCPnts_TangentialDeflection(adaptor, ang, lin, 2, 1e-9, max(min_len, 1e-7))
    pts = [_xyz(disc.Value(i)) for i in range(1, disc.NbPoints() + 1)]
    return np.array(pts) if len(pts) >= 2 else np.zeros((0, 3))


def _selector_hints(compound: cq.Shape, kind: str, count: int) -> dict[int, list[str]]:
    """CadQuery のセレクタを実際に当て、要素 1 つだけに一致したものを {要素ID: [セレクタ, ...]} で返す。"""
    if count == 0 or count > SELECTOR_HINT_MAX_ENTITIES:
        return {}
    wp = cq.Workplane("XY").add(compound)
    pick = {"face": wp.faces, "edge": wp.edges, "vertex": wp.vertices}[kind]
    base_map = _index_map(compound.wrapped, {"face": TopAbs_FACE, "edge": TopAbs_EDGE, "vertex": TopAbs_VERTEX}[kind])
    candidates: list[str] = []
    for axis in "XYZ":
        candidates += [f">{axis}", f"<{axis}"]
        if kind != "vertex":
            candidates += [f"|{axis}"]
        if kind == "face":
            candidates += [f"#{axis}"]
    if kind == "face":
        candidates += [f"%{n}" for n in ("PLANE", "CYLINDER", "CONE", "SPHERE", "TORUS", "BSPLINE")]
    elif kind == "edge":
        candidates += [f"%{n}" for n in ("LINE", "CIRCLE", "ELLIPSE", "BSPLINE")]
    hints: dict[int, list[str]] = {}

    def try_selector(sel: str) -> int:
        try:
            vals = pick(sel).vals()
        except Exception:  # noqa: BLE001 - その形に当てられないセレクタは候補にしない
            return -1
        if len(vals) == 1 and isinstance(vals[0], cq.Shape):
            idx = base_map.FindIndex(vals[0].wrapped) - 1
            if idx >= 0:
                hints.setdefault(idx, []).append(sel)
        return len(vals)

    for sel in candidates:
        try_selector(sel)
    # ">Z[1]" のような「上から何番目」のセレクタ（面が同じ高さに並ぶ箱等でよく使う）。
    for axis in "XYZ":
        for k in range(_NTH_SELECTOR_LEVELS):
            if try_selector(f">{axis}[{k}]") <= 0:
                break
    return hints


def shapes_to_viewer_data(parts: list[Part], *, source: dict[str, Any], units: str, options: Options) -> dict[str, Any]:
    """部品の一覧をビューア用データにする。"""
    compound = cq.Compound.makeCompound([cq.Shape.cast(p.shape) for p in parts])
    root = compound.wrapped
    face_map = _index_map(root, TopAbs_FACE)
    edge_map = _index_map(root, TopAbs_EDGE)
    vertex_map = _index_map(root, TopAbs_VERTEX)
    n_faces, n_edges, n_vertices = face_map.Extent(), edge_map.Extent(), vertex_map.Extent()
    if n_faces + n_edges + n_vertices == 0:
        raise CadLoadError("The shape is empty (no faces, edges or vertices).")

    # 三角形に分ける細かさの目安にする大きさ。分ける前の正確な外接箱（AddOptimal）は形全体の積分になり、
    # 部品の多いアセンブリでは十数秒かかるので、面が多いときは頂点から求める（_diag の exact=False）。
    diag = _diag(root, exact=n_faces <= EXACT_BBOX_MAX_FACES)
    base_ang = math.radians(options.angular_deflection_deg)
    lin = diag * options.linear_deflection_ratio
    # ゼブラ・曲率を出すときは、曲面を細かく分ける（縞が三角形の辺で折れないように）。
    fine = options.analysis_angular_deflection_deg
    ang = math.radians(fine) if options.surface_analysis and 0 < fine < options.angular_deflection_deg else base_ang

    # 三角形の辺の最小の長さはモデルの単位の絶対値なので、小さい部品（対角が数 mm）では穴・曲面がほとんど分かれなくなる。
    # モデルの大きさの MIN_MESH_DIAG_RATIO 倍を上限にする。
    first_ang = ang
    min_size = min(options.min_mesh_size, diag * MIN_MESH_DIAG_RATIO) if options.min_mesh_size > 0 else options.min_mesh_size

    # 三角形が上限を超えたら、まずゼブラ用の細かさをやめ、それでも超えれば粗くして作り直す（3 回まで）。
    # 頂点の取り出し（_triangulate_face）は 1 頂点ずつの Python 呼び出しで遅いので、数が収まってから取り出す。
    attempt = 0
    timing.mark("parts")
    while True:
        mesh_shape(root, lin, ang, min_size)
        # 三角形が上限を超えて分け直した分は mesh_retry（大きいモデルではこれが長くなる）。
        timing.mark("mesh_retry" if attempt or ang != first_ang else "mesh")
        total = _count_triangles(face_map, n_faces)
        if options.max_triangles <= 0 or total <= options.max_triangles:
            break
        if ang < base_ang:
            ang = base_ang
        elif attempt < 3:
            attempt += 1
            lin *= 4
            ang = min(ang * 2, math.radians(60))
        else:
            raise TooManyTrianglesError(
                f"The shape needs {total} triangles even with a coarse tessellation, more than [cad_viewer] max_triangles ({options.max_triangles})."
            )
        from OCP.BRepTools import BRepTools

        BRepTools.Clean_s(root)
    face_meshes: list[tuple[np.ndarray, np.ndarray]] = []
    face_keys: list[tuple[int, Any]] = []
    mesh_repeats = _Repeats()
    for i in range(1, n_faces + 1):
        f = face_map.FindKey(i)
        key = mesh_repeats.key(f)
        face_keys.append(key)
        hit = mesh_repeats.find(key, f)
        if hit is not None:
            (nodes, tris), rot, shift = hit
            face_meshes.append((nodes @ rot.T + shift, tris))
        else:
            made = _triangulate_face(f)
            mesh_repeats.add(key, f, made)
            face_meshes.append(made)

    timing.mark("triangles")

    # 部品と色（面ごと）。DXF はレイヤーが 1 つでも部品として残す（サイドバーにレイヤーの設定を出すため）。
    with_parts = len(parts) > 1 or any(p.layer is not None for p in parts)
    face_part = np.full(n_faces, -1, dtype=np.int64)
    edge_part = np.full(n_edges, -1, dtype=np.int64)
    vertex_part = np.full(n_vertices, -1, dtype=np.int64)
    face_color: list[tuple[int, int, int] | None] = [None] * n_faces
    for pi, part in enumerate(parts):
        for i in _ids_in(part.shape, TopAbs_FACE, face_map):
            face_part[i] = pi
            face_color[i] = part.color
        for i in _ids_in(part.shape, TopAbs_EDGE, edge_map):
            edge_part[i] = pi
        for i in _ids_in(part.shape, TopAbs_VERTEX, vertex_map):
            vertex_part[i] = pi
        for sub_shape, color in part.face_colors:
            for i in _ids_in(sub_shape, TopAbs_FACE, face_map):
                face_color[i] = color
    any_color = any(c is not None for c in face_color)

    positions: list[np.ndarray] = []
    indices: list[np.ndarray] = []
    colors: list[np.ndarray] = []
    face_ranges: list[list[int]] = []
    tri_offset = 0
    node_offset = 0
    default_rgb = np.array([180, 180, 180], dtype=np.uint8)
    total_nodes = sum(len(nodes) for nodes, tris in face_meshes if len(tris))
    from .analysis import MAX_VERTICES

    analyse = options.surface_analysis and 0 < total_nodes <= MAX_VERTICES
    exact_normals: list[np.ndarray] = []
    exact_k: list[np.ndarray] = []
    for i, (nodes, tris) in enumerate(face_meshes):
        face_ranges.append([tri_offset, len(tris)])
        if len(tris):
            positions.append(nodes)
            indices.append(tris + node_offset)
            if analyse:
                fn, fk = _face_differentials(face_map.FindKey(i + 1), len(nodes))
                exact_normals.append(fn)
                exact_k.append(fk)
            if any_color:
                rgb = np.array(face_color[i], dtype=np.uint8) if face_color[i] is not None else default_rgb
                colors.append(np.tile(rgb, (len(nodes), 1)))
            node_offset += len(nodes)
            tri_offset += len(tris)

    edge_faces, edge_seam = _adjacency(face_map, TopAbs_EDGE, edge_map, seam_of=True)
    vertex_edges, _ = _adjacency(edge_map, TopAbs_VERTEX, vertex_map)

    timing.mark("adjacency")
    seg_points: list[np.ndarray] = []
    edge_ranges: list[list[int]] = []
    edges: list[dict] = []
    face_edges: list[set[int]] = [set() for _ in range(n_faces)]
    seg_offset = 0
    edge_repeats = _Repeats()
    for i in range(1, n_edges + 1):
        e = edge_map.FindKey(i)
        key = edge_repeats.key(e)
        hit = edge_repeats.find(key, e)
        if hit is not None:
            (pts, info), rot, shift = hit
            pts = pts @ rot.T + shift
            info = _moved_info(info, i - 1, rot, shift)
        else:
            pts = _polyline(e, lin, ang, min_size if min_size > 0 else 0.0)
            info = _edge_info(i - 1, e)
            # この後で隣の面・部品を info に書き足すので、写しを残す。
            edge_repeats.add(key, e, (pts, dict(info)))
        segs = np.stack([pts[:-1], pts[1:]], axis=1).reshape(-1, 3) if len(pts) >= 2 else np.zeros((0, 3))
        nseg = len(segs) // 2
        edge_ranges.append([seg_offset, nseg])
        seg_offset += nseg
        if nseg:
            seg_points.append(segs)
        adj = edge_faces[i - 1]
        info["faces"] = adj
        for f in adj:
            face_edges[f].add(i - 1)
        if not adj:
            info["free"] = True
        elif len(adj) == 1 and edge_seam[i - 1]:
            # 同じ面に 2 回属するエッジ（円筒・球の継ぎ目）。形の角ではなく、面を閉じるための線。
            info["seam"] = True
        if edge_part[i - 1] >= 0 and with_parts:
            info["part"] = int(edge_part[i - 1])
        edges.append(info)

    timing.mark("edges")
    faces: list[dict] = []
    surface_area = 0.0
    face_repeats = _Repeats()
    for i in range(1, n_faces + 1):
        f = face_map.FindKey(i)
        key = face_keys[i - 1]
        hit = face_repeats.find(key, f)
        if hit is not None:
            (base, area), rot, shift = hit
            info = _moved_face_info(base, i - 1, f, rot, shift)
        else:
            info, area = _face_info(i - 1, f)
            face_repeats.add(key, f, (dict(info), area))
        surface_area += area
        info["edges"] = sorted(face_edges[i - 1])
        if face_color[i - 1] is not None:
            info["color"] = hex_color(face_color[i - 1])
        if with_parts and face_part[i - 1] >= 0:
            info["part"] = int(face_part[i - 1])
        faces.append(info)

    timing.mark("faces")
    vertices: list[dict] = []
    vertex_points = []
    for i in range(1, n_vertices + 1):
        v = vertex_map.FindKey(i)
        p = BRep_Tool.Pnt_s(TopoDS.Vertex_s(v))
        vertex_points.append(_xyz(p))
        adj = vertex_edges[i - 1]
        info = {"id": i - 1, "kind": "vertex", "point": vec(_xyz(p)), "edges": adj}
        if not adj:
            info["free"] = True
        if with_parts and vertex_part[i - 1] >= 0:
            info["part"] = int(vertex_part[i - 1])
        vertices.append(info)

    if options.selector_hints:
        for kind, items in (("face", faces), ("edge", edges), ("vertex", vertices)):
            for idx, sels in _selector_hints(compound, kind, len(items)).items():
                items[idx]["selectors"] = sels
    timing.mark("vertices_selectors")
    # 穴・ボスの判定の許容差には、三角形に分けた後の正確な大きさを使う（三角形があるのですぐ求まる）。
    features = recognize_features(faces, edges, _diag(root, exact=True))
    all_positions = np.concatenate(positions).astype(np.float32) if positions else np.zeros((0, 3), np.float32)
    all_indices = np.concatenate(indices).astype(np.uint32) if indices else np.zeros((0, 3), np.uint32)
    # 丸以外の穴（四角・角 R の四角・正多角形）と、円柱面でない丸穴（src/cad/profile_holes.py）。
    features += recognize_profile_holes(all_positions, all_indices, face_ranges, faces, features)

    timing.mark("features")
    data = build_viewer_data(
        source=source,
        units=units,
        positions=all_positions,
        indices=all_indices,
        face_ranges=face_ranges,
        colors=np.concatenate(colors) if colors else None,
        edge_positions=np.concatenate(seg_points).astype(np.float32) if seg_points else np.zeros((0, 3), np.float32),
        edge_ranges=edge_ranges,
        vertex_positions=np.array(vertex_points, dtype=np.float32).reshape(-1, 3),
        faces=faces,
        edges=edges,
        vertices=vertices,
    )
    if analyse:
        from .analysis import mesh_analysis

        analysis = mesh_analysis(
            np.concatenate(positions), np.concatenate(indices), np.concatenate(exact_normals), np.concatenate(exact_k)
        )
        if analysis:
            data["analysis"] = analysis
    timing.mark("pack")
    volumes = _Repeats()
    if with_parts:
        data["parts"] = [_part_info(pi, part, face_part, edge_part, volumes) for pi, part in enumerate(parts)]
        data["stats"]["parts"] = len(parts)
    data["check"] = check_shape(
        compound,
        edges,
        n_parts=len(parts),
        surface_area=surface_area,
        validate=source.get("kind") != "file" or n_faces <= BREP_CHECK_MAX_FILE_FACES,
        volumes=volumes,
    )
    timing.mark("volume_check")
    data["features"] = features
    data["modelDigest"] = model_digest(faces, edges, vertices)
    if source.get("format") == "STEP" and source.get("path") and parts and parts[0].label is not None:
        from .step_xcaf import attach_step_info

        attach_step_info(data, parts, face_map, edge_map, source["path"])
        timing.mark("step_attributes")
    return data


def check_shape(
    compound: cq.Shape, edges: list[dict], n_parts: int = 1, *, surface_area: float | None = None, validate: bool = True,
    volumes: _Repeats | None = None,
) -> dict[str, Any]:
    """形の検査（ソリッドの数・正しい B-rep か・閉じているか・体積・表面積）と、気づいた点。

    CadQuery の union が部品の一部を落としても valid のまま、のように「形が違うのに成功する」ことがあるため、
    数値を LLM へ必ず返す（絵より先に数値で確かめさせる）。
    surface_area: 面ごとに求めた面積の合計（あれば形全体をもう一度積分しない）。
    volumes: 部品ごとに求めた体積（同じ形の体積を求め直さない）。
    validate=False: B-rep の正しさの検査を省く（面の多い CAD ファイル。valid は None、validSkipped に理由）。
    """
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.TopAbs import TopAbs_SHELL, TopAbs_SOLID

    root = compound.wrapped
    volumes = volumes if volumes is not None else _Repeats()
    solids = _index_map(root, TopAbs_SOLID).Extent()
    shells = _index_map(root, TopAbs_SHELL).Extent()
    out: dict[str, Any] = {"solids": solids, "shells": shells}
    if not validate:
        out["valid"] = None
        out["validSkipped"] = f"not checked: the file has more than {BREP_CHECK_MAX_FILE_FACES} faces (the check takes long on large models)"
    else:
        try:
            # 面の多い形では数秒かかるので、OCCT の並列の検査を使う（結果は逐次と同じ）。
            out["valid"] = bool(BRepCheck_Analyzer(root, True, True).IsValid())
        except Exception:  # noqa: BLE001
            out["valid"] = None
    # 面 1 つにしか属さないエッジ（継ぎ目・単独の線を除く）。ソリッドなら 0 のはず。
    open_edges = sum(
        1 for e in edges if len(e.get("faces") or []) == 1 and not e.get("seam") and not e.get("free") and e.get("geomType") != "DEGENERATED"
    )
    out["openEdges"] = open_edges
    if solids:
        try:
            out["volume"] = rnd(sum(_volume(cq.Solid(s), volumes) for s in _solids(root)), 4)
        except Exception:  # noqa: BLE001
            pass
    try:
        out["surfaceArea"] = rnd(compound.Area() if surface_area is None else surface_area, 4)
    except Exception:  # noqa: BLE001
        pass
    warnings: list[str] = []
    if out["valid"] is False:
        warnings.append("The shape is not a valid B-rep (BRepCheck failed): booleans, fillets and export may give wrong results.")
    if solids and open_edges:
        warnings.append(f"{open_edges} edges belong to only one face: the solid is not closed (a face may be missing).")
    if solids > 1 and n_parts == 1:
        warnings.append(f"The shape has {solids} separate solids. If it should be one part, a union did not fuse them (check that they touch or overlap).")
    if warnings:
        out["warnings"] = warnings
    return out


def _solids(root: TopoDS_Shape) -> Iterable[TopoDS_Shape]:
    from OCP.TopAbs import TopAbs_SOLID

    m = _index_map(root, TopAbs_SOLID)
    for i in range(1, m.Extent() + 1):
        yield TopoDS.Solid_s(m.FindKey(i))


def _ids_in(shape: TopoDS_Shape, kind, index_map: TopTools_IndexedMapOfShape) -> Iterable[int]:
    sub = _index_map(shape, kind)
    for j in range(1, sub.Extent() + 1):
        idx = index_map.FindIndex(sub.FindKey(j)) - 1
        if idx >= 0:
            yield idx


def _is_element(part: Part) -> bool:
    """部品と呼べない要素（サーフェース 1 枚・カーブ・点だけ）か。IGES は面 1 枚ずつが別の「部品」になることがあり、
    ビューアの構成ツリーに並べても操作の役に立たないので、印を付けて行に出さない。DXF のレイヤーは要素にしない。"""
    from OCP.TopAbs import TopAbs_FACE

    return part.layer is None and not any(_solids(part.shape)) and _index_map(part.shape, TopAbs_FACE).Extent() <= 1


def _part_info(pi: int, part: Part, face_part: np.ndarray, edge_part: np.ndarray, volumes: _Repeats) -> dict[str, Any]:
    shape = cq.Shape.cast(part.shape)
    bb = shape.BoundingBox()
    info: dict[str, Any] = {
        "id": pi,
        "kind": "part",
        "name": part.name,
        "path": part.path,
        "faces": [int(i) for i in np.flatnonzero(face_part == pi)],
        "edges": [int(i) for i in np.flatnonzero(edge_part == pi)],
        "bbox": {"min": vec((bb.xmin, bb.ymin, bb.zmin)), "max": vec((bb.xmax, bb.ymax, bb.zmax)), "size": vec((bb.xlen, bb.ylen, bb.zlen))},
    }
    if part.color is not None:
        info["color"] = hex_color(part.color)
    if part.layer is not None:
        info["layer"] = part.layer
    if _is_element(part):
        info["element"] = True
    try:
        info["volume"] = rnd(_volume(shape, volumes))
    except Exception:  # noqa: BLE001
        pass
    return info


def cad_file_to_viewer_data(path: str | Path, fmt: str, options: Options) -> dict[str, Any]:
    parts, units = load_cad_file(path, fmt)
    return shapes_to_viewer_data(parts, source={"kind": "file", "format": fmt, "path": str(path)}, units=units, options=options)


def shape_to_viewer_data(shape: cq.Shape, options: Options, source: dict[str, Any]) -> dict[str, Any]:
    """CadQuery コードの結果（1 つの形）をビューア用データにする。"""
    return shapes_to_viewer_data([Part("result", "result", shape.wrapped)], source=source, units="mm", options=options)

