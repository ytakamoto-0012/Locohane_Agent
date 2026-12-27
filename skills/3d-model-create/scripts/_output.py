"""メッシュの向き・大きさ・色を整えて書き出し、写真と比べる。"""

from __future__ import annotations

import cv2
import numpy as np

from _fit import Rig

_TILE = 560


def lay_straight(v: np.ndarray, rig: Rig) -> tuple[np.ndarray, np.ndarray]:
    """長い辺を x、上を z、底の真ん中を原点にする。(頂点, 元の座標 → 新しい座標の回転と移動の 3x4 行列)。"""
    hull = cv2.convexHull(v[:, :2].astype(np.float32))
    (cx, cy), (w, h), angle = cv2.minAreaRect(hull)
    a = np.radians(angle if w >= h else angle + 90)
    turn = np.array([[np.cos(a), np.sin(a), 0], [-np.sin(a), np.cos(a), 0], [0, 0, 1]])
    move = -turn @ np.array([cx, cy, v[:, 2].min()])
    out = v @ turn.T + move
    return out, np.c_[turn, move]


def simplify(v: np.ndarray, t: np.ndarray, count: int) -> tuple[np.ndarray, np.ndarray]:
    """形をほぼ変えずに三角形を減らす。閉じた面でなくなったら、減らす前のものを返す。"""
    if len(t) <= count:
        return v, t
    from vtkmodules.util.numpy_support import numpy_to_vtk, numpy_to_vtkIdTypeArray, vtk_to_numpy
    from vtkmodules.vtkCommonCore import vtkPoints
    from vtkmodules.vtkCommonDataModel import vtkCellArray, vtkPolyData
    from vtkmodules.vtkFiltersCore import vtkQuadricDecimation

    points, cells, mesh = vtkPoints(), vtkCellArray(), vtkPolyData()
    points.SetData(numpy_to_vtk(np.ascontiguousarray(v), 1))
    cells.SetData(3, numpy_to_vtkIdTypeArray(np.ascontiguousarray(t).ravel().astype(np.int64), 1))
    mesh.SetPoints(points)
    mesh.SetPolys(cells)
    less = vtkQuadricDecimation()
    less.SetInputData(mesh)
    less.SetTargetReduction(1 - count / len(t))
    less.VolumePreservationOn()
    less.Update()
    out = less.GetOutput()
    v2, t2 = vtk_to_numpy(out.GetPoints().GetData()).astype(float), vtk_to_numpy(out.GetPolys().GetConnectivityArray()).reshape(-1, 3).copy()
    return (v2, t2) if closed(t2) else (v, t)


def closed(t: np.ndarray) -> bool:
    """どの辺も、ちょうど 2 つの三角形が逆向きに使っているか（すき間の無い立体か）。"""
    e = np.vstack([t[:, [0, 1]], t[:, [1, 2]], t[:, [2, 0]]]).astype(np.int64)
    n = int(t.max()) + 1
    one, two = np.sort(e[:, 0] * n + e[:, 1]), np.sort(e[:, 1] * n + e[:, 0])
    return bool((one == two).all() and (np.diff(one) > 0).all())


def normals(v: np.ndarray, t: np.ndarray) -> np.ndarray:
    n = np.cross(v[t[:, 1]] - v[t[:, 0]], v[t[:, 2]] - v[t[:, 0]])
    return n / np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-12)


def paint(rig: Rig, v: np.ndarray, t: np.ndarray) -> tuple[np.ndarray, float]:
    """(三角形ごとの色 0〜255, どの写真にも写っていない面の割合)。v は rig の座標。"""
    mid, n = v[t].mean(1), normals(v, t)
    area = np.linalg.norm(np.cross(v[t[:, 1]] - v[t[:, 0]], v[t[:, 2]] - v[t[:, 0]]), axis=1)
    total, weight, seen = np.zeros((len(t), 3)), np.zeros(len(t)), np.zeros(len(t), bool)
    step = float(np.sqrt(area.mean()))
    for view, r, move, m in zip(rig.views, rig.r, rig.t, rig.masks):
        q = mid @ r.T + move
        side = m.shape[0]
        uv = q[:, :2] / q[:, 2:] * view.focal + side / 2
        k = max(2.0, 2.5 * step * view.focal / float(np.median(q[:, 2])))
        w = int(side / k) + 1
        cell = np.clip((uv / k).astype(int), 0, w - 1)
        cell = cell[:, 1] * w + cell[:, 0]
        near = np.full(w * w, np.inf)
        np.minimum.at(near, cell, q[:, 2])  # いちばん手前の面だけが見える
        eye = -r.T @ move
        ray = mid - eye
        face = -(ray * n).sum(1) / np.linalg.norm(ray, axis=1)
        inner = cv2.erode(m, np.ones((5, 5), np.uint8))
        a, b = np.clip(uv.astype(int), 0, side - 1).T
        front = (face > 0.1) & (q[:, 2] < near[cell] + 4 * step / np.maximum(face, 0.2))
        seen |= front
        s = front * (inner[b, a] > 0) * face**3
        total += view.image[b, a] * s[:, None]
        weight += s
    good = weight > 0.01
    color = np.where(good[:, None], total / np.maximum(weight, 1e-9)[:, None], 0)
    if good.any() and not good.all():  # 写っていない面は、いちばん近い面の色にする
        from scipy.spatial import cKDTree

        color[~good] = color[good][cKDTree(mid[good]).query(mid[~good], k=4)[1]].mean(1)
    elif not good.any():
        color[:] = 180
    return color.clip(0, 255), float(area[~seen].sum() / area.sum())


