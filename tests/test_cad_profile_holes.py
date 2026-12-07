"""丸以外も含む穴の形の認識（src/cad/profile_holes.py）と、その基準穴での位置合わせ（src/cad/align.py）のテスト。"""

from __future__ import annotations

import math

import numpy as np
import pytest

from src.cad import align as A
from src.cad.features import summarize_features
from src.cad.profile_holes import classify_profile, profile_sdf


def _rot(p: np.ndarray, deg: float, shift: tuple[float, float] = (0.0, 0.0)) -> np.ndarray:
    t = math.radians(deg)
    R = np.array([[math.cos(t), -math.sin(t)], [math.sin(t), math.cos(t)]])
    return p @ R.T + np.array(shift)


def _rounded_rect(w: float, h: float, r: float, seg: int = 8) -> np.ndarray:
    """角 R の四角の輪郭（角の弧は seg 分割。r = 0 なら四角）。辺の途中にも点を置く（メッシュの点の代わり）。"""
    a, b = w / 2, h / 2
    if r == 0:
        out = np.array([[a, b], [-a, b], [-a, -b], [a, -b]])
    else:
        pts: list[list[float]] = []
        for cx, cy, start in [(a - r, b - r, 0), (-a + r, b - r, 90), (-a + r, -b + r, 180), (a - r, -b + r, 270)]:
            for i in range(seg + 1):
                t = math.radians(start + 90 * i / seg)
                pts.append([cx + r * math.cos(t), cy + r * math.sin(t)])
        out = np.array(pts)
    # 辺の中点も足す（一直線に並ぶ点は除かれることを確かめる）。
    dense = []
    for i in range(len(out)):
        p, q = out[i], out[(i + 1) % len(out)]
        dense += [p, (p + q) / 2]
    return np.array(dense)


def _regular(n: int, across_corners: float, seg_per_side: int = 1) -> np.ndarray:
    r = across_corners / 2
    pts = []
    for k in range(n):
        p = np.array([r * math.cos(2 * math.pi * k / n), r * math.sin(2 * math.pi * k / n)])
        q = np.array([r * math.cos(2 * math.pi * (k + 1) / n), r * math.sin(2 * math.pi * (k + 1) / n)])
        for s in range(seg_per_side):
            pts.append(p + (q - p) * s / seg_per_side)
    return np.array(pts)


# ---------------------------------------------------------------------------
# 輪郭の形
# ---------------------------------------------------------------------------


def test_classify_rectangle_and_rounded_rectangle_in_any_rotation() -> None:
    got = classify_profile(_rot(_rounded_rect(20, 10, 0), 30, (5, -3)))
    assert got["shape"] == "rectangle" and got["width"] == pytest.approx(20) and got["height"] == pytest.approx(10)
    assert np.allclose(got["center2"], [5, -3], atol=1e-6)
    assert abs(abs(float(np.dot(got["x2"], [math.cos(math.radians(30)), math.sin(math.radians(30))]))) - 1) < 1e-6
    got = classify_profile(_rot(_rounded_rect(24, 12, 3, seg=12), -20))
    assert got["shape"] == "roundedRectangle"
    assert got["width"] == pytest.approx(24, abs=1e-3) and got["height"] == pytest.approx(12, abs=1e-3)
    assert got["cornerRadius"] == pytest.approx(3, abs=1e-3) and got["inscribedDiameter"] == pytest.approx(12, abs=1e-3)


@pytest.mark.parametrize("n", [5, 6, 7, 8])
def test_classify_regular_polygons(n: int) -> None:
    got = classify_profile(_rot(_regular(n, 16, seg_per_side=3), 11, (2, 2)))
    assert got["shape"] == "polygon" and got["sides"] == n
    assert got["acrossCorners"] == pytest.approx(16, abs=1e-3)
    assert got["acrossFlats"] == pytest.approx(16 * math.cos(math.pi / n), abs=1e-3)
    assert np.allclose(got["center2"], [2, 2], atol=1e-6)


