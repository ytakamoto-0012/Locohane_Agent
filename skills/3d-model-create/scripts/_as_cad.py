"""写真から作ったメッシュを、CAD の立体（STEP）にする。

丸い棒のような物（ドライバー・びん・コマなど）は、輪郭線を 1 周させた回転体にする。面が少なく、CAD ソフトで直しやすい。
それ以外の形は、断面の輪郭を順につないだ立体にする。どちらにするかは、写真の輪郭との合い方で決める。
"""

from __future__ import annotations

import cv2
import numpy as np
from scipy.optimize import least_squares

import _solid
from _fit import Rig

_AROUND = 48  # 断面 1 枚の点の数
_SECTIONS = 40  # つなぐ断面の数の上限
_NODES = 60  # 回転体の半径を決める場所の数
_ROUND = 0.012  # 回転体とみなす、輪郭のずれの平均（物の大きさに対する比）


def _slices(v: np.ndarray, t: np.ndarray, axis: int, at: np.ndarray) -> list[tuple[np.ndarray, float] | None]:
    """軸に垂直な平面で切った、いちばん大きい輪郭と、切り口全体に占めるその割合。"""
    from vtkmodules.util.numpy_support import numpy_to_vtk, numpy_to_vtkIdTypeArray, vtk_to_numpy
    from vtkmodules.vtkCommonCore import vtkPoints
    from vtkmodules.vtkCommonDataModel import vtkCellArray, vtkPlane, vtkPolyData
    from vtkmodules.vtkFiltersCore import vtkCutter, vtkStripper

    points, cells, mesh = vtkPoints(), vtkCellArray(), vtkPolyData()
    points.SetData(numpy_to_vtk(np.ascontiguousarray(v), 1))
    cells.SetData(3, numpy_to_vtkIdTypeArray(np.ascontiguousarray(t).ravel().astype(np.int64), 1))
    mesh.SetPoints(points)
    mesh.SetPolys(cells)
    others = [k for k in range(3) if k != axis]
    out: list[tuple[np.ndarray, float] | None] = []
    for a in at:
        plane = vtkPlane()
        plane.SetNormal(np.eye(3)[axis])
        plane.SetOrigin(np.eye(3)[axis] * a)
        cut, chain = vtkCutter(), vtkStripper()
        cut.SetCutFunction(plane)
        cut.SetInputData(mesh)
        chain.SetInputConnection(cut.GetOutputPort())
        chain.JoinContiguousSegmentsOn()
        chain.SetMaximumLength(1_000_000)
        chain.Update()
        got = chain.GetOutput()
        if not got.GetNumberOfLines():
            out.append(None)
            continue
        p = vtk_to_numpy(got.GetPoints().GetData())[:, others].astype(float)
        ends, ids = vtk_to_numpy(got.GetLines().GetOffsetsArray()), vtk_to_numpy(got.GetLines().GetConnectivityArray())
        loops = [p[ids[i:j]] for i, j in zip(ends[:-1], ends[1:]) if j - i > 4]
        areas = [abs(cv2.contourArea(loop.astype(np.float32))) for loop in loops]
        out.append((loops[int(np.argmax(areas))], max(areas) / sum(areas)) if areas and max(areas) > 0 else None)
    return out


def _ring(loop: np.ndarray) -> np.ndarray:
    """輪郭を、同じ向き・ほぼ同じ始まりの、等間隔の点にする（隣の断面と点どうしがつながるように）。"""
    a = loop[:-1] if np.allclose(loop[0], loop[-1]) else loop
    if (a[:, 0] * np.roll(a[:, 1], -1) - a[:, 1] * np.roll(a[:, 0], -1)).sum() < 0:
        a = a[::-1]
    m = cv2.moments(a.astype(np.float32))
    middle = np.array([m["m10"], m["m01"]]) / m["m00"]
    b = np.vstack([a, a[:1]])
    d = np.r_[0, np.cumsum(np.linalg.norm(np.diff(b, axis=0), axis=1))]
    f = np.linspace(0, d[-1], 4 * _AROUND, endpoint=False)
    f = np.c_[np.interp(f, d, b[:, 0]), np.interp(f, d, b[:, 1])]
    e = f - middle
    right = np.flatnonzero(abs(np.arctan2(e[:, 1], e[:, 0])) < 0.1)
    start = right[np.argmax(e[right, 0])] if len(right) else int(np.argmax(e[:, 0]))
    return np.roll(f, -start, 0)[::4]


