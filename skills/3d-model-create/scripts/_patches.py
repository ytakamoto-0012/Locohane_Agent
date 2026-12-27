"""自由な形のメッシュを、面パッチを張り合わせた CAD の立体にする。

1. メッシュを、細かさのそろったものに作り直す（remesh・calm）。
2. 曲率を計算し、曲率の山（折れ目・稜線・谷線）を境界にして領域に分ける（curvature・by_ridges）。
3. 1 枚では表せない領域と、面を張ってみてずれた領域だけを、大きさに上限のあるパッチに分ける（segment・split）。
4. 領域を四辺形に分け、格子の点を通る 3 次のスプライン面を張る（quads・surface）。隣どうしは同じ点の列を通るので、隙間ができない。
"""

from __future__ import annotations

import numpy as np
from scipy.interpolate import BSpline, make_interp_spline
from scipy.ndimage import gaussian_filter, label
from scipy.sparse import coo_matrix, csr_matrix, diags
from scipy.sparse.csgraph import connected_components, dijkstra
from scipy.sparse.linalg import splu
from scipy.spatial import cKDTree

_CELLS = 110  # 作り直すメッシュの細かさ（物の長さを割る数）
_SMOOTH = 0.012  # 曲率をならす半径（以下、長さはどれも物の大きさに対する比）
_EDGE = 14.0  # 境界とみなす曲率の下限（物の大きさ÷曲率半径）。これより緩い起伏は 1 枚の面に含める
_RIDGE = 0.35  # 曲率の山が、谷よりこれだけ（log で）高ければ境界として残す
_SMALL = 0.004  # これより小さい領域（表面積の比）は隣に入れる
_PATCH = 0.5  # パッチの大きさの上限（平らな領域には無い）
_BEND = 0.35  # 1 枚の中の法線のばらつきの上限（1 - 平均した法線の長さ）
_FLAT = 0.003  # 平らとみなす、平面からのずれ
_OFF = 0.007  # 張った面がメッシュから離れてよい距離
_FOLD = 0.004  # 張った面が裏返って折れ重なった所の割合の上限
_ROUNDS = 3  # 分け直して張る回数
_GRID = 9  # 四辺形 1 枚の、一辺の点の数
_EVEN = 10  # 四辺形の中の点の間隔をそろえる回数
_FINE = np.linspace(0, _GRID - 1, 3 * (_GRID - 1) + 1)


def _sides(t: np.ndarray) -> np.ndarray:
    return np.concatenate([t[:, [0, 1]], t[:, [1, 2]], t[:, [2, 0]]])


def _parts(pairs: np.ndarray, count: int) -> np.ndarray:
    """つながっているものどうしに同じ番号を付ける。"""
    return connected_components(coo_matrix((np.ones(len(pairs)), (pairs[:, 0], pairs[:, 1])), shape=(count, count)), directed=False)[1]