def write_stl(path, v: np.ndarray, t: np.ndarray, color: np.ndarray) -> None:
    """バイナリ STL。色は属性の 2 バイトに入れる（VisCAM / SolidView の形式。色を知らないソフトは無視する）。"""
    rows = np.zeros(len(t), np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("c", "<u2")]))
    rows["n"], rows["v"] = normals(v, t), v[t]
    five = np.round(color / 255 * 31).astype(np.uint16)
    rows["c"] = 0x8000 | five[:, 0] << 10 | five[:, 1] << 5 | five[:, 2]
    with open(path, "wb") as f:
        f.write(b"3d-model-create (mm)".ljust(80, b" ") + np.uint32(len(t)).tobytes() + rows.tobytes())


def read_stl(path) -> tuple[np.ndarray, np.ndarray]:
    """write_stl で書いたバイナリ STL の (三角形の頂点 n x 3 x 3, 色の 2 バイト)。"""
    data = open(path, "rb").read()
    kind = np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("c", "<u2")])
    if len(data) < 84 or len(data) != 84 + kind.itemsize * int(np.frombuffer(data, "<u4", 1, 80)[0]):
        raise ValueError(f"not a binary STL file: {path}")
    rows = np.frombuffer(data, kind, offset=84)
    return rows["v"].astype(float), rows["c"].copy()


def _outline(m: np.ndarray) -> list[np.ndarray]:
    return list(cv2.findContours(m, cv2.RETR_LIST, cv2.CHAIN_APPROX_NONE)[0])


def compare(rig: Rig, v: np.ndarray, t: np.ndarray, color: np.ndarray) -> tuple[list[float], list[np.ndarray]]:
    """写真ごとの (輪郭のずれの平均（物の大きさに対する %）, 写真に赤い輪郭を重ねたものとモデルの絵を並べた画像)。"""
    n = normals(v, t)
    gaps, pictures = [], []
    for view, r, move, m in zip(rig.views, rig.r, rig.t, rig.masks):
        side = m.shape[0]
        q = v @ r.T + move
        uv = (q[:, :2] / q[:, 2:] * view.focal + side / 2).round().astype(np.int32)
        eye = -r.T @ move
        front = np.flatnonzero(((eye - v[t[:, 0]]) * n).sum(1) > 0)
        front = front[np.argsort(-q[t[front], 2].mean(1))]  # 奥から順に塗る
        lit = 0.45 + 0.55 * np.clip((n[front] @ r.T) @ np.array([-0.35, -0.5, -0.79]), 0, 1)
        shade = np.clip(color[front] * 0.4 + 150 * 0.6, 0, 255) * lit[:, None]
        have, picture = np.zeros((side, side), np.uint8), np.full((side, side, 3), 245, np.uint8)
        for tri, c in zip(uv[t[front]], shade):
            cv2.fillConvexPoly(have, tri, 1)
            cv2.fillConvexPoly(picture, tri, c.tolist())
        want = _outline(m)
        ys, xs = np.nonzero(m)
        size = max(np.ptp(xs), np.ptp(ys))
        both = []
        for a, b in ((_outline(have), want), (want, _outline(have))):
            line = np.full((side, side), 255, np.uint8)
            cv2.drawContours(line, b, -1, 0, 1)
            far = cv2.distanceTransform(line, cv2.DIST_L2, 5)
            p = np.vstack(a)[:, 0]
            both.append(far[p[:, 1], p[:, 0]].mean())
        gaps.append(float(np.mean(both) / size * 100))
        photo = view.image.copy()
        cv2.drawContours(photo, _outline(have), -1, (255, 40, 40), 3)
        mid, half = np.array([xs.min() + xs.max(), ys.min() + ys.max()]) / 2, 0.6 * size
        corner = np.maximum(mid - half, 0).astype(int)
        end = np.minimum(mid + half, side).astype(int)
        tiles = [cv2.resize(p[corner[1] : end[1], corner[0] : end[0]], (_TILE, _TILE), interpolation=cv2.INTER_AREA) for p in (photo, picture)]
        cv2.putText(tiles[0], f"image {view.number}", (12, 34), cv2.FONT_HERSHEY_SIMPLEX, 1, (0, 0, 0), 5, cv2.LINE_AA)
        cv2.putText(tiles[0], f"image {view.number}", (12, 34), cv2.FONT_HERSHEY_SIMPLEX, 1, (255, 255, 255), 2, cv2.LINE_AA)
        pictures.append(np.hstack(tiles))
    return gaps, pictures


def unseen_side(rig: Rig) -> str | None:
    """写真の無い方向（真横から 1 周したとき、120 度以上あいている向き）。"""
    turn = sorted(float(np.degrees(np.arctan2(*(-r.T @ t - rig.center)[1::-1]))) % 360 for r, t in zip(rig.r, rig.t) if -r[2, 2] < 0.95)
    if len(turn) < 2:
        return "most sides"
    gap = max((turn[(i + 1) % len(turn)] - a) % 360 for i, a in enumerate(turn))
    return f"no photo within a range of {gap:.0f} degrees around the object" if gap > 150 else None
