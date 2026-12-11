"""表面の解析（src/cad/analysis.py）・位置合わせと偏差（src/cad/align.py）・基準モデル（show_cad_viewer の reference）のテスト。"""

from __future__ import annotations

import base64
import numpy as np
import pytest

from src.cad import align as A
from src.cad.analysis import NORMAL_SCALE, mesh_curvatures, stl_analysis, vertex_normals, weld


def _dec(value: str, dtype: str) -> np.ndarray:
    return np.frombuffer(base64.b64decode(value), dtype=np.dtype(dtype).newbyteorder("<"))


def _icosphere(radius: float, levels: int) -> tuple[np.ndarray, np.ndarray]:
    """正二十面体を細かく分けた球（頂点を共有するメッシュ）。"""
    t = (1 + 5**0.5) / 2
    v = [[-1, t, 0], [1, t, 0], [-1, -t, 0], [1, -t, 0], [0, -1, t], [0, 1, t], [0, -1, -t], [0, 1, -t], [t, 0, -1], [t, 0, 1], [-t, 0, -1], [-t, 0, 1]]
    f = [[0, 11, 5], [0, 5, 1], [0, 1, 7], [0, 7, 10], [0, 10, 11], [1, 5, 9], [5, 11, 4], [11, 10, 2], [10, 7, 6], [7, 1, 8],
         [3, 9, 4], [3, 4, 2], [3, 2, 6], [3, 6, 8], [3, 8, 9], [4, 9, 5], [2, 4, 11], [6, 2, 10], [8, 6, 7], [9, 8, 1]]
    verts = [np.array(p, float) / np.linalg.norm(p) for p in v]
    faces = f
    for _ in range(levels):
        cache: dict[tuple[int, int], int] = {}

        def mid(a: int, b: int) -> int:
            key = (min(a, b), max(a, b))
            if key not in cache:
                m = verts[a] + verts[b]
                verts.append(m / np.linalg.norm(m))
                cache[key] = len(verts) - 1
            return cache[key]

        nxt = []
        for a, b, c in faces:
            ab, bc, ca = mid(a, b), mid(b, c), mid(c, a)
            nxt += [[a, ab, ca], [b, bc, ab], [c, ca, bc], [ab, bc, ca]]
        faces = nxt
    return np.array(verts) * radius, np.array(faces, dtype=np.int64)


def _box(sx: float, sy: float, sz: float) -> tuple[np.ndarray, np.ndarray, list[list[int]], list[np.ndarray]]:
    """箱（面ごとに頂点を持つ 6 面・12 三角形）と、面ごとの三角形の範囲・外向きの法線。"""
    c = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1]], float) * [sx, sy, sz]
    quads = [([0, 3, 2, 1], [0, 0, -1]), ([4, 5, 6, 7], [0, 0, 1]), ([0, 1, 5, 4], [0, -1, 0]), ([2, 3, 7, 6], [0, 1, 0]), ([1, 2, 6, 5], [1, 0, 0]), ([3, 0, 4, 7], [-1, 0, 0])]
    pos, tris, ranges, normals = [], [], [], []
    for q, n in quads:
        base = len(pos)
        pos += [c[i] for i in q]
        ranges.append([len(tris), 2])
        tris += [[base, base + 1, base + 2], [base, base + 2, base + 3]]
        normals.append(np.array(n, float))
    return np.array(pos), np.array(tris, dtype=np.int64), ranges, normals


# ---------------------------------------------------------------------------
# 曲率・法線
# ---------------------------------------------------------------------------


def test_mesh_curvature_of_a_sphere_is_one_over_radius_and_convex_positive() -> None:
    pos, tris = _icosphere(10.0, 4)
    n = vertex_normals(pos, tris)
    assert np.all(np.sum(n * pos, axis=1) > 0)  # 外向き
    k1, k2 = mesh_curvatures(pos, tris, n)
    assert np.median(k1) == pytest.approx(0.1, rel=0.02)
    assert np.median(k2) == pytest.approx(0.1, rel=0.02)
    # 内向きの法線（内側から見た球 = 凹）なら符号が反転する。
    k1i, k2i = mesh_curvatures(pos, tris[:, ::-1], -n)
    assert np.median(k1i) == pytest.approx(-0.1, rel=0.02)


def test_stl_analysis_welds_vertices_and_keeps_creases_flat() -> None:
    pos, tris, _ranges, normals = _box(10, 20, 30)
    soup = pos[tris].reshape(-1, 3)  # STL のように三角形ごとに 3 頂点
    upos, inv = weld(soup)
    assert len(upos) == 8 and len(inv) == len(soup)
    a = stl_analysis(soup, np.arange(len(soup), dtype=np.uint32))
    assert a is not None and a["method"] == "mesh"
    n = _dec(a["normals"], "i2").reshape(-1, 3) / NORMAL_SCALE
    # 箱の角は折れ目なので、表示用の法線はそれぞれの面の向きのまま（平均でぼかさない）。
    expect = np.repeat(np.array(normals), 6, axis=0)
    assert np.allclose(n, expect, atol=1e-4)


def test_cad_curvature_is_exact_and_signed_by_face_orientation() -> None:
    cq = pytest.importorskip("cadquery")
    from src.cad.export_mesh import Options, shape_to_viewer_data

    shape = cq.Workplane().box(40, 40, 10).faces(">Z").workplane().hole(10).edges("|Z").fillet(3)
    data = shape_to_viewer_data(shape.val(), Options(), {"kind": "code"})
    a = data["analysis"]
    assert a["method"] == "exact"
    k1, k2 = _dec(a["k1"], "f4"), _dec(a["k2"], "f4")
    kinds = {f["geomType"] for f in data["faces"]}
    assert {"PLANE", "CYLINDER"} <= kinds
    # 外側の丸め R3 は凸（+1/3）、穴 R5 の内面は凹（-1/5）、平面は 0。
    assert np.isclose(k1.max(), 1 / 3, atol=1e-6)
    assert np.isclose(k2.min(), -1 / 5, atol=1e-6)
    # 法線は面の表側（ソリッドの外側）を向く: 上面の頂点は +Z。
    n = _dec(a["normals"], "i2").reshape(-1, 3) / NORMAL_SCALE
    idx = _dec(data["mesh"]["indices"], "u4").reshape(-1, 3)
    top = next(f for f in data["faces"] if f["geomType"] == "PLANE" and np.allclose(f.get("normal", [0, 0, 0]), [0, 0, 1]))
    s, c = data["mesh"]["faceRanges"][top["id"]]
    assert np.allclose(n[np.unique(idx[s : s + c])], [0, 0, 1], atol=1e-4)
    # 解析を止めると付かない（比べる前の形・基準モデル）。
    assert "analysis" not in shape_to_viewer_data(shape.val(), Options(surface_analysis=False), {"kind": "code"})


# ---------------------------------------------------------------------------
# 最近点・偏差・位置合わせ
# ---------------------------------------------------------------------------


def test_closest_point_on_triangle_regions() -> None:
    a = np.array([[0.0, 0, 0]] * 4)
    b = np.array([[1.0, 0, 0]] * 4)
    c = np.array([[0.0, 1, 0]] * 4)
    p = np.array([[0.2, 0.2, 1], [-1, -1, 0], [0.5, -1, 0], [1, 1, 0]])
    out = A.closest_on_triangles(p, a, b, c)
    assert np.allclose(out, [[0.2, 0.2, 0], [0, 0, 0], [0.5, 0, 0], [0.5, 0.5, 0]])