def remesh(v: np.ndarray, t: np.ndarray, cells: int = _CELLS, fine: int = 3) -> tuple[np.ndarray, np.ndarray]:
    """細かさのそろったメッシュに作り直す。間引いたメッシュの平らな所の細長い三角形は、曲率の計算も面の張り付けも乱すため。"""
    from skimage.measure import marching_cubes
    from vtkmodules.util.numpy_support import numpy_to_vtk, numpy_to_vtkIdTypeArray, vtk_to_numpy
    from vtkmodules.vtkCommonCore import vtkPoints
    from vtkmodules.vtkCommonDataModel import vtkCellArray, vtkPolyData
    from vtkmodules.vtkImagingStencil import vtkImageStencilToImage, vtkPolyDataToImageStencil

    points, faces, mesh = vtkPoints(), vtkCellArray(), vtkPolyData()
    points.SetData(numpy_to_vtk(np.ascontiguousarray(v, float), 1))
    faces.SetData(3, numpy_to_vtkIdTypeArray(np.ascontiguousarray(t).ravel().astype(np.int64), 1))
    mesh.SetPoints(points)
    mesh.SetPolys(faces)
    step = float(np.ptp(v, 0).max()) / cells
    low, n = v.min(0) - 3 * step, np.ceil(np.ptp(v, 0) / step).astype(int) + 6
    count, small = n * fine, step / fine
    stencil, image = vtkPolyDataToImageStencil(), vtkImageStencilToImage()
    stencil.SetInputData(mesh)
    stencil.SetOutputSpacing(small, small, small)
    stencil.SetOutputOrigin(*(low + small / 2))
    stencil.SetOutputWholeExtent(0, count[0] - 1, 0, count[1] - 1, 0, count[2] - 1)
    stencil.SetTolerance(0)
    image.SetInputConnection(stencil.GetOutputPort())
    image.SetInsideValue(1)
    image.SetOutsideValue(0)
    image.SetOutputScalarTypeToUnsignedChar()
    image.Update()
    inside = vtk_to_numpy(image.GetOutput().GetPointData().GetScalars()).reshape(count[::-1]).transpose(2, 1, 0).astype(np.float32)
    share = gaussian_filter(inside.reshape(n[0], fine, n[1], fine, n[2], fine).mean((1, 3, 5)), 0.6)
    lumps, k = label(share > 0.5)
    if k > 1:  # いちばん大きい塊だけにする
        share[(lumps > 0) & (lumps != np.bincount(lumps.ravel())[1:].argmax() + 1)] = 0
    p, f, _, _ = marching_cubes(share, 0.5)
    p = low + (p + 0.5) * step
    a, b, c = (p[f[:, i]] for i in range(3))
    if (np.cross(a, b) * c).sum() < 0:
        f = f[:, ::-1]
    part = _parts(f, len(p))  # 中の空洞は埋める
    f = f[part[f[:, 0]] == np.bincount(part).argmax()]
    used, f = np.unique(f, return_inverse=True)
    return p[used], f.reshape(-1, 3)


def calm(v: np.ndarray, t: np.ndarray, rounds: int = 12) -> np.ndarray:
    """写真のメッシュの細かいでこぼこをならす（縮まない Taubin の方法）。"""
    e = _sides(t)
    near = csr_matrix((np.ones(len(e)), (e[:, 0], e[:, 1])), shape=(len(v),) * 2)
    near = ((near + near.T) > 0).astype(float)
    near = diags(1 / np.asarray(near.sum(1)).ravel()) @ near
    for _ in range(rounds):
        for k in (0.5, -0.53):
            v = v + k * (near @ v - v)
    return v


class Mesh:
    """閉じたメッシュと、三角形どうしのつながり。"""

    def __init__(self, v: np.ndarray, t: np.ndarray):
        a, b, c = (v[t[:, i]] for i in range(3))
        n = np.cross(b - a, c - a)
        length = np.linalg.norm(n, axis=1)
        self.v, self.t, self.area, self.middle = v, t, length / 2, (a + b + c) / 3
        self.normal, self.size = n / np.maximum(length, 1e-12)[:, None], float(np.ptp(v, 0).max())
        e, f = np.sort(_sides(t), 1), np.tile(np.arange(len(t)), 3)
        o = np.lexsort((e[:, 1], e[:, 0]))
        e, f = e[o], f[o]
        if len(e) % 2 or (e[::2] != e[1::2]).any():
            raise ValueError("the mesh is not closed")
        self.edge, self.pair = e[::2], np.c_[f[::2], f[1::2]]
        self.edge_length = np.linalg.norm(v[self.edge[:, 0]] - v[self.edge[:, 1]], axis=1)
        d = np.linalg.norm(self.middle[self.pair[:, 0]] - self.middle[self.pair[:, 1]], axis=1) + 1e-9
        i, j = self.pair.T
        self.graph = csr_matrix((np.r_[d, d], (np.r_[i, j], np.r_[j, i])), shape=(len(t),) * 2)
        self._tree = cKDTree(self.middle)

    def around(self, ids: np.ndarray, rings: int = 2) -> np.ndarray:
        """三角形 ids と、その周り。"""
        on = np.zeros(len(self.t))
        on[ids] = 1
        for _ in range(rings):
            on = on + self.graph @ on
        return np.flatnonzero(on)

    def nearest(self, p: np.ndarray, among: np.ndarray | None = None) -> tuple[np.ndarray, np.ndarray]:
        """いちばん近い、メッシュの面の上の点と、その三角形。among があれば、その三角形の中だけから探す（薄い所で裏側へ飛ばないように）。"""
        from trimesh.triangles import closest_point

        k = min(24, len(self.t) if among is None else len(among))
        f = self._tree.query(p, k)[1] if among is None else among[cKDTree(self.middle[among]).query(p, k)[1]]
        q = closest_point(self.v[self.t[f.ravel()]], np.repeat(p, k, 0)).reshape(len(p), k, 3)
        row, best = np.arange(len(p)), ((q - p[:, None]) ** 2).sum(2).argmin(1)
        return q[row, best], f[row, best]