def test_classify_circle_from_a_fine_polygon_and_other_shapes() -> None:
    got = classify_profile(_regular(48, 10) + 3)
    assert got["shape"] == "circle" and got["diameter"] == pytest.approx(10, abs=1e-3)
    # 辺の長さがそろわない八角形（角を落とした四角）は正多角形でも四角でもない。
    p = np.array([[4, 0], [10, 0], [14, 4], [14, 6], [10, 10], [4, 10], [0, 6], [0, 4]], float)
    assert classify_profile(p)["shape"] == "other"
    # 三角形も対象外。
    assert classify_profile(np.array([[0, 0], [10, 0], [5, 8]], float))["shape"] == "other"
    # L 字は外接長方形の中心が形の外にあるので、中心に丸ピンは置けない（内接の径 0）。
    got = classify_profile(np.array([[0, 0], [20, 0], [20, 5], [5, 5], [5, 20], [0, 20]], float))
    assert got["shape"] == "other" and got["inscribedDiameter"] == 0


def test_profile_sdf_is_negative_inside_and_matches_the_sides() -> None:
    rect = {"shape": "rectangle", "width": 20, "height": 10}
    assert np.allclose(profile_sdf(rect, np.array([[0, 0], [10, 0], [0, 7], [12, 0]])), [-5, 0, 2, 2])
    rr = {"shape": "roundedRectangle", "width": 20, "height": 10, "cornerRadius": 3}
    corner = np.array([[10 - 3 + 3 / math.sqrt(2), 5 - 3 + 3 / math.sqrt(2)]])
    assert profile_sdf(rr, corner)[0] == pytest.approx(0, abs=1e-9)
    hexagon = {"shape": "polygon", "sides": 6, "acrossFlats": 10 * math.sqrt(3)}
    # 頂点は +x の上（中心から 10）、辺の中点は 30° の向き（中心から 5√3）。
    pts = np.array([[10, 0], [5 * math.sqrt(3) * math.cos(math.pi / 6), 5 * math.sqrt(3) * math.sin(math.pi / 6)]])
    assert np.allclose(profile_sdf(hexagon, pts), 0, atol=1e-9)


# ---------------------------------------------------------------------------
# ソリッド・閉じたメッシュの穴
# ---------------------------------------------------------------------------


def _plate(cq):
    return (
        cq.Workplane("XY").box(120, 60, 10)
        .faces(">Z").workplane().pushPoints([(-45, 0)]).rect(10, 20).cutThruAll()
        .faces(">Z").workplane().pushPoints([(-15, 0)]).sketch().rect(12, 24).vertices().fillet(3).finalize().cutThruAll()
        .faces(">Z").workplane().pushPoints([(15, 0)]).polygon(6, 16).cutThruAll()
        .faces(">Z").workplane().pushPoints([(40, 0)]).hole(6)
        .faces(">Z").workplane().pushPoints([(-45, 22)]).rect(8, 8).cutBlind(-4)
        # 上に立つ四角のボス（穴ではない）。
        .faces(">Z").workplane().pushPoints([(40, 20)]).rect(6, 6).extrude(5)
    )