def test_deviation_is_signed_outside_positive_including_edges_and_corners() -> None:
    pos, tris, ranges, normals = _box(100, 60, 20)
    index = A.SurfaceIndex(pos, tris)
    vnorm = np.repeat(np.array(normals), 4, axis=0)
    # 面の頂点を外へずらす: 角・稜線の上の点も、隣の面の三角形でなく自分の面で符号が決まる（+）。
    target = A.TargetMesh(pos + 0.3 * vnorm, tris, ranges)
    assert np.allclose(A.deviations(target, index, np.eye(4)), 0.3, atol=1e-5)
    # 面の中の点を内へずらす（角の点を内へずらすと隣の面の上に載るので、面の中心で確かめる）: −。
    centers = np.array([pos[tris[s : s + c].ravel()].mean(axis=0) for s, c in ranges])
    d, _near, _n = index.closest(centers - 0.3 * np.array(normals))
    assert np.allclose(d, -0.3, atol=1e-5)
    stats = A.deviation_stats(np.array([0.0, 0.05, 0.2, -0.2]), np.array([1.0, 1, 1, 1]), 0.1)
    assert stats["within_tolerance_ratio"] == 0.5 and stats["above_ratio"] == 0.25 and stats["below_ratio"] == 0.25


def _moved(T: np.ndarray, pos: np.ndarray) -> np.ndarray:
    return A.apply(np.linalg.inv(T), pos)


def test_bestfit_recovers_a_rigid_move() -> None:
    pos, tris = _icosphere(1.0, 3)
    pos = pos * [30, 15, 8]  # 3 軸の長さが違う楕円体（主軸で粗く合わせられる）
    index = A.SurfaceIndex(pos, tris)
    T_true = np.eye(4)
    T_true[:3, :3] = A.rotation(np.radians([10, -5, 40]))
    T_true[:3, 3] = [4, -2, 3]
    target = A.TargetMesh(_moved(T_true, pos), tris, [[0, len(tris)]])
    T, info = A.align(target, index, "bestfit")
    assert info["method"] == "bestfit" and info["rms"] < 1e-3
    d = A.deviations(target, index, T)
    assert np.abs(d).max() < 1e-2


def _pt(T_true: np.ndarray, p: list[float]) -> dict:
    """基準の座標の点 p を、対象（T_true で動かした形）の上の点のデータムにする。"""
    return {"type": "point", "point": _moved(T_true, np.array([p], float))[0].tolist()}


def test_point_datums_fix_dof_in_priority_order() -> None:
    pos, tris, ranges, _normals = _box(100, 60, 20)
    index = A.SurfaceIndex(pos, tris)
    # 対象の底面（A）だけを 0.5 下げた（反った）形: データム A で合わせると底面が基準に合い、上面が +0.5 ずれる。
    target_pos = pos.copy()
    bottom = np.arange(4)  # 底面の 4 頂点（_box の 1 つめの面）
    target_pos[bottom, 2] -= 0.5
    T_true = np.eye(4)
    T_true[:3, 3] = [0.3, -0.2, 0.4]
    target = A.TargetMesh(_moved(T_true, target_pos), tris, ranges)
    datums = {"A": _pt(T_true, [50, 30, -0.5]), "B": _pt(T_true, [50, 0, 10]), "C": _pt(T_true, [0, 30, 10])}
    T, info = A.align(target, index, "datum", start=np.eye(4), datums=datums, pad_radius=8)
    assert info["method"] == "datum" and info["datum_mode"] == "priority"
    assert info["datums"]["A"]["dof"] == 3 and info["datums"]["A"]["type"] == "point"
    d = A.deviations(target, index, T)
    top = target.triangles[ranges[1][0] : ranges[1][0] + 2].ravel()
    assert np.allclose(d[bottom], 0, atol=1e-4)
    assert np.allclose(d[top], 0.5, atol=1e-3)
    with pytest.raises(A.AlignError):
        A.align(target, index, "datum", start=np.eye(4), datums={})
    with pytest.raises(A.AlignError):
        A.align(target, index, "faces", start=np.eye(4), faces=[])


def test_point_datum_pad_uses_only_the_surface_connected_to_the_point() -> None:
    pos, tris, ranges, _normals = _box(100, 60, 2)  # 厚さ 2 の板
    target = A.TargetMesh(pos, tris, ranges)
    # 板の真ん中: 半径 5 の中には裏面（距離 2）も入るが、上面とは半径の外の側面を通じてしかつながらないので入らない。
    pts = target.pad_points(np.array([50.0, 30, 2]), 5.0, 500, np.random.default_rng(0))
    assert len(pts) > 100 and np.allclose(pts[:, 2], 2.0)
    assert np.all(np.linalg.norm(pts - [50, 30, 2], axis=1) <= 5 + 1e-9)


def _plate_with_holes(holes: list[tuple[float, float]], r: float = 5.0) -> tuple[np.ndarray, np.ndarray]:
    """z=0 の板（100×100）と、板から下へ深さ 10 の穴の壁（中心 holes、半径 r）。板の三角形は穴の上も覆う（試験用）。"""
    pos = [[0, 0, 0], [100, 0, 0], [100, 100, 0], [0, 100, 0]]
    tris = [[0, 1, 2], [0, 2, 3]]
    seg = 64
    for cx, cy in holes:
        base = len(pos)
        for i in range(seg):
            a = 2 * np.pi * i / seg
            pos += [[cx + r * np.cos(a), cy + r * np.sin(a), 0], [cx + r * np.cos(a), cy + r * np.sin(a), -10]]
        for i in range(seg):
            j = (i + 1) % seg
            t0, b0, t1, b1 = base + 2 * i, base + 2 * i + 1, base + 2 * j, base + 2 * j + 1
            tris += [[t0, b0, b1], [t0, b1, t1]]
    return np.array(pos, float), np.array(tris, dtype=np.int64)


def _hole(T_true: np.ndarray, c: tuple[float, float], dia: float, pin: float) -> dict:
    center = _moved(T_true, np.array([[c[0], c[1], 0.0]]))[0]
    axis = np.linalg.inv(T_true)[:3, :3] @ [0, 0, 1]
    return {"type": "hole", "center": center.tolist(), "axis": axis.tolist(), "diameter": dia, "pin": pin}


def test_fit_reference_hole_finds_the_hole_center_and_radius() -> None:
    pos, tris = _plate_with_holes([(30, 40)])
    index = A.SurfaceIndex(pos, tris)
    got = A.fit_reference_hole(index, np.array([31.5, 39.0, 0]), np.array([0, 0, 1.0]), 5.0)
    assert got is not None
    c, r = got
    assert np.allclose(c, [30, 40, 0], atol=0.05) and r == pytest.approx(5.0, abs=0.05)
    # 穴の無いところでは見つからない。
    assert A.fit_reference_hole(index, np.array([70.0, 70, 0]), np.array([0, 0, 1.0]), 5.0) is None


def test_two_datum_holes_with_round_pins_recover_the_position() -> None:
    pos, tris = _plate_with_holes([(30, 40), (80, 40)])
    index = A.SurfaceIndex(pos, tris)
    T_true = np.eye(4)
    T_true[:3, :3] = A.rotation(np.radians([0, 0, 1.5]))
    T_true[:3, 3] = [1.2, -0.8, 0.3]
    target = A.TargetMesh(_moved(T_true, pos), tris, [[0, len(tris)]])
    datums = {
        "A": _pt(T_true, [55, 80, 0]),
        # 基準穴は A〜D とは別の枠（H1・H2）。隙間なしのピン: 穴の中心をピンの軸に合わせる。
        "H1": _hole(T_true, (30, 40), 10.0, 10.0),
        "H2": _hole(T_true, (80, 40), 10.0, 10.0),
    }
    T, info = A.align(target, index, "datum", start=np.eye(4), datums=datums, pad_radius=15)
    assert info["datums"]["H1"]["type"] == "hole" and info["datums"]["H1"]["offset"] < 1e-3
    assert info["datums"]["H1"]["dof"] == 2 and info["datums"]["H2"]["dof"] == 1
    assert np.allclose(T, T_true, atol=1e-3)
    # 点の枠（A〜D）に穴、穴の枠に点は入れられない（基準穴は H1・H2 の 2 本まで）。
    with pytest.raises(A.AlignError, match="must be a point"):
        A.align(target, index, "datum", start=np.eye(4), datums={**datums, "D": _hole(T_true, (30, 40), 10.0, 10.0)})
    with pytest.raises(A.AlignError, match="must be a datum hole"):
        A.align(target, index, "datum", start=np.eye(4), datums={**datums, "H2": _pt(T_true, [55, 80, 0])})