def curvature(m: Mesh, radius: float = _SMOOTH) -> np.ndarray:
    """三角形ごとの、最大の曲率 × 物の大きさ。周りの法線の変わり方から求める。"""
    reach = radius * m.size
    near = m._tree.query_ball_point(m.middle, 2 * reach)
    count = len(near)
    i, j = np.repeat(np.arange(count), [len(x) for x in near]), np.concatenate(near).astype(int)
    ok = (m.normal[i] * m.normal[j]).sum(1) > -0.3  # 薄い所の裏側は見ない
    i, j = i[ok], j[ok]
    w = np.exp(-((m.middle[i] - m.middle[j]) ** 2).sum(1) / (2 * (reach / 1.5) ** 2)) * m.area[j]
    n = csr_matrix((w, (i, j)), shape=(count, count)) @ m.normal
    n /= np.linalg.norm(n, axis=1, keepdims=True) + 1e-12
    x = np.cross(n, np.eye(3)[np.argmin(abs(n), 1)])
    x /= np.linalg.norm(x, axis=1, keepdims=True)
    y = np.cross(n, x)
    move, turn = m.middle[j] - m.middle[i], n[j] - n[i]
    p, q = (np.c_[(d * x[i]).sum(1), (d * y[i]).sum(1)] for d in (move, turn))

    def total(a, b):
        return np.array([[np.bincount(i, w * a[:, r] * b[:, c], count) for c in (0, 1)] for r in (0, 1)]).transpose(2, 0, 1)

    left = total(p, p)
    left += (np.trace(left, axis1=1, axis2=2)[:, None, None] * 1e-3 + 1e-12 * reach**2) * np.eye(2)
    shape = np.linalg.solve(left, total(p, q))
    return abs(np.linalg.eigvalsh((shape + shape.transpose(0, 2, 1)) / 2)).max(1) * m.size


def by_ridges(m: Mesh, k: np.ndarray) -> np.ndarray:
    """曲率の低い所から水を張り、曲率の山で領域を分ける。低い山は境界にしない。"""
    high, least = np.log1p(k), np.log1p(_EDGE)
    lab, parent, low = np.full(len(high), -1), [], []

    def root(a: int) -> int:
        while parent[a] != a:
            parent[a] = a = parent[parent[a]]
        return a

    start, to = m.graph.indptr, m.graph.indices
    for f in np.argsort(high):
        near = sorted({root(lab[g]) for g in to[start[f] : start[f + 1]] if lab[g] >= 0}, key=lambda a: low[a])
        if not near:
            lab[f] = len(parent)
            parent.append(len(parent))
            low.append(high[f])
            continue
        lab[f] = near[0]
        for a in near[1:]:
            if high[f] < least or high[f] - low[a] < _RIDGE:
                parent[a] = near[0]
    return np.array([root(a) for a in lab])


def _islands(m: Mesh, lab: np.ndarray) -> np.ndarray:
    """離れた島を別の領域にする。"""
    return _parts(m.pair[lab[m.pair[:, 0]] == lab[m.pair[:, 1]]], len(lab))


