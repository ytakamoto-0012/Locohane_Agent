"""_prisms.py の押し出し立体を、CAD の立体と、色の付けられる細かいメッシュにする。"""

from __future__ import annotations

import cv2
import numpy as np

from _prisms import Prism

_OFF = 0.0012  # 輪郭の点と、当てはめた線のずれの上限（物の大きさに対する比）
_NOISE = 0.0006  # 輪郭の点のばらつき（同）
_ALONG = 0.006  # 輪郭に沿って、これより近い点のばらつきは似ている（同）
_LINE, _ARC = 6.0, 8.0  # 線を1本増やすのに見合う、ずれの減り方（ばらつきの2乗を単位とする）
_END = 0.3  # 角のすぐそばの点は写真のぼけで丸くなまるので、軽く見る
_FAR = 0.0035  # 角を、輪郭の点からこれより遠くへは動かさない（物の大きさに対する比）
_SAME = 0.004  # 立体どうしの壁や端が、これより近ければ同じ平面とみなす（物の大きさに対する比）


def moved(p: Prism, place: np.ndarray, scale: float) -> Prism:
    """rig の座標の立体を、仕上がりの座標（place は _output.lay_straight の値）へ移す。"""
    frame = place[:, :3] @ p.frame
    at = frame.T @ place[:, 3]
    return Prism(frame, (p.low + at[2]) * scale, (p.high + at[2]) * scale, [(q + at[:2]) * scale for q in p.loops])


class _Sums:
    """点の並びの積和。どの区間への直線・円の当てはめも、足し算だけで求められる。"""

    def __init__(self, q: np.ndarray):
        z = (q**2).sum(1)
        full = np.c_[q, z, np.ones(len(q))]
        self.sums = np.concatenate([np.zeros((1, 4, 4)), np.cumsum(full[:, :, None] * full[:, None, :], 0)])

    def between(self, i, j) -> np.ndarray:
        return self.sums[j] - self.sums[i]