def test_priority_order_puts_the_datum_holes_first() -> None:
    # 検査具と同じく穴 1・穴 2・当て面 A の順。この 3 つで 6 自由度が決まるので、後の段の B（板の縁からずれた点）は効かない。
    pos, tris = _plate_with_holes([(30, 40), (80, 40)])
    index = A.SurfaceIndex(pos, tris)
    T_true = np.eye(4)
    T_true[:3, 3] = [0.7, 0.4, 0]
    target = A.TargetMesh(_moved(T_true, pos), tris, [[0, len(tris)]])
    datums = {
        "A": _pt(T_true, [55, 80, 0]),
        "B": _pt(T_true, [20, 85, 0]),
        "H1": _hole(T_true, (30, 40), 10.0, 10.0),
        "H2": _hole(T_true, (80, 40), 10.0, 10.0),
    }
    T, info = A.align(target, index, "datum", start=np.eye(4), datums=datums, pad_radius=10)
    assert list(info["datums"]) == ["H1", "H2", "A", "B"]
    assert np.allclose(T, T_true, atol=1e-3)


def test_datum_hole_pin_with_clearance_stops_at_the_pin() -> None:
    pos, tris = _plate_with_holes([(30, 40)])
    index = A.SurfaceIndex(pos, tris)
    T_true = np.eye(4)
    T_true[:3, 3] = [2.0, 0, 0]  # 穴が x に 2 ずれた位置から
    target = A.TargetMesh(_moved(T_true, pos), tris, [[0, len(tris)]])
    datums = {"A": _pt(T_true, [60, 80, 0]), "H1": _hole(T_true, (30, 40), 10.0, 9.0)}  # 直径 9 のピン: 隙間 0.5
    T, info = A.align(target, index, "datum", start=np.eye(4), datums=datums, pad_radius=15)
    hole = info["datums"]["H1"]
    assert hole["clearance"] == pytest.approx(0.5) and hole["offset"] == pytest.approx(0.5, abs=0.02)
    # 隙間の中なら動かさない。
    T_true[:3, 3] = [0.3, 0, 0]
    target = A.TargetMesh(_moved(T_true, pos), tris, [[0, len(tris)]])
    datums = {"A": _pt(T_true, [60, 80, 0]), "H1": _hole(T_true, (30, 40), 10.0, 9.0)}
    T, info = A.align(target, index, "datum", start=np.eye(4), datums=datums, pad_radius=15)
    assert info["datums"]["H1"]["offset"] == pytest.approx(0.3, abs=0.02)


def _sheet_with_openings(holes: list[tuple[float, float]], r: float = 5.0) -> tuple[np.ndarray, np.ndarray]:
    """z=0 の厚さの無い板（100×100。板金のサーフェース・スキャンの STL 等）に、壁の無い丸い開口だけがある形。"""
    from scipy.spatial import Delaunay

    g = np.linspace(0, 100, 41)
    xx, yy = np.meshgrid(g, g)
    pts = np.stack([xx.ravel(), yy.ravel()], axis=1)
    for cx, cy in holes:
        pts = pts[np.hypot(pts[:, 0] - cx, pts[:, 1] - cy) > r * 1.2]
    for cx, cy in holes:
        a = np.linspace(0, 2 * np.pi, 48, endpoint=False)
        pts = np.concatenate([pts, np.stack([cx + r * np.cos(a), cy + r * np.sin(a)], axis=1)])
    tris = Delaunay(pts).simplices
    cen = pts[tris].mean(axis=1)
    for cx, cy in holes:
        tris = tris[np.hypot(cen[:, 0] - cx, cen[:, 1] - cy) > r * 0.999]
        cen = pts[tris].mean(axis=1)
    pos = np.concatenate([pts, np.zeros((len(pts), 1))], axis=1)
    return pos, tris.astype(np.int64)


def test_datum_holes_are_found_by_the_opening_when_the_hole_has_no_wall() -> None:
    # ② がサーフェース・スキャンで穴の壁が無いと、壁の点から穴を探すだけでは「基準モデルに穴が無い」になっていた。
    pos, tris = _sheet_with_openings([(30, 40), (80, 40)])
    index = A.SurfaceIndex(pos, tris)
    got = A.fit_reference_hole(index, np.array([31.0, 39.2, 0]), np.array([0, 0, 1.0]), 5.0)
    assert got is not None
    c, r = got
    assert np.allclose(c, [30, 40, 0], atol=0.05) and r == pytest.approx(5.0, abs=0.1)
    assert A.fit_reference_hole(index, np.array([60.0, 75, 0]), np.array([0, 0, 1.0]), 5.0) is None
    T_true = np.eye(4)
    T_true[:3, :3] = A.rotation(np.radians([0, 0, 1.0]))
    T_true[:3, 3] = [1.0, -0.6, 0.2]
    target = A.TargetMesh(_moved(T_true, pos), tris, [[0, len(tris)]])
    datums = {"A": _pt(T_true, [55, 80, 0]), "H1": _hole(T_true, (30, 40), 10.0, 10.0), "H2": _hole(T_true, (80, 40), 10.0, 10.0)}
    T, info = A.align(target, index, "datum", start=np.eye(4), datums=datums, pad_radius=15)
    assert info["datums"]["H1"]["offset"] < 1e-2
    assert np.allclose(T, T_true, atol=1e-2)


def test_surface_field_at_interpolates_inside_the_nearest_triangle() -> None:
    pos, tris = _sheet_with_openings([])
    index = A.SurfaceIndex(pos, tris)
    field = np.stack([pos[:, 0] * 2 + 1, pos[:, 1] - pos[:, 0]], axis=1)  # 平面の上の 1 次の値は三角形の中で正確に補える
    pts = np.array([[12.3, 45.6, 0.7], [77.7, 3.2, -0.4]])
    got = A.surface_field_at(index, pos, tris, field, pts)
    assert np.allclose(got, [[12.3 * 2 + 1, 45.6 - 12.3], [77.7 * 2 + 1, 3.2 - 77.7]], atol=1e-9)


def test_closest_in_threads_matches_the_single_thread_result(monkeypatch) -> None:
    pos, tris = _icosphere(10.0, 4)
    index = A.SurfaceIndex(pos, tris)
    pts = np.random.default_rng(1).normal(size=(5000, 3)) * 12
    monkeypatch.setattr(A, "PARALLEL_CHUNK", 10**9)
    d1, n1, _ = index.closest(pts)
    monkeypatch.setattr(A, "PARALLEL_CHUNK", 300)
    seen: list[float] = []
    d2, n2, _ = index._closest(pts, None, seen.append)
    assert np.allclose(d1, d2) and np.allclose(n1, n2)
    assert seen and seen[-1] == 1.0 and seen == sorted(seen)
    # 進み具合の関数が AlignCancelled を投げれば止まる。
    def stop(_f: float) -> None:
        raise A.AlignCancelled()

    with pytest.raises(A.AlignCancelled):
        index._closest(pts, None, stop)