def _beside(m: Mesh, lab: np.ndarray, x: int) -> np.ndarray:
    """領域 x と接する長さ（領域ごと）。"""
    q = lab[m.pair]
    e = (q[:, 0] != q[:, 1]) & (q == x).any(1)
    return np.bincount(np.where(q[e, 0] == x, q[e, 1], q[e, 0]), m.edge_length[e])


def _absorb(m: Mesh, lab: np.ndarray) -> np.ndarray:
    """小さい領域を、いちばん長く接する隣へ入れる。"""
    while True:
        lab = np.unique(lab, return_inverse=True)[1]
        area = np.bincount(lab, m.area)
        if len(area) < 3 or area.min() >= _SMALL * m.area.sum():
            return lab
        x = int(area.argmin())
        lab[lab == x] = _beside(m, lab, x).argmax()


def _tidy(m: Mesh, lab: np.ndarray, rounds: int = 6) -> np.ndarray:
    """ギザギザの境界を、周りの多数決でならす。"""
    near, count = m.graph.copy(), lab.max() + 1
    near.data = 1 / near.data
    for _ in range(rounds):
        one = csr_matrix((m.area, (np.arange(len(lab)), lab)), shape=(len(lab), count))
        votes = one
        for _ in range(3):
            votes = near @ votes
            votes = diags(1 / np.maximum(np.asarray(votes.sum(1)).ravel(), 1e-12)) @ votes
        lab = np.asarray((votes + one * 1e-9).argmax(1)).ravel()
    return _islands(m, lab)


def _is_disk(m: Mesh, ids: np.ndarray) -> bool:
    """穴の無い 1 枚の円板か（1 本の輪で囲まれ、自分自身と 1 点で触れていない）。"""
    t = m.t[ids]
    e, n = np.unique(np.sort(_sides(t), 1), axis=0, return_counts=True)
    rim = e[n == 1]
    if not len(rim):
        return False
    k, inv = np.unique(rim, return_inverse=True)
    inv = inv.reshape(-1, 2)
    if (np.bincount(inv.ravel()) != 2).any() or _parts(inv, len(k)).max():
        return False
    return len(np.unique(t)) - len(e) + len(t) == 1


def _too_big(m: Mesh, ids: np.ndarray, limit: float) -> bool:
    if len(ids) < 4:
        return False
    w, n = m.area[ids], m.normal[ids]
    mean = np.linalg.norm((n * w[:, None]).sum(0)) / w.sum()
    x = m.middle[ids] - np.average(m.middle[ids], axis=0, weights=w)
    y = x @ np.linalg.svd(x * np.sqrt(w)[:, None], full_matrices=False)[2].T
    if mean > 0.97 and np.sqrt(np.average(y[:, 2] ** 2, weights=w)) < _FLAT * m.size:
        return False  # 平らな所は、大きくても 1 枚でよい
    return np.ptp(y, 0).max() > limit * m.size or 1 - mean > _BEND


def _halve(m: Mesh, ids: np.ndarray) -> list[np.ndarray]:
    """領域を、いちばん離れた 2 点のどちらに近いかで 2 つに分け、つながった塊ごとに返す。"""
    g = m.graph[ids][:, ids]
    from_a = dijkstra(g, indices=int(dijkstra(g, indices=0).argmax()))
    side = dijkstra(g, indices=int(from_a.argmax())) < from_a
    out = []
    for q in (ids[side], ids[~side]):
        part = connected_components(m.graph[q][:, q], directed=False)[1]
        out += [q[part == x] for x in range(part.max() + 1)]
    return out


def split(m: Mesh, todo: list[np.ndarray], limit: float) -> list[np.ndarray]:
    """どれも円板で、上限より小さくなるまで分ける。"""
    done, todo = [], list(todo)
    while todo:
        ids = todo.pop()
        if len(ids) > 1 and (not _is_disk(m, ids) or _too_big(m, ids, limit)):
            todo += _halve(m, ids)
        else:
            done.append(ids)
    return done