def by_sections(v: np.ndarray, t: np.ndarray):
    """断面をつないだ立体。1 つの輪郭で表せる向きのうち、いちばん取りこぼしの少ない向きに切る。"""
    import cadquery as cq

    size = float(np.ptp(v, 0).max())
    best = None
    for axis in range(3):
        low, high = v[:, axis].min(), v[:, axis].max()
        long = high - low
        at = np.r_[low + long * np.array([0.003, 0.01]), np.linspace(low + 0.02 * long, high - 0.02 * long, 120), high - long * np.array([0.01, 0.003])]
        cuts = _slices(v, t, axis, at)
        score = float(np.mean([c[1] if c else 0 for c in cuts])) + 0.05 * long / size
        if best is None or score > best[0]:
            best = score, axis, at, cuts
    _, axis, at, cuts = best
    ok = [i for i, c in enumerate(cuts) if c]
    at, rings = at[ok], np.array([_ring(cuts[i][0]) for i in ok])
    use = [0, len(at) - 1]
    while len(use) < _SECTIONS:  # まっすぐつなぐと形が崩れる所から、断面を足す
        between = np.array([[np.interp(at, at[use], rings[use, m, k]) for k in (0, 1)] for m in range(_AROUND)]).transpose(2, 0, 1)
        off = np.linalg.norm(between - rings, axis=2).max(1)
        if off.max() < 0.003 * size:
            break
        use = sorted([*use, int(off.argmax())])
    wires = []
    for i in use:
        p = np.zeros((_AROUND, 3))
        p[:, axis], p[:, [k for k in range(3) if k != axis]] = at[i], rings[i]
        wires.append(cq.Wire.assembleEdges([cq.Edge.makeSpline([cq.Vector(*q) for q in p], periodic=True)]))
    # なめらかな 1 枚の面でつなぐと、段のある所で波打ち、計算も長い。断面の間は 1 枚ずつの面にする。
    return cq.Solid.makeLoft(wires, True)


def _axis_of(v: np.ndarray, t: np.ndarray, first: int):
    """first の向きに近い回転軸を探す。(軸の座標系 3x3, 原点, 軸の上の位置, 半径, 両端)。"""
    x, origin = np.eye(3)[first], v.mean(0)
    turn = np.linspace(0, np.pi, 36, endpoint=False)
    turn = np.c_[np.cos(turn), np.sin(turn)]
    for _ in range(4):
        x = x / np.linalg.norm(x)
        z = np.cross(x, np.eye(3)[(first + 1) % 3])
        z /= np.linalg.norm(z)
        base = np.stack([x, np.cross(z, x), z])
        w = (v - origin) @ base.T
        low, high = w[:, 0].min(), w[:, 0].max()
        at = np.linspace(low + 0.004 * (high - low), high - 0.004 * (high - low), _NODES)
        middle, radius, pos = [], [], []
        for a, c in zip(at, _slices(w, t, 0, at)):
            if c is None:
                continue
            p = c[0] @ turn.T
            near, far = p.min(0), p.max(0)
            middle.append(np.linalg.lstsq(turn, (near + far) / 2, rcond=None)[0])
            radius.append(np.percentile(far - near, 20) / 2)  # 写真の少ない向きは太めに残るので、細い方を信じる
            pos.append(a)
        if len(pos) < 10:
            return None
        k = np.sqrt(radius)[:, None]
        line = np.linalg.lstsq(np.c_[np.ones(len(pos)), pos] * k, np.array(middle) * k, rcond=None)[0]
        origin, x = origin + np.r_[0, line[0]] @ base, np.r_[1, line[1]] @ base
    return base, origin, np.array(pos), np.array(radius), low, high