def test_datum_d_by_priority_or_average() -> None:
    pos, tris, ranges, _normals = _box(100, 60, 20)
    index = A.SurfaceIndex(pos, tris)
    target_pos = pos.copy()
    target_pos[np.arange(4), 2] -= 0.5  # 底面が反っている
    target = A.TargetMesh(target_pos, tris, ranges)
    datums = {
        "A": {"type": "point", "point": [50, 30, -0.5]},
        "B": {"type": "point", "point": [50, 0, 10]},
        "C": {"type": "point", "point": [0, 30, 10]},
        "D": {"type": "point", "point": [50, 30, 20]},  # 上面
    }
    T, info = A.align(target, index, "datum", start=np.eye(4), datums=datums, pad_radius=8)
    # 優先: D は最後の段（C の 1 自由度）にだけ効くので、A で決めた高さ（底面が基準に合う）は変わらない。
    assert info["datums"]["D"]["weight"] == pytest.approx(A.DATUM_D_WEIGHT)
    d = A.deviations(target, index, T)
    assert np.allclose(d[np.arange(4)], 0, atol=1e-3)
    # 平均: 底面と上面の両方に同じ重みで当てるので、反りを上下に分け合う。
    T, info = A.align(target, index, "datum", start=np.eye(4), datums=datums, pad_radius=8, datum_mode="average")
    assert info["datum_mode"] == "average"
    d = A.deviations(target, index, T)
    assert 0.05 < float(np.abs(d[np.arange(4)]).mean()) < 0.45


def test_as_matrix_rejects_non_rigid_or_broken_transforms() -> None:
    assert A.as_matrix(np.eye(4).tolist()) is not None
    assert A.as_matrix([[2, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]]) is None
    assert A.as_matrix([[1, 0, 0]]) is None
    assert A.as_matrix("x") is None


def test_coarse_candidates_are_rotations_whatever_the_eigenvector_handedness() -> None:
    # eigh の固有ベクトルの並びが左手系だと、符号の積が +1 の 4 通りがすべて鏡映になり候補が 0 個になっていた
    pos, tris, _ranges, _normals = _box(10, 5, 2)
    index = A.SurfaceIndex(pos, tris)
    rng = np.random.default_rng(0)
    src = index.sample_points(3000, rng)
    for flip in (np.diag([1.0, 1.0, 1.0]), np.diag([1.0, 1.0, -1.0])):
        cands = A.coarse_candidates(src @ flip, index, rng)
        assert len(cands) == 4
        for T in cands:
            assert np.linalg.det(T[:3, :3]) > 0


def test_weld_treats_negative_zero_as_the_same_vertex() -> None:
    pos = np.array([[0.0, 1.0, 2.0], [-0.0, 1.0, 2.0], [1.0, -0.0, 0.0], [1.0, 0.0, -0.0]], dtype=np.float32)
    upos, inv = weld(pos)
    assert len(upos) == 2
    assert inv[0] == inv[1] and inv[2] == inv[3]


def _scan_sheet(holes: list[tuple[float, float, float]], jitter: float = 0.0, seed: int = 0) -> tuple[np.ndarray, np.ndarray]:
    """z=0 のスキャンのような板（100×100、0.8 mm の格子を少し乱した点の Delaunay）に、壁の無い丸い開口がある形。

    holes は (cx, cy, r)。jitter は開口の縁の点の半径方向の乱れ（ATOS 等のスキャンのガタガタな縁のつもり）。
    """
    from scipy.spatial import Delaunay

    rng = np.random.default_rng(seed)
    g = np.arange(0, 100.0001, 0.8)
    xx, yy = np.meshgrid(g, g)
    pts = np.stack([xx.ravel(), yy.ravel()], axis=1)
    inner = (pts > 0.5).all(axis=1) & (pts < 99.5).all(axis=1)
    pts[inner] += rng.uniform(-0.2, 0.2, size=(int(inner.sum()), 2))
    for cx, cy, r in holes:
        pts = pts[np.hypot(pts[:, 0] - cx, pts[:, 1] - cy) > r + 0.4]
    for cx, cy, r in holes:
        n = max(24, int(2 * np.pi * r / 0.5))
        a = np.linspace(0, 2 * np.pi, n, endpoint=False)
        rr = r + rng.uniform(-jitter, jitter, size=n)
        pts = np.concatenate([pts, np.stack([cx + rr * np.cos(a), cy + rr * np.sin(a)], axis=1)])
    tris = Delaunay(pts).simplices
    cen = pts[tris].mean(axis=1)
    keep = np.ones(len(tris), dtype=bool)
    for cx, cy, r in holes:
        keep &= np.hypot(cen[:, 0] - cx, cen[:, 1] - cy) > r - jitter
    tris = tris[keep]
    pos = np.concatenate([pts, np.zeros((len(pts), 1))], axis=1)
    return pos, tris.astype(np.int64)


def test_reference_hole_is_not_pulled_by_a_nearby_opening() -> None:
    # ⌀16.1 の穴の 16 mm 先に ⌀6 の別の開口。以前は 2.5 × 半径（20 mm）以内の縁の点をまとめて円を当てはめ、
    # 予想の中心が 2〜3 mm ずれていると、中心が 3 mm ほど別の開口の方へずれた（ピンとの隙間 0.5 mm より大きい）。
    pos, tris = _scan_sheet([(50, 50, 8.05), (66, 50, 3.0)])
    index = A.SurfaceIndex(pos, tris)
    for start in ([50.8, 49.5, 0], [52.0, 48.5, 0], [53.0, 51.0, 0]):
        got = A.fit_reference_hole(index, np.array(start), np.array([0, 0, 1.0]), 8.05)
        assert got is not None
        c, r = got
        assert np.allclose(c, [50, 50, 0], atol=0.05) and r == pytest.approx(8.05, abs=0.1)


def test_reference_hole_on_a_jagged_scan_edge_with_noise_holes() -> None:
    # ATOS 等のスキャンの穴の縁（±0.3 mm のガタガタ）と、近くのスキャンの欠け（小さい開口）。
    pos, tris = _scan_sheet([(40, 60, 8.05), (47, 70, 1.2), (30, 52, 0.9)], jitter=0.3, seed=3)
    index = A.SurfaceIndex(pos, tris)
    got = A.fit_reference_hole(index, np.array([41.5, 58.7, 0]), np.array([0, 0, 1.0]), 8.0)
    assert got is not None
    c, r = got
    # 半径は縁の凹凸の内側寄り（三角形は凹んだ所までしか無い）に読むので、径は緩く比べる。中心が合っていればよい。
    assert np.allclose(c, [40, 60, 0], atol=0.12) and r == pytest.approx(8.05, abs=0.4)


def test_reference_hole_picks_the_nearest_similar_hole_and_skips_half_holes() -> None:
    # 同じ径の穴が 2 つあれば、予想の中心に近い方。径の違う穴・板の縁の半円の切り欠きは対応穴にしない。
    pos, tris = _scan_sheet([(30, 50, 5.0), (52, 50, 5.0), (40, 30, 10.0), (70, 100, 5.0)])
    index = A.SurfaceIndex(pos, tris)
    a = np.array([0, 0, 1.0])
    c, _r = A.fit_reference_hole(index, np.array([38.0, 50, 0]), a, 5.0)
    assert np.allclose(c, [30, 50, 0], atol=0.05)
    c, _r = A.fit_reference_hole(index, np.array([44.0, 50, 0]), a, 5.0)
    assert np.allclose(c, [52, 50, 0], atol=0.05)
    # (40, 30) は ⌀20 の穴で ⌀10 とは違う。(70, 100) は板の縁で半分しか無い。
    assert A.fit_reference_hole(index, np.array([40.0, 30, 0]), a, 5.0) is None
    assert A.fit_reference_hole(index, np.array([70.0, 97, 0]), a, 5.0) is None