def _merge(m: Mesh, lab: np.ndarray) -> np.ndarray:
    """小さいパッチを、合わせても 1 枚で表せる隣へ入れる。"""
    stuck: list[int] = []
    while True:
        area = np.bincount(lab, m.area)
        area[area == 0] = np.inf
        area[stuck] = np.inf
        x = int(area.argmin())
        if area[x] >= _SMALL * m.area.sum():
            return np.unique(lab, return_inverse=True)[1]
        near = _beside(m, lab, x)
        for y in np.argsort(-near)[: (near > 0).sum()]:
            both = np.flatnonzero((lab == x) | (lab == y))
            if _is_disk(m, both) and not _too_big(m, both, 1.3 * _PATCH):
                lab[lab == x] = y
                break
        else:
            stuck.append(x)


def segment(m: Mesh) -> np.ndarray:
    """三角形ごとのパッチの番号。"""
    lab = _absorb(m, _islands(m, by_ridges(m, curvature(m))))
    lab = _absorb(m, _tidy(m, lab))
    for x, ids in enumerate(split(m, [np.flatnonzero(lab == x) for x in range(lab.max() + 1)], _PATCH)):
        lab[ids] = x
    return _merge(m, lab)


def _arcs(m: Mesh, lab: np.ndarray) -> list[tuple[tuple[int, int], list[int]]]:
    """パッチの境界を、3 枚以上が接する点で区切った頂点の列にする。(接する 2 枚, 頂点の列)。"""
    q = lab[m.pair]
    e = q[:, 0] != q[:, 1]
    ends, both = m.edge[e].tolist(), [tuple(x) for x in np.sort(q[e], 1).tolist()]
    at: dict[int, list[int]] = {}
    for i, (a, b) in enumerate(ends):
        at.setdefault(a, []).append(i)
        at.setdefault(b, []).append(i)
    node = {a for a, x in at.items() if len(x) != 2 or both[x[0]] != both[x[1]]}
    used = [False] * len(ends)

    def walk(a: int, i: int) -> list[int]:
        line = [a]
        while True:
            used[i] = True
            a = ends[i][1] if ends[i][0] == a else ends[i][0]
            line.append(a)
            if a in node or a == line[0]:
                return line
            i = next(x for x in at[a] if x != i)

    out = [(both[i], walk(a, i)) for a in sorted(node) for i in at[a] if not used[i]]
    for i in range(len(ends)):
        if not used[i]:  # 2 枚だけが接する輪は、2 本に切る
            line = walk(ends[i][0], i)
            out += [(both[i], line[: len(line) // 2 + 1]), (both[i], line[len(line) // 2 :])]
    while True:  # どのパッチも 3 辺以上にする
        sides = np.bincount(np.array([k for k, _ in out]).ravel(), minlength=lab.max() + 1)
        few = set(np.flatnonzero(sides < 3).tolist())
        if not few:
            return out
        k, line = out.pop(max((i for i, (k, _) in enumerate(out) if few & set(k)), key=lambda i: len(out[i][1])))
        if len(line) < 3:
            raise ValueError("a patch is too small")
        out += [(k, line[: len(line) // 2 + 1]), (k, line[len(line) // 2 :])]


def _smooth_arcs(m: Mesh, arcs: list, rounds: int = 10) -> list[np.ndarray]:
    """境界の、三角形の辺によるギザギザをならす（面の上に戻しながら）。"""
    ids = np.unique(np.concatenate([line for _, line in arcs]))
    lines = [np.searchsorted(ids, line) for _, line in arcs]
    a, b = np.concatenate([x[:-1] for x in lines]), np.concatenate([x[1:] for x in lines])
    near = csr_matrix((np.ones(2 * len(a)), (np.r_[a, b], np.r_[b, a])), shape=(len(ids),) * 2)
    near = diags(1 / np.asarray(near.sum(1)).ravel()) @ near
    p = m.v[ids].copy()
    for i in range(rounds):
        p += 0.5 * (near @ p - p)
        if i % 6 == 5:
            p = m.nearest(p)[0]
    return [p[x] for x in lines]


def _ring(m: Mesh, ids: np.ndarray, mine: list) -> list:
    """パッチの辺を、面の向きに沿った順に並べる。"""
    ahead, by = {tuple(x) for x in _sides(m.t[ids]).tolist()}, {}
    for line, p in mine:
        if (line[0], line[1]) not in ahead:
            line, p = line[::-1], p[::-1]
        by[line[0]] = line, p
    out = [next(iter(by.values()))]
    while len(out) < len(by):
        out.append(by[out[-1][0][-1]])
    return out


def _circle(a) -> np.ndarray:
    return np.stack([np.cos(a), np.sin(a)], -1)


def _look(z: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """格子の点を通る面の上の、細かく取った点と法線。"""
    knots, c = _poles(z)
    b = BSpline.design_matrix(_FINE, knots, 3).toarray()
    p = np.einsum("ai,ijk,bj->abk", b, c, b)
    n = np.cross(np.gradient(p, axis=0), np.gradient(p, axis=1))
    return p.reshape(-1, 3), (n / (np.linalg.norm(n, axis=2, keepdims=True) + 1e-15)).reshape(-1, 3)


def _folded(m: Mesh, z: np.ndarray, near_by: np.ndarray) -> float:
    """面が裏返っている所の割合。"""
    p, n = _look(z)
    same = (n * m.normal[near_by[cKDTree(m.middle[near_by]).query(p)[1]]]).sum(1)
    return float((same * np.sign(same.sum() or 1) < -0.2).mean())


def quads(m: Mesh, ids: np.ndarray, sides: list) -> list[np.ndarray]:
    """1 つのパッチを、辺の数だけの四辺形に分け、それぞれの格子の点を返す。sides は (頂点の列, ならした点) を一周分。"""
    g, count, near_by = _GRID, len(sides), m.around(ids)
    used, t = np.unique(m.t[ids], return_inverse=True)
    t, v = t.reshape(-1, 3), m.v[used]
    length = np.array([np.linalg.norm(np.diff(p, axis=0), axis=1).sum() for _, p in sides])
    length = np.maximum(length, 0.4 * length.mean())
    corner = np.r_[0, np.cumsum(length)] / length.sum() * 2 * np.pi
    flat, move, fixed, rims = np.zeros((len(v), 2)), np.zeros((len(v), 3)), np.zeros(len(v), bool), []
    for i, (line, p) in enumerate(sides):
        d = np.r_[0, np.cumsum(np.linalg.norm(np.diff(p, axis=0), axis=1))]
        x = np.linspace(0, d[-1], 2 * g - 1)
        rims.append(np.stack([np.interp(x, d, p[:, k]) for k in range(3)], 1))
        j = np.searchsorted(used, line)
        flat[j], move[j], fixed[j] = _circle(corner[i] + d / max(d[-1], 1e-12) * (corner[i + 1] - corner[i])), p - v[j], True
    # 円板への調和写像。重みが正なので裏返らない。境界をならした分の動きも、中へなだらかに伝える。
    e = _sides(t)
    w = 1 / np.maximum(np.linalg.norm(v[e[:, 0]] - v[e[:, 1]], axis=1), 1e-9)
    near = coo_matrix((np.r_[w, w], (np.r_[e[:, 0], e[:, 1]], np.r_[e[:, 1], e[:, 0]])), shape=(len(v),) * 2).tocsr()
    if not fixed.all():
        free = ~fixed
        a = (diags(np.asarray(near.sum(1)).ravel()) - near).tocsr()[free]
        got = splu(a[:, free].tocsc()).solve(-(a[:, fixed] @ np.c_[flat, move][fixed]))
        flat[free], move[free] = got[:, :2], got[:, 2:]
    v = v + move
    tri = flat[t]
    p, q = tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]
    det = p[:, 0] * q[:, 1] - p[:, 1] * q[:, 0]
    det = np.where(abs(det) < 1e-14, 1e-14, det)
    middle = cKDTree(tri.mean(1))

    def lift(u: np.ndarray) -> np.ndarray:
        """円板の上の点を、メッシュの面の上の点にする。"""
        f = middle.query(u, min(40, len(t)))[1].reshape(len(u), -1)
        r = u[:, None] - tri[f, 0]
        a = (r[..., 0] * q[f, 1] - r[..., 1] * q[f, 0]) / det[f]
        b = (p[f, 0] * r[..., 1] - p[f, 1] * r[..., 0]) / det[f]
        k = np.stack([1 - a - b, a, b], -1)
        row, best = np.arange(len(u)), k.min(2).argmax(1)
        k = np.clip(k[row, best], 0, None)
        return m.nearest((v[t[f[row, best]]] * (k / k.sum(1, keepdims=True))[..., None]).sum(1), near_by)[0]

    x = np.linspace(0, 1, g)
    half = (corner[:-1] + corner[1:]) / 2
    spokes = [lift(x[:, None] * _circle(h)) for h in half]
    for spoke, rim in zip(spokes, rims):
        spoke[0], spoke[-1] = spokes[0][0], rim[g - 1]
    out = []
    for i in range(count):  # 角は、真ん中・辺 i の中点・辺 i と次の辺の間の角・次の辺の中点
        j = (i + 1) % count
        after = half[j] + (2 * np.pi if j == 0 else 0)
        a, b = x[:, None] * _circle(half[i]), x[:, None] * _circle(after)
        c, d = _circle(half[i] + x * (corner[i + 1] - half[i])), _circle(after - x * (after - corner[i + 1]))
        r, s = x[:, None, None], x[None, :, None]
        inside = (1 - s) * a[:, None] + s * d[:, None] + (1 - r) * b[None] + r * c[None] - (r * (1 - s) * a[-1] + (1 - r) * s * b[-1] + r * s * c[-1])
        mapped = lift(inside.reshape(-1, 2)).reshape(g, g, 3)
        mapped[:, 0], mapped[0], mapped[-1], mapped[:, -1] = spokes[i], spokes[j], rims[i][g - 1 :], rims[j][:g][::-1]
        z = mapped.copy()  # 4 辺からなめらかに決めた点から始めたもの。写像した点が乱れる所では、こちらの方がよい
        z[1:-1, 1:-1] = ((1 - r) * z[:1] + r * z[-1:] + (1 - s) * z[:, :1] + s * z[:, -1:])[1:-1, 1:-1]
        z[1:-1, 1:-1] -= ((1 - r) * ((1 - s) * z[0, 0] + s * z[0, -1]) + r * ((1 - s) * z[-1, 0] + s * z[-1, -1]))[1:-1, 1:-1]
        z[1:-1, 1:-1] = m.nearest(z[1:-1, 1:-1].reshape(-1, 3), near_by)[0].reshape(g - 2, g - 2, 3)
        tries = []
        for z in (mapped, z):
            for n in range(_EVEN + 1):  # 点の間隔をそろえていく。そろえすぎると、へこんだ角ではみ出して折れ重なる
                if n:
                    mean = (z[:-2, 1:-1] + z[2:, 1:-1] + z[1:-1, :-2] + z[1:-1, 2:]) / 4
                    z = z.copy()
                    z[1:-1, 1:-1] = m.nearest((z[1:-1, 1:-1] + 0.6 * (mean - z[1:-1, 1:-1])).reshape(-1, 3), near_by)[0].reshape(mean.shape)
                if n % 5 == 0:
                    tries.append(z)
        fold = [_folded(m, z, near_by) for z in tries]
        out.append(tries[min(range(len(tries)), key=lambda n: (max(fold[n] - 0.002, 0), -n if n < 3 else n))])
    return out


def _poles(z: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """格子の点を通る 3 次のスプライン面の (節点, 制御点)。端の曲線は端の点だけで決まるので、隣の面とぴったり合う。"""
    at = np.arange(len(z), dtype=float)
    along = make_interp_spline(at, z, 3)
    return along.t, make_interp_spline(at, along.c.transpose(1, 0, 2), 3).c.transpose(1, 0, 2)


def surface(z: np.ndarray):
    from OCP.Geom import Geom_BSplineSurface
    from OCP.gp import gp_Pnt
    from OCP.TColgp import TColgp_Array2OfPnt
    from OCP.TColStd import TColStd_Array1OfInteger, TColStd_Array1OfReal

    knots, c = _poles(z)
    at, times = np.unique(knots, return_counts=True)
    poles, ks, ns = TColgp_Array2OfPnt(1, len(z), 1, len(z)), TColStd_Array1OfReal(1, len(at)), TColStd_Array1OfInteger(1, len(at))
    for i, row in enumerate(c.tolist(), 1):
        for j, p in enumerate(row, 1):
            poles.SetValue(i, j, gp_Pnt(*p))
    for i, (k, n) in enumerate(zip(at.tolist(), times.tolist()), 1):
        ks.SetValue(i, k)
        ns.SetValue(i, n)
    return Geom_BSplineSurface(poles, ks, ks, ns, ns, 3, 3)


def fit(m: Mesh, lab: np.ndarray) -> tuple[list[list[np.ndarray]], np.ndarray, np.ndarray]:
    """(パッチごとの格子, メッシュとのずれ, 折れ重なった割合)。"""
    arcs, sides = _arcs(m, lab), {}
    for (both, line), p in zip(arcs, _smooth_arcs(m, arcs)):
        for x in both:
            sides.setdefault(x, []).append((line, p))
    grids, points, normals, who = [], [], [], []
    for x in range(lab.max() + 1):
        ids = np.flatnonzero(lab == x)
        grids.append(quads(m, ids, _ring(m, ids, sides[x])))
        for z in grids[-1]:
            p, n = _look(z)
            points.append(p)
            normals.append(n)
            who.append(np.full(len(p), x))
    points, normals, who = map(np.concatenate, (points, normals, who))
    off, (on, f) = np.zeros(len(grids)), m.nearest(points)
    np.maximum.at(off, who, np.linalg.norm(on - points, axis=1))
    near = cKDTree(points).query(m.v, 6)[1]
    own = np.zeros(len(m.v), int)
    own[m.t.ravel()] = np.repeat(lab, 3)
    np.maximum.at(off, own, abs(((m.v[:, None] - points[near]) * normals[near]).sum(2)).min(1))  # メッシュの方から見た、面までの距離
    same = (normals * m.normal[f]).sum(1)
    same = np.where(np.bincount(who, same)[who] < 0, -same, same)
    return grids, off / m.size, np.bincount(who, same < -0.2) / np.bincount(who)


def solid(v: np.ndarray, t: np.ndarray):
    """(CAD の立体, 面の数)。張れなければ ValueError。"""
    import cadquery as cq
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace, BRepBuilderAPI_Sewing

    v, t = remesh(v, t)
    m = Mesh(calm(v, t), t)
    lab, best = segment(m), None
    for _ in range(_ROUNDS):
        grids, off, fold = fit(m, lab)
        bad = np.flatnonzero((off > _OFF) | (fold > _FOLD))
        score = float(np.maximum(off / _OFF - 1, 0).sum() + np.maximum(fold / _FOLD - 1, 0).sum())
        if best is None or score < best[0]:
            best = score, grids
        if not len(bad):
            break
        for x in bad:  # 合わなかったパッチだけを、小さく分ける
            ids = np.flatnonzero(lab == x)
            if len(ids) >= 40:
                for q in split(m, _halve(m, ids), np.inf):
                    lab[q] = lab.max() + 1
        lab = np.unique(lab, return_inverse=True)[1]
    sew = BRepBuilderAPI_Sewing(1e-4 * m.size)
    for z in (z for g in best[1] for z in g):
        sew.Add(BRepBuilderAPI_MakeFace(surface(z), 1e-6).Face())
    sew.Perform()
    shell = cq.Shape.cast(sew.SewedShape())
    if shell.ShapeType() != "Shell" or sew.NbFreeEdges() or sew.NbMultipleEdges():
        raise ValueError("the surfaces do not close")
    made = cq.Solid.makeSolid(shell)
    if made.Volume() < 0:
        made = cq.Shape.cast(made.wrapped.Reversed())
    return made, len(made.Faces())