def _by_shape(features: list[dict]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for f in features:
        out.setdefault(f.get("shape", "circle"), []).append(f)
    return out


def _check_plate_features(features: list[dict]) -> None:
    holes = [f for f in features if f["type"] == "hole"]
    assert len(holes) == 5
    s = _by_shape(holes)
    rect = sorted(s["rectangle"], key=lambda f: f["width"])
    assert rect[0]["width"] == pytest.approx(8) and rect[0]["through"] is False and rect[0]["depth"] == pytest.approx(4)
    assert rect[1]["width"] == pytest.approx(20) and rect[1]["height"] == pytest.approx(10) and rect[1]["through"] is True
    assert np.allclose(rect[1]["axisStart"], [-45, 0, -5], atol=1e-3) and np.allclose(rect[1]["axisEnd"], [-45, 0, 5], atol=1e-3)
    assert abs(rect[1]["xDirection"][1]) == pytest.approx(1)  # 長い辺（20）は y の向き
    rr = s["roundedRectangle"][0]
    assert (rr["width"], rr["height"], rr["cornerRadius"]) == pytest.approx((24, 12, 3), abs=1e-3)
    hexagon = s["polygon"][0]
    assert hexagon["sides"] == 6 and hexagon["acrossCorners"] == pytest.approx(16, abs=1e-3) and hexagon["depth"] == pytest.approx(10)
    assert s["circle"][0]["diameter"] == pytest.approx(6, abs=1e-3)
    assert len({f["id"] for f in features}) == len(features)


def test_solid_holes_of_every_shape_are_recognized_once() -> None:
    cq = pytest.importorskip("cadquery")
    from src.cad.export_mesh import Options, shape_to_viewer_data

    data = shape_to_viewer_data(_plate(cq).val(), Options(), {"kind": "code"})
    _check_plate_features(data["features"])
    # 丸穴は円柱面の認識（shape なし）のまま、重ねて出さない。
    assert [f for f in data["features"] if f["type"] == "hole" and "shape" not in f][0]["diameter"] == pytest.approx(6)
    # 壁の面に穴の ID が付く。
    hexagon = _by_shape(data["features"])["polygon"][0]
    assert all(data["faces"][i]["feature"] == hexagon["id"] for i in hexagon["faces"])


def test_closed_mesh_holes_of_every_shape_are_recognized(tmp_path) -> None:
    cq = pytest.importorskip("cadquery")
    from src.cad.mesh_data import stl_to_viewer_data

    path = tmp_path / "plate.stl"
    cq.exporters.export(_plate(cq), str(path), tolerance=0.01, angularTolerance=0.1)
    data = stl_to_viewer_data(path, max_triangles=1_000_000)
    _check_plate_features(data["features"])


def _check_closed_loops(data: dict) -> None:
    from src.cad.topology import attach_topology

    attach_topology(data, {})
    holes, outers = data["holeList"], data["outerList"]
    # 通し穴 4 本（丸・四角・角 R・六角）は表と裏の 2 つの口、止まり穴（四角 8×8）は 1 つ。
    assert len(holes) == 9 and all(h["closedShape"] for h in holes)
    by_feature: dict[str, list[dict]] = {}
    for h in holes:
        by_feature.setdefault(h["feature"], []).append(h)
    feats = {f["id"]: f for f in data["features"]}
    for fid, mouths in by_feature.items():
        assert len(mouths) == (2 if feats[fid]["through"] else 1)
    rect = next(h for h in holes if h.get("shape") == "rectangle" and h["width"] == pytest.approx(20))
    assert rect["height"] == pytest.approx(10) and "diameter" not in rect and rect["through"] is True
    assert abs(rect["normal"][2]) == pytest.approx(1)
    assert next(h for h in holes if "shape" not in h)["diameter"] == pytest.approx(6, abs=1e-3)
    # 外周は穴の口がある平らな面（板の表と裏）の外形 120×60。
    assert len(outers) == 2 and all(o["perimeter"] == pytest.approx(360) for o in outers)


def test_solid_hole_mouths_and_outer_borders_are_selectable_loops() -> None:
    cq = pytest.importorskip("cadquery")
    from src.cad.export_mesh import Options, shape_to_viewer_data

    data = shape_to_viewer_data(_plate(cq).val(), Options(), {"kind": "code"})
    _check_closed_loops(data)
    # B-rep では口の縁のエッジが付く（四角の口は直線 4 本、外周は 4 本）。
    rect = next(h for h in data["holeList"] if h.get("shape") == "rectangle" and h["width"] == pytest.approx(20))
    assert len(rect["edges"]) == 4 and all(data["edgeList"][e]["geomType"] == "LINE" for e in rect["edges"])
    assert all(len(o["edges"]) == 4 for o in data["outerList"])


def test_closed_mesh_hole_mouths_and_outer_borders_are_selectable_loops(tmp_path) -> None:
    cq = pytest.importorskip("cadquery")
    from src.cad.mesh_data import stl_to_viewer_data

    path = tmp_path / "plate.stl"
    cq.exporters.export(_plate(cq), str(path), tolerance=0.01, angularTolerance=0.1)
    _check_closed_loops(stl_to_viewer_data(path, max_triangles=1_000_000))


def test_summary_groups_holes_by_shape_and_size() -> None:
    feats = [
        {"type": "hole", "diameter": 5.0, "depth": 10.0, "through": True},
        {"type": "hole", "shape": "rectangle", "width": 20.0, "height": 10.0, "depth": 10.0, "through": True},
        {"type": "hole", "shape": "rectangle", "width": 20.0, "height": 10.0, "depth": 10.0, "through": True},
        {"type": "hole", "shape": "polygon", "sides": 6, "acrossFlats": 13.8564, "depth": 10.0, "through": True},
    ]
    groups = summarize_features(feats)["groups"]
    rect = next(g for g in groups if g.get("shape") == "rectangle")
    assert rect["count"] == 2 and rect["width"] == 20.0 and rect["height"] == 10.0
    assert next(g for g in groups if "shape" not in g)["diameter"] == 5.0
    assert next(g for g in groups if g.get("shape") == "polygon")["sides"] == 6


# ---------------------------------------------------------------------------
# 丸以外の基準穴での位置合わせ
# ---------------------------------------------------------------------------


def _plate_with_profile_holes(outlines: list[np.ndarray]) -> tuple[np.ndarray, np.ndarray]:
    """z=0 の板（100×100）と、板から下へ深さ 10 の穴の壁（outlines の輪郭）。板の三角形は穴の上も覆う（試験用）。"""
    pos = [[0, 0, 0], [100, 0, 0], [100, 100, 0], [0, 100, 0]]
    tris = [[0, 1, 2], [0, 2, 3]]
    for out in outlines:
        base = len(pos)
        k = len(out)
        for x, y in out:
            pos += [[x, y, 0], [x, y, -10]]
        for i in range(k):
            j = (i + 1) % k
            t0, b0, t1, b1 = base + 2 * i, base + 2 * i + 1, base + 2 * j, base + 2 * j + 1
            tris += [[t0, b0, b1], [t0, b1, t1]]
    return np.array(pos, float), np.array(tris, dtype=np.int64)


def _dense(outline: np.ndarray, per_side: int = 12) -> np.ndarray:
    pts = []
    for i in range(len(outline)):
        p, q = outline[i], outline[(i + 1) % len(outline)]
        pts += [p + (q - p) * s / per_side for s in range(per_side)]
    return np.array(pts)


def _profile_hole(T_true: np.ndarray, c: tuple[float, float], xdir: list[float], profile: dict, pin: float) -> dict:
    center = A.apply(np.linalg.inv(T_true), np.array([[c[0], c[1], 0.0]]))[0]
    R = np.linalg.inv(T_true)[:3, :3]
    return {
        "type": "hole",
        "center": center.tolist(),
        "axis": (R @ [0, 0, 1]).tolist(),
        "diameter": 1.0,  # 形があれば内接円の直径に置き換わる
        "pin": pin,
        "profile": {**profile, "xDirection": (R @ np.array(xdir, float)).tolist()},
    }


def _point(T_true: np.ndarray, p: list[float]) -> dict:
    return {"type": "point", "point": A.apply(np.linalg.inv(T_true), np.array([p], float))[0].tolist()}


def test_fit_reference_profile_finds_rect_and_hexagon_centers() -> None:
    rect = _dense(_rot(np.array([[10, 5], [-10, 5], [-10, -5], [10, -5]], float), 0, (30, 40)))
    hexagon = _dense(_regular(6, 16) + [70, 40])
    pos, tris = _plate_with_profile_holes([rect, hexagon])
    index = A.SurfaceIndex(pos, tris)
    rp = {"shape": "rectangle", "width": 20, "height": 10}
    c = A.fit_reference_profile(index, np.array([31.0, 39.2, 0]), np.array([0, 0, 1.0]), np.array([1.0, 0, 0]), rp)
    assert c is not None and np.allclose(c, [30, 40, 0], atol=0.02)
    hp = {"shape": "polygon", "sides": 6, "acrossFlats": 8 * math.sqrt(3)}
    c = A.fit_reference_profile(index, np.array([71.0, 41.0, 0]), np.array([0, 0, 1.0]), np.array([1.0, 0, 0]), hp)
    assert c is not None and np.allclose(c, [70, 40, 0], atol=0.02)
    assert A.fit_reference_profile(index, np.array([50.0, 85, 0]), np.array([0, 0, 1.0]), np.array([1.0, 0, 0]), rp) is None


def test_datum_holes_of_rect_and_hexagon_recover_the_position() -> None:
    rect = _dense(np.array([[10, 5], [-10, 5], [-10, -5], [10, -5]], float) + [30, 40])
    hexagon = _dense(_regular(6, 16) + [75, 40])
    pos, tris = _plate_with_profile_holes([rect, hexagon])
    index = A.SurfaceIndex(pos, tris)
    T_true = np.eye(4)
    T_true[:3, :3] = A.rotation(np.radians([0, 0, 1.0]))
    T_true[:3, 3] = [0.8, -0.6, 0.2]
    target = A.TargetMesh(A.apply(np.linalg.inv(T_true), pos), tris, [[0, len(tris)]])
    rp = {"shape": "rectangle", "width": 20, "height": 10}
    hp = {"shape": "polygon", "sides": 6, "acrossFlats": 8 * math.sqrt(3)}
    datums = {
        "A": _point(T_true, [50, 85, 0]),
        # ピンが穴の一番狭い向き（10・対辺）と同じ太さ: 四角は長い向きにだけ動け、六角は中心に決まる。
        "H1": _profile_hole(T_true, (75, 40), [1, 0, 0], hp, 8 * math.sqrt(3)),
        "H2": _profile_hole(T_true, (30, 40), [1, 0, 0], rp, 10.0),
    }
    T, info = A.align(target, index, "datum", start=np.eye(4), datums=datums, pad_radius=15)
    assert info["datums"]["H1"]["shape"] == "polygon" and info["datums"]["H1"]["offset"] < 1e-2
    assert info["datums"]["H2"]["shape"] == "rectangle" and info["datums"]["H2"]["diameter"] == pytest.approx(10)
    assert np.allclose(T, T_true, atol=5e-3)


def test_rect_datum_hole_leaves_the_long_direction_free() -> None:
    rect = _dense(np.array([[10, 5], [-10, 5], [-10, -5], [10, -5]], float) + [30, 40])
    pos, tris = _plate_with_profile_holes([rect])
    index = A.SurfaceIndex(pos, tris)
    T_true = np.eye(4)
    T_true[:3, 3] = [3.0, 2.0, 0]  # 長い向き（x）に 3、短い向き（y）に 2 ずれた位置から
    target = A.TargetMesh(A.apply(np.linalg.inv(T_true), pos), tris, [[0, len(tris)]])
    rp = {"shape": "rectangle", "width": 20, "height": 10}
    datums = {"A": _point(T_true, [60, 80, 0]), "H1": _profile_hole(T_true, (30, 40), [1, 0, 0], rp, 6.0)}
    T, info = A.align(target, index, "datum", start=np.eye(4), datums=datums, pad_radius=15)
    # ピン ⌀6 は四角 20×10 の中で x に ±7、y に ±2 動ける: 対象の穴（基準の座標で (27, 38)）は、y は縁（2）に当たる
    # ところまでで、x の 3 は隙間の中なので、どちらもそのまま。
    moved = A.apply(T, A.apply(np.linalg.inv(T_true), np.array([[30.0, 40, 0]])))[0]
    assert moved[0] - 30 == pytest.approx(-3.0, abs=0.05)
    assert moved[1] - 40 == pytest.approx(-2.0, abs=0.05)
    # 短い向きに 3 ずれていれば、縁がピンに当たる 2 まで押し戻す。
    T_true[:3, 3] = [3.0, 3.0, 0]
    target = A.TargetMesh(A.apply(np.linalg.inv(T_true), pos), tris, [[0, len(tris)]])
    datums = {"A": _point(T_true, [60, 80, 0]), "H1": _profile_hole(T_true, (30, 40), [1, 0, 0], rp, 6.0)}
    T, info = A.align(target, index, "datum", start=np.eye(4), datums=datums, pad_radius=15)
    moved = A.apply(T, A.apply(np.linalg.inv(T_true), np.array([[30.0, 40, 0]])))[0]
    # A と穴1 だけでは z まわりの回転が決まらないので、x は隙間（±7）の中にあることだけを見る。
    assert -7 < moved[0] - 30 < 0
    assert moved[1] - 40 == pytest.approx(-2.0, abs=0.05)
    assert info["datums"]["H1"]["clearance"] == pytest.approx(2.0)


# ---------------------------------------------------------------------------
# 長穴（片側に直線のある、角 R が幅の半分の角 R の四角）に丸ピン
# ---------------------------------------------------------------------------


def _stadium(w: float, h: float, step: float = 0.5) -> tuple[np.ndarray, np.ndarray]:
    """中心が原点、長い向きが x の長穴の輪郭の点（step 間隔）と、その外向きの法線。"""
    r, half = h / 2, (w - h) / 2
    per = 4 * half + 2 * math.pi * r
    pts, nrm = [], []
    for s in np.arange(0, per, step):
        if s < 2 * half:
            pts.append([-half + s, -r])
            nrm.append([0, -1])
            continue
        s -= 2 * half
        if s < math.pi * r:
            t = -math.pi / 2 + s / r
            pts.append([half + r * math.cos(t), r * math.sin(t)])
            nrm.append([math.cos(t), math.sin(t)])
            continue
        s -= math.pi * r
        if s < 2 * half:
            pts.append([half - s, r])
            nrm.append([0, 1])
            continue
        t = math.pi / 2 + (s - 2 * half) / r
        pts.append([-half + r * math.cos(t), r * math.sin(t)])
        nrm.append([math.cos(t), math.sin(t)])
    return np.array(pts), np.array(nrm, float)


def _slot_profile(w: float, h: float) -> dict:
    return {"shape": "roundedRectangle", "width": w, "height": h, "cornerRadius": h / 2}


def _scan_sheet_with_slots(
    slots: list[tuple[float, float, float, float]], circles: list[tuple[float, float, float]], jitter: float = 0.0, seed: int = 0
) -> tuple[np.ndarray, np.ndarray]:
    """z=0 のスキャンのような板（100×100、0.8 mm の格子を少し乱した点の Delaunay）に、壁の無い長穴 (cx, cy, w, h)（長い向きは x）と
    丸い開口 (cx, cy, r) がある形。jitter は縁の点の法線方向の乱れ（ATOS 等のスキャンのガタガタな縁のつもり）。"""
    from scipy.spatial import Delaunay

    rng = np.random.default_rng(seed)
    g = np.arange(0, 100.0001, 0.8)
    xx, yy = np.meshgrid(g, g)
    pts = np.stack([xx.ravel(), yy.ravel()], axis=1)
    inner = (pts > 0.5).all(axis=1) & (pts < 99.5).all(axis=1)
    pts[inner] += rng.uniform(-0.2, 0.2, size=(int(inner.sum()), 2))

    def sd(p: np.ndarray) -> np.ndarray:
        d = np.full(len(p), np.inf)
        for cx, cy, w, h in slots:
            d = np.minimum(d, profile_sdf(_slot_profile(w, h), p - [cx, cy]))
        for cx, cy, r in circles:
            d = np.minimum(d, np.hypot(p[:, 0] - cx, p[:, 1] - cy) - r)
        return d

    pts = pts[sd(pts) > 0.4]
    edges = []
    for cx, cy, w, h in slots:
        out, nrm = _stadium(w, h)
        edges.append(out + rng.uniform(-jitter, jitter, size=(len(out), 1)) * nrm + [cx, cy])
    for cx, cy, r in circles:
        n = max(24, int(2 * np.pi * r / 0.5))
        a = np.linspace(0, 2 * np.pi, n, endpoint=False)
        rr = r + rng.uniform(-jitter, jitter, size=n)
        edges.append(np.stack([cx + rr * np.cos(a), cy + rr * np.sin(a)], axis=1))
    pts = np.concatenate([pts, *edges])
    tris = Delaunay(pts).simplices
    tris = tris[sd(pts[tris].mean(axis=1)) > -jitter - 1e-9]
    return np.concatenate([pts, np.zeros((len(pts), 1))], axis=1), tris.astype(np.int64)


def _round_hole(T_true: np.ndarray, c: tuple[float, float], dia: float, pin: float) -> dict:
    center = A.apply(np.linalg.inv(T_true), np.array([[c[0], c[1], 0.0]]))[0]
    return {"type": "hole", "center": center.tolist(), "axis": (np.linalg.inv(T_true)[:3, :3] @ [0, 0, 1]).tolist(), "diameter": dia, "pin": pin}


def test_slot_of_a_solid_and_its_mesh_is_a_rounded_rectangle_with_half_width_corners(tmp_path) -> None:
    cq = pytest.importorskip("cadquery")
    from src.cad.export_mesh import Options, shape_to_viewer_data
    from src.cad.mesh_data import stl_to_viewer_data

    plate = cq.Workplane("XY").box(120, 60, 10).faces(">Z").workplane().pushPoints([(-30, 0)]).slot2D(30, 10, 0).cutThruAll()
    path = tmp_path / "slot.stl"
    cq.exporters.export(plate, str(path), tolerance=0.1, angularTolerance=0.5)
    for data in (shape_to_viewer_data(plate.val(), Options(), {"kind": "code"}), stl_to_viewer_data(path, max_triangles=1_000_000)):
        slots = [f for f in data["features"] if f.get("shape") == "roundedRectangle"]
        assert len(slots) == 1
        s = slots[0]
        # 粗い STL（tolerance 0.1）は弧の弦の分だけ小さく出る。
        assert s["width"] == pytest.approx(30, abs=0.1) and s["height"] == pytest.approx(10, abs=0.1)
        assert s["cornerRadius"] == pytest.approx(5, abs=0.1) and s["inscribedDiameter"] == pytest.approx(10, abs=0.1)


def test_reference_slot_is_found_on_a_jagged_scan_next_to_another_opening() -> None:
    # 長穴 30×10 の端から 2.3 mm 先に ⌀5 の開口。以前はまわりの縁の点をまとめて当てはめ、中心が長い向きに 3 mm ほど
    # 開口の方へずれた。スキャンの縁は ±0.4 mm 乱れ、比較モデルの長穴は少し大きい（30.4×10.2）。
    pos, tris = _scan_sheet_with_slots([(50, 50, 30.4, 10.2)], [(50, 61, 3.0), (70, 50, 2.5)], jitter=0.4, seed=3)
    index = A.SurfaceIndex(pos, tris)
    prof = _slot_profile(30, 10)
    for start in ([55, 49, 0], [45, 51.5, 0], [52, 52, 0]):
        for deg in (0, 3):
            t = math.radians(deg)
            c = A.fit_reference_profile(index, np.array(start, float), np.array([0, 0, 1.0]), np.array([math.cos(t), math.sin(t), 0]), prof)
            assert c is not None and np.allclose(c, [50, 50, 0], atol=0.06)


def test_round_pin_in_a_slot_recovers_the_position_on_cad_and_on_a_scan() -> None:
    # よくある検査具: 丸穴に丸ピン（穴1）、長穴に丸ピン（穴2。長い向きは穴1 の方）。長穴のピンは幅と同じ太さで、
    # 長い向きには動ける（穴1 からの距離のばらつきを逃がす）ので、z まわりの回転だけを決める。
    slot_out, _n = _stadium(20, 8)
    circle = np.stack([30 + 5 * np.cos(np.linspace(0, 2 * np.pi, 72, endpoint=False)), 40 + 5 * np.sin(np.linspace(0, 2 * np.pi, 72, endpoint=False))], axis=1)
    cad = _plate_with_profile_holes([circle, slot_out + [75, 40]])
    scan = _scan_sheet_with_slots([(75, 40, 20, 8)], [(30, 40, 5.0), (75, 51, 2.0)], jitter=0.3, seed=1)
    for pos, tris in (cad, scan):
        index = A.SurfaceIndex(pos, tris)
        T_true = np.eye(4)
        T_true[:3, :3] = A.rotation(np.radians([0, 0, 1.5]))
        T_true[:3, 3] = [0.9, -0.7, 0.0]
        target = A.TargetMesh(A.apply(np.linalg.inv(T_true), pos), tris, [[0, len(tris)]])
        datums = {
            "H1": _round_hole(T_true, (30, 40), 10.0, 10.0),
            "H2": _profile_hole(T_true, (75, 40), [1, 0, 0], _slot_profile(20, 8), 8.0),
            "A": _point(T_true, [55, 80, 0]),
        }
        T, info = A.align(target, index, "datum", start=np.eye(4), datums=datums, pad_radius=10)
        assert info["datums"]["H2"]["shape"] == "roundedRectangle"
        assert info["datums"]["H2"]["dof"] == 1
        got = A.apply(T, A.apply(np.linalg.inv(T_true), np.array([[30.0, 40, 0], [75.0, 40, 0]])))
        assert np.allclose(got, [[30, 40, 0], [75, 40, 0]], atol=0.08)