def test_datum_holes_align_a_scan_with_nearby_openings() -> None:
    # 基準穴のそばに小さい開口があるスキャンの板を、穴 2 本と当て面 A で合わせる（以前は対応穴の中心が別の開口へ
    # 引かれて、位置合わせが回転・ずれていた）。
    pos, tris = _scan_sheet([(30, 40, 8.05), (46, 40, 3.0), (75, 40, 8.05), (75, 56, 2.5)], jitter=0.15, seed=5)
    index = A.SurfaceIndex(pos, tris)
    T_true = np.eye(4)
    T_true[:3, :3] = A.rotation(np.radians([0, 0, 1.0]))
    T_true[:3, 3] = [2.0, -1.5, 0.2]
    target = A.TargetMesh(_moved(T_true, pos), tris, [[0, len(tris)]])
    datums = {"A": _pt(T_true, [55, 80, 0]), "H1": _hole(T_true, (30, 40), 16.1, 16.1), "H2": _hole(T_true, (75, 40), 16.1, 16.1)}
    T, info = A.align(target, index, "datum", start=np.eye(4), datums=datums, pad_radius=10)
    assert info["datums"]["H1"]["offset"] < 0.05 and info["datums"]["H2"]["offset"] < 0.05
    assert np.allclose(T[:3, :3], T_true[:3, :3], atol=2e-3) and np.allclose(T[:3, 3], T_true[:3, 3], atol=0.1)


def _warped_scan(holes: list[tuple[float, float, float]], warp: float, noise: float, seed: int = 0) -> tuple[np.ndarray, np.ndarray]:
    """_scan_sheet を反らせ（y = 40 からの距離の 2 乗で、y = 100 で warp）、表面にノイズを足したもの（クランプしたスキャンのつもり）。"""
    pos, tris = _scan_sheet(holes, jitter=0.1, seed=seed)
    rng = np.random.default_rng(seed + 1)
    pos[:, 2] = warp * ((pos[:, 1] - 40) / 60) ** 2 + rng.normal(0, noise, len(pos))
    return pos, tris


def test_holes_and_three_clamp_points_seat_on_all_three_points() -> None:
    # 実際に 3 点でクランプしたスキャンを、穴 2 本と A・B・C で合わせる（GOM Inspect の RPS と同じ）。以前は A の当て面の局所的な
    # 傾きで 3 自由度を決めて B・C が浮き、穴 2 本と A で 6 自由度が決まった後の B の段がノイズの向きで大きく回って、
    # 穴が探す範囲から外れ「穴が見つからない」エラーになっていた。
    pos, tris = _warped_scan([(30, 40, 5.0), (80, 40, 5.0)], warp=0.4, noise=0.01)
    index = A.SurfaceIndex(pos, tris)
    flat, ftris = _scan_sheet([(30, 40, 5.0), (80, 40, 5.0)], seed=3)
    T_true = np.eye(4)
    T_true[:3, :3] = A.rotation(np.radians([0.3, -0.2, 1.0]))
    T_true[:3, 3] = [3.0, -2.0, 0.5]
    target = A.TargetMesh(_moved(T_true, flat), ftris, [[0, len(ftris)]])
    datums = {
        "H1": _hole(T_true, (30, 40), 10.0, 9.8),
        "H2": _hole(T_true, (80, 40), 10.0, 9.8),
        "A": _pt(T_true, [55, 90, 0]),
        "B": _pt(T_true, [10, 10, 0]),
        "C": _pt(T_true, [90, 10, 0]),
    }
    T, info = A.align(target, index, "datum", start=np.eye(4), datums=datums, pad_radius=5)
    assert "unused_datums" not in info
    for n in ("H1", "H2"):
        assert info["datums"][n]["found"] and info["datums"][n]["offset"] <= 0.1 + 0.02
    for n in ("A", "B", "C"):
        assert abs(info["datums"][n]["mean"]) < 0.01, (n, info["datums"][n]["mean"])
    # A だけなら（3 点目が無い）A の当て面の傾きで残りを決める（従来と同じ）。
    T, info = A.align(target, index, "datum", start=np.eye(4), datums={k: datums[k] for k in ("H1", "H2", "A")}, pad_radius=5)
    assert abs(info["datums"]["A"]["mean"]) < 0.01 and info["datums"]["H1"]["offset"] <= 0.12


def test_a_datum_hole_without_a_matching_hole_is_skipped_not_an_error() -> None:
    # 比較モデルに対応する穴が無い基準穴は使わずに、残りのデータムで合わせる（優先順にできる限り）。どれも使えないときだけエラー。
    pos, tris = _scan_sheet([(80, 40, 5.0)], seed=2)
    index = A.SurfaceIndex(pos, tris)
    T_true = np.eye(4)
    T_true[:3, 3] = [0.5, 0.3, 0.2]
    target = A.TargetMesh(_moved(T_true, pos), tris, [[0, len(tris)]])
    datums = {"H1": _hole(T_true, (30, 40), 10.0, 10.0), "H2": _hole(T_true, (80, 40), 10.0, 10.0), "A": _pt(T_true, [55, 80, 0])}
    T, info = A.align(target, index, "datum", start=np.eye(4), datums=datums, pad_radius=10)
    assert info["unused_datums"] == ["H1"] and info["datums"]["H1"]["found"] is False
    assert info["datums"]["H1"]["search"] > 0 and info["datums"]["H2"]["found"] is True
    # H2（1 自由度）と A で決まる分（高さ・傾き）は合う。面内の残りは決まらないので今の位置のまま。
    assert abs(T[2, 3] - T_true[2, 3]) < 0.02 and np.allclose(T[2, :3], [0, 0, 1], atol=1e-3)
    with pytest.raises(A.AlignError, match="datum hole H1: no hole of the same size"):
        A.align(target, index, "datum", start=np.eye(4), datums={"H1": datums["H1"]})


def test_bestfit_does_not_fly_off_along_a_direction_the_shape_barely_fixes() -> None:
    # 平らな板のスキャン（ノイズ）では面内の移動・回転がほとんど決まらない。以前はそのほぼ 0 の固有値で割って、桁違いに飛んでいた。
    pos, tris = _warped_scan([], warp=0.0, noise=0.02, seed=4)
    index = A.SurfaceIndex(pos, tris)
    T_true = np.eye(4)
    T_true[:3, 3] = [0.0, 0.0, 0.4]
    target = A.TargetMesh(_moved(T_true, pos), tris, [[0, len(tris)]])
    T, info = A.align(target, index, "bestfit")
    assert np.all(np.isfinite(T)) and info["rms"] < 0.05
    assert float(np.linalg.norm(T[:2, 3])) < 10 and abs(T[2, 3] - 0.4) < 0.05


# ---------------------------------------------------------------------------
# 片面のベストフィット（板の表裏を取り違えない）
# ---------------------------------------------------------------------------
def _grid(sx: float, sy: float, z: float, n: int = 24, up: bool = True) -> tuple[np.ndarray, np.ndarray]:
    """z の高さの平らな面（片面のスキャン・FEM の板の面の代わり）。up なら法線が +z になる巻き方向。"""
    xs, ys = np.linspace(5, sx - 5, n), np.linspace(5, sy - 5, n)
    X, Y = np.meshgrid(xs, ys, indexing="ij")
    pos = np.column_stack([X.ravel(), Y.ravel(), np.full(X.size, z)])
    tris = []
    for i in range(n - 1):
        for j in range(n - 1):
            a, b, c, d = i * n + j, (i + 1) * n + j, (i + 1) * n + j + 1, i * n + j + 1
            tris += [[a, b, c], [a, c, d]] if up else [[a, c, b], [a, d, c]]
    return pos, np.array(tris, dtype=np.int64)