def _fit(m: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """積和 (…,4,4) への当てはめ。式 a・(x, y, x²+y², 1)=0 の係数を、値がほぼ距離になる大きさで返す。(直線, 円)。"""
    n = m[..., 3, 3]
    mean = m[..., :3, 3] / n[..., None]
    cov = m[..., :3, :3] / n[..., None, None] - mean[..., :, None] * mean[..., None, :]
    a, b, c = cov[..., 0, 0], cov[..., 0, 1], cov[..., 1, 1]
    turn = 0.5 * np.arctan2(2 * b, a - c)
    x, y = -np.sin(turn), np.cos(turn)
    line = np.stack([x, y, np.zeros_like(x), -(x * mean[..., 0] + y * mean[..., 1])], -1)
    det = np.maximum(a * c - b * b, 1e-18)
    tx, ty = cov[..., 0, 2], cov[..., 1, 2]
    u, v = (c * tx - b * ty) / det, (a * ty - b * tx) / det
    w = mean[..., 2] - u * mean[..., 0] - v * mean[..., 1]
    two = 2 * np.sqrt(np.maximum(w + (u**2 + v**2) / 4, 1e-18))
    return line, np.stack([-u / two, -v / two, 1 / two, -w / two], -1)


def _segments(q: np.ndarray, size: float, rough: float) -> list[tuple[int, int, np.ndarray]]:
    """端から端までの点を、いちばん見合う本数の直線と円弧に分ける。[(始め, 終わり, 式の係数)]。"""
    n = len(q)
    step = np.linalg.norm(np.diff(q, axis=0), axis=1).mean()
    sums = _Sums(q)
    stops = np.unique(np.linspace(0, n - 1, min(n, 1200)).round().astype(int))
    unit = (rough * _NOISE * size) ** 2 * max(_ALONG * size / step, 1.0)
    best, back, how = np.full(len(stops), np.inf), np.zeros(len(stops), int), np.zeros((len(stops), 4))
    best[0] = 0
    for k in range(1, len(stops)):
        i, j = stops[:k], stops[k]
        count = j + 1 - i
        trim = np.minimum(1, (count - 3) // 4).clip(0)
        core, whole = sums.between(i + trim, j + 1 - trim), sums.between(i, j + 1)
        line, ring = _fit(core)
        mixed = core + _END * (whole - core)
        costs = []
        for a, price in ((line, _LINE), (ring, _ARC)):
            miss = np.maximum(np.einsum("ki,kij,kj->k", a, mixed, a), 0) / unit
            costs.append(best[:k] + price + miss)
        radius = 1 / (2 * np.maximum(ring[:, 2], 1e-18))
        costs[1][(count < 5) | (radius > 5 * size) | (count * step > 5.2 * radius)] = np.inf
        costs = np.stack(costs)
        kind, at = np.unravel_index(costs.argmin(), costs.shape)
        best[k], back[k], how[k] = costs[kind, at], at, (line, ring)[kind][at]
    out, k = [], len(stops) - 1
    while k > 0:
        out.append((int(stops[back[k]]), int(stops[k]), how[k]))
        k = back[k]
    return out[::-1]


def _near(a: np.ndarray, p: np.ndarray) -> np.ndarray:
    """式 a の線の上の、p にいちばん近い点。"""
    if a[2] == 0:
        return p - a[:2] * (a[:2] @ p + a[3])
    c = -a[:2] / (2 * a[2])
    d = p - c
    return c + d / max(np.linalg.norm(d), 1e-12) / (2 * a[2])


def _outline(q: np.ndarray, size: float, rough: float = 1.0):
    """閉じた輪郭を直線と円弧にする。rough を大きくすると、本数の少ない単純な形になる。円なら (中心, 半径)、ほかは [(式の係数, その点)]。"""
    q = np.asarray(q, float)
    a = _fit(_Sums(q).between(0, len(q)))[1]
    center, r = -a[:2] / (2 * a[2]), 1 / (2 * a[2])
    if np.abs(np.linalg.norm(q - center, axis=1) - r).max() < 2 * _OFF * size * rough:
        return center, r
    w = 4
    u, v = q - np.roll(q, w, 0), np.roll(q, -w, 0) - q
    turn = np.abs(np.arctan2(u[:, 0] * v[:, 1] - u[:, 1] * v[:, 0], (u * v).sum(1)))
    q = np.roll(q, -int(turn.argmax()), 0)  # いちばん鋭い角から始める
    q = np.vstack([q, q[:1]])
    parts = _segments(q, size, rough)
    # 角の無い輪郭では、始めた所がただの継ぎ目かもしれない。別の切れ目から始めてやり直す
    middle = parts[len(parts) // 2][0]
    if middle:
        q = np.vstack([q[middle:-1], q[: middle + 1]])
        parts = _segments(q, size, rough)
    k = 0
    while len(parts) > 3 and k < len(parts):  # ずれの上限の中で 1 本の直線にできる隣どうしは、まとめる
        (i, m, a), (_, j, b) = parts[k - 1], parts[k]
        both = np.vstack([q[i:m], q[parts[k][0] : j + 1]])
        line = _fit(_Sums(both).between(0, len(both)))[0]
        if a[2] == b[2] == 0 and np.abs(both @ line[:2] + line[3]).max() < 1.5 * _OFF * size and k:
            parts[k - 1] = i, j, line
            del parts[k]
        else:
            k += 1
    out = [(a, q[i : j + 1]) for i, j, a in parts]
    if len(out) > 3 and out[0][0][2] == out[-1][0][2] == 0:  # 始めた所が、直線の途中だったとき
        both = np.vstack([out[-1][1], out[0][1][1:]])
        line = _fit(_Sums(both).between(0, len(both)))[0]
        if np.abs(both @ line[:2] + line[3]).max() < 1.5 * _OFF * size:
            out = [(line, both), *out[1:-1]]
    return out


def _flatten(prisms: list[Prism], outlines: list, size: float) -> list[Prism]:
    """ほぼ同じ平面にある壁と端を、立体をまたいで同じ平面にそろえる。ほぼ直角・平行な壁も、点が合う範囲でそろえる。"""
    walls = []  # (向き, 位置, 重さ, 所有者)
    for k, (p, loops) in enumerate(zip(prisms, outlines)):
        for loop in loops:
            for part in range(len(loop)) if isinstance(loop, list) else ():
                a, s = loop[part]
                if a[2] == 0:
                    walls.append([p.frame[:, :2] @ a[:2], -a[3], float(np.linalg.norm(s[-1] - s[0])), (k, loop, part), s])
        area = sum(map(_area, p.loops)) ** 0.5
        for end in (p.low, p.high):
            walls.append([p.frame[:, 2].copy(), end, 3 * area, (k, end == p.high), None])
    order = sorted(range(len(walls)), key=lambda k: -walls[k][2])
    axes: list[np.ndarray] = []
    for k in order:  # 向き: 長い壁の向きへ、短い壁をそろえる
        n, _, long, owner, s = walls[k]
        if s is None:
            axes.append(n)
            continue
        f = prisms[owner[0]].frame
        middle = f[:, :2] @ s[len(s) // 6 : max(len(s) - len(s) // 6, len(s) // 6 + 1)].mean(0)
        for o in axes + [np.cross(f[:, 2], o) for o in axes]:
            o = o * np.sign(o @ n) if o @ n else o
            if np.linalg.norm(o) > 0.99 and abs(o @ f[:, 2]) < 1e-6 and np.linalg.norm(o - n) * long / 2 < 1.5 * _OFF * size and np.linalg.norm(o - n) < 0.05:
                walls[k][0], walls[k][1] = o, float(o @ middle)
                break
        else:
            axes.append(n)
    done = set()
    for k in order:  # 位置
        if k in done:
            continue
        n, at = walls[k][0], walls[k][1]
        same = [m for m in order if m not in done and abs(abs(n @ walls[m][0]) - 1) < 1e-7 and abs(walls[m][1] * np.sign(n @ walls[m][0]) - at) < _SAME * size]
        # 同じ立体の両端を1つにはしない
        ends = {(walls[m][3][0]) for m in same if walls[m][4] is None}
        if sum(walls[m][4] is None for m in same) > len(ends):
            same = [k]
        mean = np.average([walls[m][1] * np.sign(n @ walls[m][0]) for m in same], weights=[walls[m][2] for m in same])
        for m in same:
            walls[m][1] = float(mean * np.sign(n @ walls[m][0]))
            done.add(m)
    out = [[p.low, p.high] for p in prisms]
    for n, at, _, owner, s in walls:
        if s is None:
            out[owner[0]][int(owner[1])] = at
        else:
            k, loop, part = owner
            loop[part] = np.r_[prisms[k].frame[:, :2].T @ n, 0.0, -at], s
    for loops in outlines:  # 同じ直線にそろった隣どうしは1本にする
        for loop in loops:
            k = 0
            while isinstance(loop, list) and len(loop) > 3 and k < len(loop):
                (a, s), (b, t) = loop[k - 1], loop[k]
                if a[2] == b[2] == 0 and np.abs(a - b).max() < 1e-7 * max(size, 1):
                    loop[k - 1] = a, np.vstack([s, t[1:]])
                    del loop[k]
                else:
                    k += 1
    return [Prism(p.frame, low, high, p.loops) for p, (low, high) in zip(prisms, out)]


def _joined(loop: list, size: float) -> tuple[list[tuple[str, np.ndarray]], list[int]]:
    """1 本ずつの線を、角でつないだもの。式の無い線は、輪郭の点をそのままたどる。(線, もとの番号)。"""
    n = len(loop)
    corner = []  # 線 k の始まりと、その前の線の終わり
    for k in range(n):  # 角は、隣り合う線の交わる所（接していれば、両方にいちばん近い所）
        (a, _), (b, s) = loop[k - 1], loop[k]
        at = s[0]
        if a is None or b is None:
            corner.append((at, at))
            continue
        for _ in range(200):
            at = _near(b, _near(a, at))
        if np.linalg.norm(at - s[0]) < _FAR * size:
            corner.append((at, at))
        else:  # 交わる所が輪郭から遠ければ、短い線でつなぐ
            corner.append((_near(b, s[0]), _near(a, s[0])))
    out, owner = [], []
    for k, (a, s) in enumerate(loop):
        i, j = corner[k][0], corner[(k + 1) % n][1]
        if np.linalg.norm(i - corner[k][1]) > 1e-9 * size:
            out.append(("line", np.array([corner[k][1], i])))
            owner.append(k)
        if a is None:
            out.append(("bent", np.vstack([i, s[1:-1], j])))
        elif a[2] == 0:
            out.append(("line", np.array([i, j])))
        else:
            arc = np.vstack([i, [_near(a, x) for x in s[1:-1]], j])
            way = _drawn("arc", arc, size)  # 角が動いて、短い円弧が別の大きな円になることがある
            long, want = (np.linalg.norm(np.diff(q, axis=0), axis=1).sum() for q in (way, s))
            if _through(arc) is not None and abs(long - want) < 0.3 * want + 2 * _OFF * size:
                out.append(("arc", arc))
            else:
                out.append(("line", np.array([i, j])))
        owner.append(k)
    return out, owner


def _untangled(loop: list, size: float) -> tuple[list, list[tuple[str, np.ndarray]]]:
    """線どうしが交わらないように直した輪郭。"""
    loop = list(loop)
    for _ in range(30):
        out, owner = _joined(loop, size)
        pairs = {(min(owner[i], owner[j]), max(owner[i], owner[j])) for i, j in _crossing([_drawn(*p, size) for p in out])}
        if not pairs:
            break
        n, gone, raw = len(loop), set(), set()
        for i, j in pairs:
            if i == j:
                raw.add(i)
                continue
            between = (i + 1) % n if (j - i) % n == 2 else (j + 1) % n if (i - j) % n == 2 else None
            if between is not None and n - len(gone) > 3 and loop[between][0] is not None and np.linalg.norm(np.ptp(loop[between][1], 0)) < 0.006 * size:
                gone.add(between)  # 短い線をはさむ両側が、互いに行き過ぎている。短い線を除いて、両側を直接つなぐ
            else:
                raw |= {i, j}
        for k in raw - gone:
            loop[k] = None, loop[k][1]
        for k in sorted(gone, reverse=True):
            s, before, after = loop[k][1], (k - 1) % len(loop), (k + 1) % len(loop)
            half = len(s) // 2
            loop[before] = loop[before][0], np.vstack([loop[before][1], s[1 : half + 1]])
            loop[after] = loop[after][0], np.vstack([s[half:-1], loop[after][1]])
            del loop[k]
        if all(a is None for a, _ in loop):
            break
    return loop, _joined(loop, size)[0]


def pieces(loop, size: float, smooth_curves: bool = True) -> list[tuple[str, np.ndarray]]:
    """_outline の線を、端のつながった線の並びにする。"""
    if not isinstance(loop, list):
        return [("circle", np.array([loop[0], [loop[1]] * 2]))]
    loop, out = _untangled(loop, size)
    n = len(out)
    if not smooth_curves:
        return out
    # なめらかに続く3本以上の円弧は、1本の自由な曲線にまとめる
    def way(s, last):
        d = s[-1] - s[max(len(s) - 4, 0)] if last else s[min(3, len(s) - 1)] - s[0]
        return d / max(np.linalg.norm(d), 1e-12)

    smooth = [out[k - 1][0] == out[k][0] == "arc" and way(out[k - 1][1], True) @ way(out[k][1], False) > 0.94 for k in range(n)]
    start = next((k for k in range(n) if not smooth[k]), 0)
    runs: list[list[int]] = []
    for m in range(n):
        k = (start + m) % n
        if m and smooth[k]:
            runs[-1].append(k)
        else:
            runs.append([k])
    joined = []
    for run in runs:
        if len(run) < 3:
            joined += [out[k] for k in run]
        else:
            half = [run] if len(runs) > 1 else [run[: len(run) // 2], run[len(run) // 2 :]]
            for part in half:
                joined.append(("curve", np.vstack([out[part[0]][1][:1]] + [out[k][1][1:] for k in part])))
    return joined


def simple(q: np.ndarray, size: float, rough: float) -> np.ndarray:
    """輪郭を、本数の少ない直線と円弧で描き直した点の並び。"""
    out, gap = [], size / 500
    for kind, s in pieces(_outline(q, size, rough), size):
        if kind == "circle":
            turn = np.linspace(0, 2 * np.pi, int(2 * np.pi * s[1, 0] / gap), endpoint=False)
            out.append(s[0] + s[1, 0] * np.c_[np.cos(turn), np.sin(turn)])
        elif kind == "line":
            out.append(s[0] + (s[1] - s[0]) * np.linspace(0, 1, max(2, int(np.linalg.norm(s[1] - s[0]) / gap)), endpoint=False)[:, None])
        else:
            out.append(s[:-1])
    return np.vstack(out)


def _through(s: np.ndarray) -> tuple[np.ndarray, float] | None:
    """端・途中・端の 3 点を通る円の (中心, 半径)。"""
    a, b, c = s[0], s[len(s) // 2], s[-1]
    m = 2 * np.array([b - a, c - a])
    if abs(np.linalg.det(m)) < 1e-12:
        return None
    o = np.linalg.solve(m, [b @ b - a @ a, c @ c - a @ a])
    return o, float(np.linalg.norm(a - o))


def _drawn(kind: str, s: np.ndarray, size: float) -> np.ndarray:
    """線を細かくたどった点。端の近くほど細かくする。"""
    if kind == "bent":
        return _bent(s, size)
    if kind != "arc" or (ring := _through(s)) is None:
        return s
    o, r = ring
    a, b, c = (np.arctan2(*(p - o)[::-1]) for p in (s[0], s[len(s) // 2], s[-1]))
    full = 2 * np.pi
    sweep = (c - a) % full if (b - a) % full < (c - a) % full else (c - a) % full - full  # 途中の点を通る方の向き
    along = a + sweep * (1 - np.cos(np.linspace(0, np.pi, 100))) / 2
    return np.vstack([s[0], o + r * np.c_[np.cos(along), np.sin(along)][1:-1], s[-1]])


def _bent(s: np.ndarray, size: float) -> np.ndarray:
    keep = cv2.approxPolyDP((s / size).astype(np.float32).reshape(-1, 1, 2), 0.0005, False)[:, 0].astype(float) * size
    keep[0], keep[-1] = s[0], s[-1]
    return keep


def _crossing(lines: list[np.ndarray]) -> list[tuple[int, int]]:
    """端以外で交わっている線の番号の組。"""

    def side(p, q, r):
        return (q[..., 0] - p[..., 0]) * (r[..., 1] - p[..., 1]) - (q[..., 1] - p[..., 1]) * (r[..., 0] - p[..., 0])

    low, high = np.array([c.min(0) for c in lines]), np.array([c.max(0) for c in lines])
    small = 1e-16 * float((high.max(0) - low.min(0)).max()) ** 2
    out = []
    for i in range(len(lines)):
        for j in np.flatnonzero((low[i] <= high).all(1) & (low <= high[i]).all(1)):
            if j < i or (j == i and len(lines[i]) < 4):
                continue
            p, q, r, t = lines[i][:-1, None], lines[i][1:, None], lines[j][None, :-1], lines[j][None, 1:]
            a, b, c, d = side(p, q, r), side(p, q, t), side(r, t, p), side(r, t, q)
            apart = (np.minimum(np.abs(a), np.abs(b)) > small) & (np.minimum(np.abs(c), np.abs(d)) > small)
            if (apart & (a * b < 0) & (c * d < 0)).any():
                out.append((i, int(j)))
    return out


def _wire(loop, size: float, plane):
    import cadquery as cq
    from OCP.GeomAbs import GeomAbs_C2
    from OCP.GeomAPI import GeomAPI_PointsToBSpline
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge
    from OCP.TColgp import TColgp_Array1OfPnt

    def at(p) -> cq.Vector:
        return plane.toWorldCoords((float(p[0]), float(p[1]), 0.0))

    def edge(kind: str, s: np.ndarray) -> list:
        if kind == "circle":
            return [cq.Edge.makeCircle(float(s[1, 0]), at(s[0]), plane.zDir)]
        if kind == "arc":
            return [cq.Edge.makeThreePointArc(at(s[0]), at(s[len(s) // 2]), at(s[-1]))]
        if kind == "line" or len(s) < 5:
            return [cq.Edge.makeLine(at(s[0]), at(s[-1]))]
        if kind == "bent":
            keep = _bent(s, size)
            return [cq.Edge.makeLine(at(a), at(b)) for a, b in zip(keep[:-1], keep[1:])]
        points = TColgp_Array1OfPnt(1, len(s))
        for k, p in enumerate(s):
            points.SetValue(k + 1, at(p).toPnt())
        curve = GeomAPI_PointsToBSpline(points, 3, 8, GeomAbs_C2, 0.5 * _OFF * size).Curve()
        return [cq.Edge(BRepBuilderAPI_MakeEdge(curve, at(s[0]).toPnt(), at(s[-1]).toPnt()).Edge())]

    def along(e, count: int) -> np.ndarray:
        g = e._geomAdaptor()
        steps = np.linspace(g.FirstParameter(), g.LastParameter(), count)
        return np.array([[c.dot(plane.xDir), c.dot(plane.yDir)] for c in e.positions(steps, mode="parameter")])

    parts = pieces(loop, size)
    made = [edge(kind, s) for kind, s in parts]
    if any(kind == "curve" for kind, _ in parts) and _crossing([along(es[0], 300) if kind == "curve" else _drawn(kind, s, size) for (kind, s), es in zip(parts, made)]):
        made = [edge(kind, s) for kind, s in pieces(loop, size, False)]  # 自由な曲線が隣と交わったら、円弧のままにする
    edges = [e for es in made for e in es]
    return cq.Wire.assembleEdges(edges)


def _straight_wire(q: np.ndarray, size: float, plane):
    """曲線の当てはめに失敗したときの、折れ線の輪郭。"""
    import cadquery as cq

    c = cv2.approxPolyDP((q / size).astype(np.float32).reshape(-1, 1, 2), 0.0006, True)[:, 0] * size
    return cq.Wire.makePolygon([plane.toWorldCoords((float(x), float(y), 0.0)) for x, y in c], close=True)


def _area(c: np.ndarray) -> float:
    return abs(float((c[:, 0] * np.roll(c[:, 1], -1) - np.roll(c[:, 0], -1) * c[:, 1]).sum() / 2))


def solid(prisms: list[Prism], size: float):
    """CAD の立体。"""
    import cadquery as cq

    made = None
    prisms = [Prism(p.frame, p.low, p.high, sorted(p.loops, key=_area, reverse=True)) for p in prisms]
    outlines = [[_outline(q, size) for q in p.loops] for p in prisms]
    for p, fitted in zip(_flatten(prisms, outlines, size), outlines):
        plane = cq.Plane(origin=cq.Vector(*(p.frame[:, 2] * p.low)), xDir=cq.Vector(*p.frame[:, 0]), normal=cq.Vector(*p.frame[:, 2]))
        up = cq.Vector(*(p.frame[:, 2] * (p.high - p.low)))
        loops = p.loops
        shape = {id(q): f for q, f in zip(loops, fitted)}
        outer = [q for k, q in enumerate(loops) if not any(cv2.pointPolygonTest(o.astype(np.float32), tuple(map(float, q[0])), False) > 0 for o in loops[:k])]
        for q in outer:
            holes = [h for h in loops if h is not q and cv2.pointPolygonTest(q.astype(np.float32), tuple(map(float, h[0])), False) > 0]
            want = (_area(q) - sum(map(_area, holes))) * (p.high - p.low)
            for wire in (lambda x: _wire(shape[id(x)], size, plane), lambda x: _straight_wire(x, size, plane)):
                try:
                    one = cq.Solid.extrudeLinear(wire(q), [wire(h) for h in holes], up)
                    if one.isValid() and abs(abs(one.Volume()) / want - 1) < 0.02:
                        break
                except Exception:  # OCP は、形が作れないとき様々な例外を出す
                    pass
            else:
                raise ValueError("the outline could not be made into a solid")
            made = one if made is None else made.fuse(one).clean()
    solids = made.Solids() if made is not None else []
    if len(solids) != 1:
        raise ValueError("the parts do not touch each other")
    return solids[0]


# ---- メッシュ


def mesh(shape, size: float, count: int) -> tuple[np.ndarray, np.ndarray]:
    """色を細かく付けられるように、平らな面も小さい三角形に分けたメッシュ。(頂点, 三角形)。"""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    from scipy.spatial import Delaunay, cKDTree

    import _output

    p, t = shape.tessellate(0.0005 * size, 0.35)
    v, t = np.array([q.toTuple() for q in p]), np.array(t)
    pairs = cKDTree(v).query_pairs(1e-5 * size, output_type="ndarray")  # 面ごとに分かれている頂点をまとめる
    _, same = connected_components(coo_matrix((np.ones(len(pairs)), (pairs[:, 0], pairs[:, 1])), (len(v),) * 2), directed=False)
    v, t = v[np.unique(same, return_index=True)[1]], same[t]
    t = t[(t[:, 0] != t[:, 1]) & (t[:, 1] != t[:, 2]) & (t[:, 2] != t[:, 0])]
    whole = v, t
    if not _output.closed(t):
        return whole
    n = _output.normals(v, t)
    area = np.linalg.norm(np.cross(v[t[:, 1]] - v[t[:, 0]], v[t[:, 2]] - v[t[:, 0]]), axis=1) / 2
    long = float(np.sqrt(area.sum() / (0.8 * count) * 4 / np.sqrt(3)))
    e = np.vstack([t[:, [0, 1]], t[:, [1, 2]], t[:, [2, 0]]])
    who = np.tile(np.arange(len(t)), 3)
    order = np.lexsort((e.max(1), e.min(1)))
    a, b = who[order[::2]], who[order[1::2]]
    flat = (n[a] * n[b]).sum(1) > 1 - 1e-6
    _, group = connected_components(coo_matrix((np.ones(flat.sum()), (a[flat], b[flat])), (len(t),) * 2), directed=False)
    rim = np.sort(e[order[::2]][~flat], 1)
    sides: dict[int, list[int]] = {}
    for k, (x, y) in enumerate(zip(group[a[~flat]], group[b[~flat]])):
        sides.setdefault(x, []).append(k)
        sides.setdefault(y, []).append(k)
    points = [v]
    total = len(v)
    chains = []
    for i, j in rim:
        m = int(np.ceil(np.linalg.norm(v[j] - v[i]) / long))
        chains.append([i, *range(total, total + m - 1), j])
        if m > 1:
            points.append(v[i] + (v[j] - v[i]) * (np.arange(1, m) / m)[:, None])
            total += m - 1
    faces = np.zeros((group.max() + 1, 3))
    faces[group] = n
    done: dict[int, np.ndarray] = {}
    todo = set(sides)
    for _ in range(8):
        every = np.vstack(points)
        missing = set()
        for g in todo:
            pairs = np.array([(c[k], c[k + 1]) for s in sides[g] for c in (chains[s],) for k in range(len(c) - 1)])
            ids = np.unique(pairs)
            z = faces[g]
            x = np.cross(z, np.eye(3)[np.abs(z).argmin()])
            x /= np.linalg.norm(x)
            base = np.stack([x, np.cross(z, x)], 1)
            q = every[ids] @ base
            place = np.searchsorted(ids, pairs)
            a, b = q[place[:, 0]], q[place[:, 1]]

            def inside(c):
                hit = np.zeros(len(c), bool)
                for k in range(0, len(c), 4000):
                    y = c[k : k + 4000, 1:2]
                    cross = (a[:, 1] > y) != (b[:, 1] > y)
                    with np.errstate(divide="ignore", invalid="ignore"):
                        at = a[:, 0] + (y - a[:, 1]) / (b[:, 1] - a[:, 1]) * (b[:, 0] - a[:, 0])
                    hit[k : k + 4000] = (cross & (c[k : k + 4000, :1] < at)).sum(1) % 2 == 1
                return hit

            low, high = q.min(0), q.max(0)
            gx, gy = np.meshgrid(np.arange(low[0] + long / 2, high[0], long), np.arange(low[1] + long / 2, high[1], long * 0.866))
            gx = gx + long / 2 * (np.arange(gx.shape[0]) % 2)[:, None]
            fill = np.c_[gx.ravel(), gy.ravel()]
            if len(fill):
                fill = fill[cKDTree(q).query(fill)[0] > 0.6 * long]
                fill = fill[inside(fill)] if len(fill) else fill
            both = np.vstack([q, fill])
            try:
                tri = Delaunay(both).simplices
            except Exception:  # 細長すぎる面
                return whole
            tri = tri[inside(both[tri].mean(1))]
            c = both[tri]
            turn = (c[:, 1, 0] - c[:, 0, 0]) * (c[:, 2, 1] - c[:, 0, 1]) - (c[:, 1, 1] - c[:, 0, 1]) * (c[:, 2, 0] - c[:, 0, 0])
            tri, turn = tri[np.abs(turn) > 1e-12 * size**2], turn[np.abs(turn) > 1e-12 * size**2]
            tri[turn < 0] = tri[turn < 0][:, ::-1]
            have = np.sort(np.vstack([tri[:, [0, 1]], tri[:, [1, 2]], tri[:, [2, 0]]]), 1)
            lost = ~np.isin(place.min(1) * len(both) + place.max(1), have[:, 0] * len(both) + have[:, 1])
            if lost.any():
                missing |= {tuple(sorted(x)) for x in pairs[lost].tolist()}
            done[g] = ids, every[ids[0]] @ z, z, base, fill, tri
        if not missing:
            break
        todo = set()  # 三角形の辺にならなかった縁は、真ん中に点を足してやり直す（両側の面で同じ点を使うので、すき間はできない）
        for g, ss in sides.items():
            if any(tuple(sorted((chains[s][k], chains[s][k + 1]))) in missing for s in ss for k in range(len(chains[s]) - 1)):
                todo.add(g)
        every = np.vstack(points)
        for s, c in enumerate(chains):
            out = [c[0]]
            for k in range(len(c) - 1):
                if tuple(sorted((c[k], c[k + 1]))) in missing:
                    points.append((every[c[k]] + every[c[k + 1]])[None] / 2)
                    out.append(total)
                    total += 1
                out.append(c[k + 1])
            chains[s] = out
    else:
        return whole
    new = []
    for ids, height, z, base, fill, tri in done.values():
        name = np.r_[ids, np.arange(total, total + len(fill))]
        points.append(fill @ base.T + z * height)
        total += len(fill)
        new.append(name[tri])
    v2, t2 = np.vstack(points), np.vstack(new)
    used, t2 = np.unique(t2, return_inverse=True)
    t2 = t2.reshape(-1, 3)
    return (v2[used], t2) if _output.closed(t2) else whole