def by_turning(rig: Rig, v: np.ndarray, t: np.ndarray, place: np.ndarray, scale: float):
    """回転体。丸い物でなければ None。place・scale は、rig の座標から v の座標への変換（_output.lay_straight の値と倍率）。"""
    import cadquery as cq

    size = float(np.ptp(v, 0).max())
    looks = []
    for view, r, move, m in zip(rig.views, rig.r, rig.t, rig.masks):
        ys, xs = np.nonzero(m)
        looks.append((r, move, view.focal, m.shape[0], _solid._signed(m) / max(np.ptp(xs), np.ptp(ys))))

    def off(base, origin, pos, radius) -> list[np.ndarray]:
        """写真ごとの、回転体の左右の縁が輪郭からどれだけずれているか（内側が正）。軸の先から見た写真では、はみ出した分だけ。"""
        out = []
        for r, move, focal, side, signed in looks:
            eye = (place[:, :3] @ (-r.T @ move) + place[:, 3]) * scale
            on = origin + pos[:, None] * base[0]
            ray = on - eye
            ray /= np.linalg.norm(ray, axis=1, keepdims=True)
            across = np.cross(base[0], ray)
            slant = np.linalg.norm(across, axis=1, keepdims=True)
            edge = np.vstack([on + s * radius[:, None] * across / np.maximum(slant, 1e-6) for s in (-1, 1)])
            q = (edge / scale - place[:, 3]) @ place[:, :3] @ r.T + move
            e = _solid._sample(signed, q[:, :2] / q[:, 2:] * focal + side / 2)
            out.append(np.where(np.tile(slant[:, 0], 2) > 0.7, e, np.minimum(e, 0)))
        return out

    best = None
    for first in range(3):
        if (got := _axis_of(v, t, first)) is None:
            continue
        base, origin, pos, radius, low, high = got

        def shape(p):
            x = base[0] + p[2] * base[1] + p[3] * base[2]
            x = x / np.linalg.norm(x)
            z = np.cross(x, base[1])
            z /= np.linalg.norm(z)
            return np.stack([x, np.cross(z, x), z]), origin + size * (p[0] * base[1] + p[1] * base[2]), pos, np.maximum(radius + size * p[4:], 1e-3 * size)

        def misfit(p):
            e = np.concatenate(off(*shape(p)))
            return np.r_[np.arctan(e / 0.03) * 0.03 * 30 / np.sqrt(len(e)), 2 * np.diff(p[4:], 2), 0.3 * p]

        fit = least_squares(misfit, np.zeros(4 + len(pos)), max_nfev=12).x
        error = float(np.mean([abs(e).mean() for e in off(*shape(fit))]))
        if best is None or error < best[0]:
            best = error, shape(fit), low, high
    if best is None or best[0] > _ROUND:
        return None
    _, (base, origin, pos, radius), low, high = best
    line = np.vstack([[low, 0], np.c_[pos, radius], [high, 0]]).astype(np.float32)
    line = cv2.approxPolyDP(line.reshape(-1, 1, 2), 0.0015 * size, False)[:, 0].astype(float)
    plane = cq.Plane(origin=cq.Vector(*origin), xDir=cq.Vector(*base[0]), normal=cq.Vector(*base[2]))
    return cq.Workplane(plane).polyline([tuple(p) for p in line]).close().revolve(360, (0, 0, 0), (1, 0, 0)).val()


def triangles(shape, size: float) -> tuple[np.ndarray, np.ndarray]:
    p, t = shape.tessellate(0.001 * size, 0.15)
    return np.array([q.toTuple() for q in p]), np.array(t)