def test_one_sided_icp_matches_only_the_face_with_the_same_orientation() -> None:
    # 厚さ 2 の板（① は表 z=2・裏 z=0 を持つ）。表面だけの比較モデルが裏の方に近い z=0.9 から始まっても、向きを見れば表へ合う。
    pos, tris, _r, _n = _box(100, 60, 2)
    index = A.SurfaceIndex(pos, tris)
    gpos, gtris = _grid(100, 60, 0.9)
    src, src_n = A.TargetMesh(gpos, gtris, [[0, len(gtris)]]).sample_with_normals(600, np.random.default_rng(0))
    T, _info = A.icp(index, [(src, 6)], np.eye(4), normals=[src_n], orient=1.0)
    assert abs(T[2, 3] - 1.1) < 0.02
    T, _info = A.icp(index, [(src, 6)], np.eye(4))  # 両面: 近い裏へ吸い付く
    assert abs(T[2, 3] + 0.9) < 0.02


def test_surface_orientation_follows_the_nearby_face_or_the_file_winding() -> None:
    pos, tris, _r, _n = _box(100, 60, 2)
    index = A.SurfaceIndex(pos, tris)
    rng = np.random.default_rng(1)
    for up, sign in ((True, 1.0), (False, -1.0)):
        gpos, gtris = _grid(100, 60, 2.3, up=up)
        src, src_n = A.TargetMesh(gpos, gtris, [[0, len(gtris)]]).sample_with_normals(400, rng)
        assert A.surface_orientation(index, src, src_n, np.eye(4)) == (sign, "current")
    # ① から遠いところにあるときはファイルの巻き方向のまま
    far = np.eye(4)
    far[2, 3] = 50
    gpos, gtris = _grid(100, 60, 2.3)
    src, src_n = A.TargetMesh(gpos, gtris, [[0, len(gtris)]]).sample_with_normals(400, rng)
    assert A.surface_orientation(index, src, src_n, far) == (1.0, "file")


def test_bestfit_auto_side_fits_a_one_sided_surface_to_the_front_face() -> None:
    pos, tris, _r, _n = _box(100, 60, 2)
    index = A.SurfaceIndex(pos, tris)
    gpos, gtris = _grid(100, 60, 2.3)
    target = A.TargetMesh(gpos, gtris, [[0, len(gtris)]])
    T, info = A.align(target, index, "bestfit")
    assert info["side"] == "auto" and info["surface_side"] == "front" and info["side_by"] == "current"
    assert abs(T[2, 3] + 0.3) < 0.02
    _T, info = A.align(target, index, "bestfit", side="both")
    assert info["surface_side"] == "both"


def test_bestfit_keeps_the_current_pose_when_a_flipped_candidate_fits_as_well() -> None:
    # 対称な箱は 180° 回した候補も同じくらい合う。今の姿勢でも合っているなら、回した姿勢へ飛ばない。
    pos, tris, _r, _n = _box(40, 30, 20)
    index = A.SurfaceIndex(pos, tris)
    T_true = np.eye(4)
    T_true[:3, 3] = [0.3, -0.2, 0.1]
    target = A.TargetMesh(_moved(T_true, pos), tris, [[0, len(tris)]])
    T, info = A.align(target, index, "bestfit")
    assert info["rms"] < 1e-2
    assert np.allclose(T[:3, :3], np.eye(3), atol=1e-2)


def test_faces_method_uses_given_triangles_instead_of_whole_faces() -> None:
    # 範囲選択で面の一部の三角形だけを選んだとき: faces が空でも triangles で合わせる。
    pos, tris, ranges, _normals = _box(100, 60, 20)
    index = A.SurfaceIndex(pos, tris)
    T_true = np.eye(4)
    T_true[:3, 3] = [0.0, 0.0, 0.3]
    target = A.TargetMesh(_moved(T_true, pos), tris, ranges)
    top = list(range(ranges[1][0], ranges[1][0] + ranges[1][1]))
    T, info = A.align(target, index, "faces", start=np.eye(4), faces=[], triangles=np.array(top + [999, -1]))
    assert info["method"] == "faces" and info["triangle_count"] == 2 and info["face_count"] == 0
    # 上面だけで合わせるので、z の 0.3 のずれが戻る。
    assert abs(T[2, 3]) == pytest.approx(0.3, abs=1e-3)


# ---------------------------------------------------------------------------
# 基準穴を比較モデルの穴の一覧（穴検知の結果）の縁で測る
# ---------------------------------------------------------------------------


def _fem_shell(holes: list[tuple[float, float]], r: float = 5.0, step: float = 5.0, nseg: int = 16, refine: float = 8.0, squash: float = 1.0):
    """シミュレーション（CAE）の STL のような厚さの無い板（400×300）。穴の周り（中心から refine 以内）の三角形だけを 4 つに分け、
    隣は分けない（アダプティブメッシュのハンギングノード。継ぎ目の辺は 1 つの三角形にしか属さない）。squash は穴を x の向きに
    縮める割合（スプリングバックで楕円になった穴）。三角形ごとに頂点を持つ（STL と同じ）頂点・三角形と、穴検知の穴の縁。"""
    from scipy.spatial import Delaunay

    from src.cad.mesh_data import b64
    from src.cad.reference import hole_loop_segments
    from src.cad.topology import find_boundary_holes

    g, h = np.arange(0, 400.0001, step), np.arange(0, 300.0001, step)
    xx, yy = np.meshgrid(g, h)
    pts = np.stack([xx.ravel(), yy.ravel()], axis=1)
    for cx, cy in holes:
        pts = pts[np.hypot(pts[:, 0] - cx, pts[:, 1] - cy) > r + 0.6 * step]
    for cx, cy in holes:
        a = np.linspace(0, 2 * np.pi, nseg, endpoint=False)
        pts = np.concatenate([pts, np.stack([cx + r * np.cos(a), cy + r * np.sin(a)], axis=1)])
    tris = Delaunay(pts).simplices
    for cx, cy in holes:
        tris = tris[np.hypot(*(pts[tris].mean(axis=1) - [cx, cy]).T) > r * 0.999]
    pos = [np.array([x, y, 0.0]) for x, y in pts]
    for cx, cy in holes:
        sel = np.hypot(*(np.array(pos)[tris].mean(axis=1)[:, :2] - [cx, cy]).T) < refine
        out, cache = list(tris[~sel]), {}

        def mid(i: int, j: int) -> int:
            key = (min(i, j), max(i, j))
            if key not in cache:
                pos.append((pos[i] + pos[j]) / 2)
                cache[key] = len(pos) - 1
            return cache[key]

        for i, j, k in tris[sel]:
            ij, jk, ki = mid(i, j), mid(j, k), mid(k, i)
            out += [[i, ij, ki], [j, jk, ij], [k, ki, jk], [ij, jk, ki]]
        tris = np.array(out, dtype=np.int64)
    pos = np.array(pos)
    for cx, cy in holes:
        near = np.hypot(pos[:, 0] - cx, pos[:, 1] - cy) < r + 0.01
        pos[near, 0] = cx + (pos[near, 0] - cx) * squash
    pos[:, 2] = 1.5 * ((pos[:, 0] - 200) / 200) ** 2 + 0.75 * (pos[:, 1] - 150) / 150  # スプリングバックの反り
    p = pos[tris].reshape(-1, 3)
    idx = np.arange(len(p), dtype=np.int64).reshape(-1, 3)
    data = {
        "mesh": {"positions": b64(p.astype(np.float32), "f4"), "indices": b64(idx.astype(np.uint32), "u4"), "faceRanges": [[0, len(idx)]]},
        "faces": [{"id": 0}],
        "source": {"format": "STL"},
    }
    data.update({k: v for k, v in (find_boundary_holes(data, 0.1) or {}).items() if k in ("holeList", "holes")})
    return p, idx, hole_loop_segments(data)


def _cad_plate_target() -> A.TargetMesh:
    """① の CAD（板厚 1.2 の板に ⌀10 の穴が 2 つ。上面 z = 0.6）。位置合わせで動かす側。"""
    pos = [[0, 0, 0.6], [400, 0, 0.6], [400, 300, 0.6], [0, 300, 0.6]]
    tris = [[0, 1, 2], [0, 2, 3]]  # 上面（穴の上も覆う。試験用）
    for cx, cy in ((60, 80), (340, 80)):
        base = len(pos)
        for i in range(64):
            a = 2 * np.pi * i / 64
            pos += [[cx + 5 * np.cos(a), cy + 5 * np.sin(a), 0.6], [cx + 5 * np.cos(a), cy + 5 * np.sin(a), -0.6]]
        for i in range(64):
            j = (i + 1) % 64
            t0, b0, t1, b1 = base + 2 * i, base + 2 * i + 1, base + 2 * j, base + 2 * j + 1
            tris += [[t0, b0, b1], [t0, b1, t1]]
    pos_a, tris_a = np.array(pos, float), np.array(tris, dtype=np.int64)
    return A.TargetMesh(pos_a, tris_a, [[0, len(tris_a)]])


def _hole_datums(pin: float) -> dict:
    out = {n: {"type": "hole", "center": [x, y, 0.6], "axis": [0, 0, 1], "diameter": 10.0, "pin": pin} for n, (x, y) in (("H1", (60, 80)), ("H2", (340, 80)))}
    out["A"] = {"type": "point", "point": [200, 250, 0.6]}
    return out


def test_datum_holes_are_measured_on_the_hole_list_edges_across_mesh_seams() -> None:
    # CAE の STL（アダプティブメッシュ）で、穴の周りの継ぎ目の辺が穴の縁につながると、表面の点に円を当てはめる方法では
    # 継ぎ目の輪に当てはまって「対応する穴が見つからない」になり、A だけで合わせていた。穴検知の結果の縁なら見失わない。
    p, idx, loops = _fem_shell([(60.2, 80), (340.2, 80)])
    assert loops is not None and len(loops) == 2
    index = A.SurfaceIndex(p, idx)
    target = _cad_plate_target()
    T0 = np.eye(4)
    T0[:3, 3] = [0.3, -0.2, 0.1]
    _T, old = A.align(target, index, "datum", start=T0, datums=_hole_datums(9.6), pad_radius=5)
    assert old.get("unused_datums") == ["H1", "H2"]
    _T, info = A.align(target, index, "datum", start=T0, datums=_hole_datums(9.6), pad_radius=5, hole_loops=loops)
    assert "unused_datums" not in info
    for n in ("H1", "H2"):
        d = info["datums"][n]
        assert d["found"] and d["matched_by"] == "hole_edge"
        # 隙間は ① の径（(10 − 9.6) / 2 = 0.2）ではなく比較モデルの実際の縁（16 角形の内接円）で測る。
        assert d["clearance"] == pytest.approx(5 * np.cos(np.pi / 16) - 4.8, abs=0.01)
        assert d["interference"] < 1e-3 and d["offset"] <= d["clearance"] + 0.01


def test_pin_stops_at_the_edge_of_a_deformed_hole() -> None:
    # 楕円に潰れた穴: ピンは実際に縁の当たるところで止まる。短い向きの幅よりピンが太ければ、中心に置いても縁に食い込む。
    p, idx, loops = _fem_shell([(60, 80), (340, 80)], nseg=48, squash=0.97)
    index = A.SurfaceIndex(p, idx)
    target = _cad_plate_target()
    # 短い向きの半幅は 5 × 0.97 = 4.85（48 角形の弦で少し狭い）。⌀9.8 のピン（半径 4.9）は入らない。
    _T, info = A.align(target, index, "datum", start=np.eye(4), datums=_hole_datums(9.8), pad_radius=5, hole_loops=loops)
    for n in ("H1", "H2"):
        d = info["datums"][n]
        assert d["interference"] == pytest.approx(4.9 - 4.85 * np.cos(np.pi / 48), abs=0.02) and d["offset"] < 0.01
        assert d["clearance"] == 0
    # ⌀9.6（半径 4.8）なら縁の内側に収まる（① の径で測った隙間 0.2 より狭い、実際の隙間の中で）。
    _T, info = A.align(target, index, "datum", start=np.eye(4), datums=_hole_datums(9.6), pad_radius=5, hole_loops=loops)
    for n in ("H1", "H2"):
        d = info["datums"][n]
        assert d["interference"] < 1e-3 and 0 < d["clearance"] < 0.06


def test_a_datum_hole_missing_from_the_hole_list_falls_back_to_the_surface() -> None:
    # 穴の一覧に無い穴（縁が欠けて穴検知が穴にできなかった等）は、表面の点から探す方法で合わせる。
    pos, tris = _plate_with_holes([(30, 40), (80, 40)])
    index = A.SurfaceIndex(pos, tris)
    T_true = np.eye(4)
    T_true[:3, 3] = [0.7, 0.4, 0]
    target = A.TargetMesh(_moved(T_true, pos), tris, [[0, len(tris)]])
    datums = {"A": _pt(T_true, [55, 80, 0]), "H1": _hole(T_true, (30, 40), 10.0, 10.0), "H2": _hole(T_true, (80, 40), 10.0, 10.0)}
    T, info = A.align(target, index, "datum", start=np.eye(4), datums=datums, pad_radius=10, hole_loops=[])
    assert info["datums"]["H1"]["found"] and "matched_by" not in info["datums"]["H1"]
    assert np.allclose(T, T_true, atol=1e-3)


def test_hole_loop_segments_reads_the_hole_edges_of_viewer_data() -> None:
    from src.cad.mesh_data import b64
    from src.cad.reference import hole_loop_segments

    assert hole_loop_segments({}) is None
    seg = np.arange(5 * 2 * 3, dtype=np.float32).reshape(5, 2, 3)
    got = hole_loop_segments({"holes": {"positions": b64(seg, "f4"), "ranges": [[0, 3], [3, 2], [4, 9]]}})
    assert got is not None and len(got) == 2 and got[0].shape == (3, 2, 3) and np.allclose(got[1], seg[3:5])


_SLOT = {"shape": "roundedRectangle", "width": 16.0, "height": 10.0, "cornerRadius": 5.0}


def _jagged_scan(holes: list[tuple[tuple[float, float], dict]], spike: float = 0.5, seed: int = 0):
    """スキャンのような板（200×120、1 mm の格子を少し乱した点の Delaunay）に、縁がガタガタの穴（形は profile。縁に 0.05 の乱れと、
    内外へ ±spike のトゲが 25 本）がある形。三角形ごとに頂点を持つ頂点・三角形と、穴検知の穴の縁。"""
    from scipy.spatial import Delaunay

    from src.cad.mesh_data import b64
    from src.cad.profile_holes import profile_sdf
    from src.cad.reference import hole_loop_segments
    from src.cad.topology import find_boundary_holes

    rng = np.random.default_rng(seed)
    xx, yy = np.meshgrid(np.arange(0, 200.0001, 1.0), np.arange(0, 120.0001, 1.0))
    pts = np.stack([xx.ravel(), yy.ravel()], axis=1)
    inner = (pts > 0.5).all(axis=1) & (pts[:, 0] < 199.5) & (pts[:, 1] < 119.5)
    pts[inner] += rng.uniform(-0.25, 0.25, size=(int(inner.sum()), 2))
    for (cx, cy), prof in holes:
        pts = pts[profile_sdf(prof, pts - [cx, cy]) > 0.8]
    rims = []
    for (cx, cy), prof in holes:
        t = np.linspace(0, 2 * np.pi, 400, endpoint=False)
        r = np.full(len(t), 20.0)
        for _ in range(60):
            r = r - profile_sdf(prof, np.stack([r * np.cos(t), r * np.sin(t)], axis=1))
        noise = rng.normal(0, 0.05, len(t))
        k = rng.choice(len(t), 25, replace=False)
        noise[k] += rng.uniform(-spike, spike, 25)
        rims.append((cx, cy, t, r + noise))
        pts = np.concatenate([pts, np.stack([cx + (r + noise) * np.cos(t), cy + (r + noise) * np.sin(t)], axis=1)])
    tris = Delaunay(pts).simplices
    cen = pts[tris].mean(axis=1)
    keep = np.ones(len(tris), dtype=bool)
    for cx, cy, t, rr in rims:
        ang = np.arctan2(cen[:, 1] - cy, cen[:, 0] - cx) % (2 * np.pi)
        keep &= np.hypot(cen[:, 0] - cx, cen[:, 1] - cy) > np.interp(ang, np.append(t, 2 * np.pi), np.append(rr, rr[0]))
    tris = tris[keep]
    pos = np.concatenate([pts, np.zeros((len(pts), 1))], axis=1)
    p = pos[tris].reshape(-1, 3)
    idx = np.arange(len(p), dtype=np.int64).reshape(-1, 3)
    data = {
        "mesh": {"positions": b64(p.astype(np.float32), "f4"), "indices": b64(idx.astype(np.uint32), "u4"), "faceRanges": [[0, len(idx)]]},
        "faces": [{"id": 0}],
        "source": {"format": "STL"},
    }
    found = find_boundary_holes(data, 0.1) or {}
    data.update({k: v for k, v in found.items() if k in ("holeList", "holes")})
    return p, idx, hole_loop_segments(data), found


def test_spikes_on_a_scan_hole_edge_do_not_break_the_hole_loop() -> None:
    # トゲ（細い三角形）の両側の辺は先端の頂点を共有して許容差以内に並ぶ。以前は継ぎ目と同じく「つながった境目」として除き、
    # 長穴の縁が途切れて穴にならなかった（閉じない線）。
    _p, _idx, loops, found = _jagged_scan([((40.2, 60.0), {"shape": "circle", "diameter": 10.0}), ((160.2, 60.0), _SLOT)])
    assert loops is not None and len(loops) == 2
    assert found["holes"]["openChains"] == 0


def test_a_jagged_scan_hole_is_fitted_and_the_edge_coefficient_picks_tips_middle_or_deepest() -> None:
    # ガタガタの縁をそのまま使うと、内側へ出たトゲ 1 本でピンが止まる。縁に形を当てはめ（3σ でトゲを除く）、係数で縁の位置を選ぶ。
    p, idx, loops, _found = _jagged_scan([((40.2, 60.0), {"shape": "circle", "diameter": 10.0}), ((160.2, 60.0), _SLOT)])
    index = A.SurfaceIndex(p, idx)
    cpos = np.array([[0, 0, 0], [200, 0, 0], [200, 120, 0], [0, 120, 0]], float)
    target = A.TargetMesh(cpos, np.array([[0, 1, 2], [0, 2, 3]]), [[0, 2]])
    datums = {
        "H1": {"type": "hole", "center": [40, 60, 0], "axis": [0, 0, 1], "diameter": 10.0, "pin": 9.6},
        "H2": {"type": "hole", "center": [160, 60, 0], "axis": [0, 0, 1], "diameter": 10.0, "pin": 9.6, "profile": {**_SLOT, "xDirection": [1, 0, 0]}},
        "A": {"type": "point", "point": [100, 100, 0]},
    }
    got = {}
    for fit in (0.0, 0.5, 1.0):
        _T, info = A.align(target, index, "datum", start=np.eye(4), datums=datums, pad_radius=5, hole_loops=loops, hole_edge_fit=fit)
        assert "unused_datums" not in info
        got[fit] = info["datums"]
    h1 = got[0.5]["H1"]
    # 当てはめた円は穴の本来の径に合い、3σ でトゲの点を除いている。
    assert h1["fit_diameter"] == pytest.approx(10.0, abs=0.05)
    assert h1["edge_points"][0] < h1["edge_points"][1]
    # 先端 < 真ん中 < いちばん奥。
    assert got[0.0]["H1"]["nominal_diameter"] < h1["nominal_diameter"] < got[1.0]["H1"]["nominal_diameter"]
    assert h1["nominal_diameter"] == pytest.approx(h1["fit_diameter"], abs=1e-6)
    # 長穴は ① の形・大きさのまま中心と向きを当てはめる（向きはほぼ 0°）。真ん中なら隙間は (10 − 9.6) / 2。
    h2 = got[0.5]["H2"]
    assert h2["matched_by"] == "hole_edge" and abs(h2["angle_deg"]) < 0.5
    assert h2["clearance"] == pytest.approx(0.2, abs=1e-6) and h2["interference"] < 1e-3
    for fit in (0.0, 0.5, 1.0):
        assert got[fit]["H2"]["interference"] < 0.02
    assert got[0.0]["H2"]["clearance"] < h2["clearance"] < got[1.0]["H2"]["clearance"]
    # 使う点を全点にすると、トゲの先端まで入るので先端の穴はより小さくなる。
    _T, info = A.align(target, index, "datum", start=np.eye(4), datums=datums, pad_radius=5, hole_loops=loops, hole_edge_fit=0.0, hole_edge_sigma=0)
    assert info["datums"]["H1"]["nominal_diameter"] < got[0.0]["H1"]["nominal_diameter"] - 0.1
    assert info["datums"]["H1"]["edge_points"][0] == info["datums"]["H1"]["edge_points"][1]


def test_priority_keeps_datum_hole_1_seated_when_the_other_datums_pull_it() -> None:
    # 優先では穴 1 が必ず合う（ピンが縁に食い込まない）。以前は丸ピンが縁に当たったとき押し戻す向きだけを決め、縁に沿う向きを
    # 後の段（穴 2・当て面）が使って隙間の小さい穴の縁へずらすのを繰り返し、当て面 A・B は合っているのに穴 1 が赤になっていた。
    rng = np.random.default_rng(0)
    for _ in range(6):
        dy1, dx2, dy2 = rng.uniform(-0.5, 0.5), rng.uniform(-0.8, 0.8), rng.uniform(-0.8, 0.8)
        p, idx, loops = _fem_shell([(60, 80 + dy1), (340 + dx2, 80 + dy2)], nseg=32)
        p = p.copy()
        p[:, 2] += rng.uniform(-2, 2) * ((p[:, 0] - 200) / 200) * ((p[:, 1] - 150) / 150)
        index = A.SurfaceIndex(p, idx)
        T0 = np.eye(4)
        T0[:3, :3] = A.rotation(np.radians(rng.uniform(-1, 1, 3)))
        T0[:3, 3] = rng.uniform(-1.5, 1.5, 3)
        datums = _hole_datums(9.9)
        datums["B"] = {"type": "point", "point": [30, 30, 0.6]}
        datums["C"] = {"type": "point", "point": [370, 30, 0.6]}
        _T, info = A.align(_cad_plate_target(), index, "datum", start=T0, datums=datums, pad_radius=5, hole_loops=loops)
        assert info["datums"]["H1"]["interference"] < 1e-3, info["datums"]["H1"]
        assert info["iterations"] < A.ICP_ITERATIONS
        # 穴 2 は穴の間の距離のずれ（丸ピン 2 本では入らない分）より大きく食い込まない（回り過ぎない）。
        assert info["datums"]["H2"]["interference"] < abs(dx2) + 0.3
