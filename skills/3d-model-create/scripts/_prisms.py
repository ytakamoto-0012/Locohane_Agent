"""平らな面と、それに垂直な壁でできた物（板・段の付いた部品・L 字の金具・箱など）を、押し出し立体の組み合わせにする。

写真の輪郭と矛盾しない範囲で、いちばん大きい押し出し立体を 1 個ずつ足し、写真の物の範囲を説明しきれたら終わる。
決めた数で説明しきれない物（丸い物・自由な形・斜めの面のある物）は None を返す（回転体か面パッチで作る）。
輪郭は立体の格子を通さず、写真の縁へ直接合わせるので、小さい角や細い切れ込みも残る。
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace

import cv2
import numpy as np
from scipy.optimize import least_squares

from _fine import Look, signed

_MOST = 5  # 押し出し立体の数の上限
_GAIN = 0.006  # これより多く（写真の物の面積の比）説明できるようになるときだけ、1 個足す
_LEFT = 0.022  # 説明できずに残ってよい面積（輪郭だけで削った立体が説明できる分との差）
_CELLS = 64  # 探すときの格子の細かさ（体積から決める 1 辺の数）
_KNOTS = 14  # 探すときの、押し出しの端の候補の数
_FITS = 0.5  # 縁のずれの平均（%）がこれより大きければ、押し出し立体の組み合わせではない物
_FITS_MORE = 0.35  # 2 個以上のときの同じ上限。球なども、数を増やせば段々の形で少しずつ合ってくるので、厳しくする
_HOPELESS = 0.6  # 2 個以上で、個数を決めた時点のずれの平均（%）がこれより大きければ、押し出し立体の組み合わせではない物
_GOOD = 0.35  # 縁のずれの平均（%）がこれより小さければ、もう足さない
_CORNER = 1e-4  # これより小さい輪は捨てる（物の大きさの 2 乗に対する比）


@dataclass
class Prism:
    frame: np.ndarray  # 列が、輪郭の面の 2 軸と、押し出す向き（右手系）
    low: float
    high: float
    loops: list[np.ndarray]  # 外側と穴の輪郭（frame の座標。長さの単位は rig のもの）


class _Grid:
    """物の向きにそろえた格子。"""

    def __init__(self, looks: list[Look], turn: np.ndarray, low: np.ndarray, high: np.ndarray, floor: bool, cells: int):
        self.turn, self.floor = turn, floor
        self.step = float((np.prod(high - low) / cells**3) ** (1 / 3))
        self.axes = [np.arange(a + self.step / 2, b, self.step) for a, b in zip(low, high)]
        p = np.stack(np.meshgrid(*self.axes, indexing="ij"), -1).reshape(-1, 3) @ turn.T
        self.near, self.cells, self.want = np.full(len(p), np.inf, np.float32), [], []
        for v in looks:
            uv, z = v.put(p)
            self.near = np.minimum(self.near, v.off(uv) * z / v.focal)
            k = 1.35 * self.step * v.focal / float(np.median(z))
            n = int(v.mask.shape[0] / k) + 1
            c = np.clip((uv / k).astype(int), 0, n - 1)
            self.cells.append((c[:, 1] * n + c[:, 0]).astype(np.int32))
            small = cv2.resize(cv2.warpAffine(v.mask, np.float32([[1 / k, 0, 0], [0, 1 / k, 0]]), (n, n), flags=cv2.INTER_AREA), (n, n)) if k < 1 else None
            if small is None:  # 升目の真ん中が物の中にあるか
                at = np.clip(((np.arange(n) + 0.5) * k).astype(int), 0, v.mask.shape[0] - 1)
                small = v.mask[np.ix_(at, at)]
            self.want.append(small.reshape(-1) > 0)
        self.shape = tuple(len(a) for a in self.axes)
        self.solid = (self.near > -0.35 * self.step).reshape(self.shape)

    def seen(self, body: np.ndarray) -> list[np.ndarray]:
        at = np.flatnonzero(body)
        out = []
        for c, w in zip(self.cells, self.want):
            have = np.zeros(len(w), bool)
            have[c[at]] = True
            out.append(have & w)
        return out

    def share(self, seen: list[np.ndarray]) -> float:
        return float(np.mean([s.sum() / max(w.sum(), 1) for s, w in zip(seen, self.want)]))


def _orient(looks: list[Look], center: np.ndarray, radius: float, floor: bool) -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
    """物の向きにそろえた座標の (回転, 端, 端)。上から見て、いちばん壁の多い向きを x にする。"""
    half = 1.15 * radius
    rough = _Grid(looks, np.eye(3), center - half, center + half, floor, 72)
    body = rough.solid & (~floor | (rough.axes[2] > 0))[None, None] if floor else rough.solid
    if not body.any():
        return None
    top = body.any(2).astype(np.uint8)
    hull = cv2.convexHull(np.argwhere(top).astype(np.float32))
    (_, _), (w, h), angle = cv2.minAreaRect(hull)
    a = np.radians(angle if w >= h else angle + 90)
    turn = np.array([[np.cos(a), -np.sin(a), 0], [np.sin(a), np.cos(a), 0], [0, 0, 1]])
    p = np.stack([rough.axes[k][i] for k, i in enumerate(np.nonzero(body))], 1) @ turn
    low, high = p.min(0) - 1.5 * rough.step, p.max(0) + 1.5 * rough.step
    if floor:
        low[2] = 0.0
    return turn, low, high


def _search(grid: _Grid) -> list[tuple[int, int, int]] | None:
    """(押し出す軸, 始まりの段, 終わりの段) の組。説明しきれなければ None。"""
    whole = grid.share(grid.seen(grid.solid))
    done = [np.zeros_like(w) for w in grid.want]
    picked, share = [], 0.0

    def prism(axis: int, i: int, j: int) -> np.ndarray:
        body = np.moveaxis(np.zeros(grid.shape, bool), axis, 2)
        body[:, :, i:j] = np.moveaxis(grid.solid, axis, 2)[:, :, i:j].all(2)[..., None]
        return np.moveaxis(body, 2, axis)

    def value(axis: int, i: int, j: int) -> float:
        return grid.share([d | s for d, s in zip(done, grid.seen(prism(axis, i, j)))])

    while whole - share > 0.004 and len(picked) < _MOST:
        best = (share, None)
        for axis in (2, 0, 1):  # 机に垂直な押し出しを先に試し、ほかの向きは、はっきり良いときだけ選ぶ
            n = grid.shape[axis]
            better = 0.002 if axis == 2 or best[1] is None or best[1][0] == axis else 0.01
            ends = np.unique(np.linspace(0, n, min(_KNOTS, n + 1)).round().astype(int))
            for a, i in enumerate(ends[:-1]):
                for j in ends[a + 1 :]:
                    if grid.solid.any() and (s := value(axis, i, j)) > best[0] + better:
                        better = 0.002
                        best = s, (axis, int(i), int(j))
        if best[1] is None:
            break
        score, (axis, i, j) = best
        jump = max(1, grid.shape[axis] // (2 * _KNOTS))
        while jump:  # 端の段を細かく合わせる
            tries = [(value(axis, a, b), a, b) for a, b in ((i - jump, j), (i + jump, j), (i, j - jump), (i, j + jump)) if 0 <= a < b <= grid.shape[axis]]
            top = max(tries, default=(0, i, j))
            if top[0] > score + 1e-5:
                score, i, j = top
            else:
                jump //= 2
        if score - share < _GAIN:
            break
        done = [d | s for d, s in zip(done, grid.seen(prism(axis, i, j)))]
        picked.append((axis, i, j))
        share = score
    return picked if picked and whole - share < _LEFT else None


# ---- 輪郭を写真に合わせる


def _hull(looks: list[Look], frame: np.ndarray, a: float, b: float, low: np.ndarray, step: float, shape: tuple[int, int]) -> np.ndarray:
    """輪郭の面の各点を a から b まで押し出した線分が、どの写真でも物の中にどれだけ深く入っているか（いちばん浅い所）。"""
    if min(shape) > 200:  # 縁から遠い所は粗い格子の値で足りる（値は場所の差より速くは変わらない）
        few = 5
        rough = _hull(looks, frame, a, b, low, step * few, (shape[0] // few + 2, shape[1] // few + 2))
        at = np.float32([[1 / few, 0, 0], [0, 1 / few, 0]])
        out = cv2.warpAffine(rough, at, shape[::-1], flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP, borderMode=cv2.BORDER_REPLICATE)
        i, j = np.nonzero(np.abs(out + 0.004 * step * max(shape)) < 0.004 * step * max(shape) + 1.5 * few * step)
        out[i, j] = _depth(looks, frame, a, b, low, step, shape, low[0] + step * i, low[1] + step * j)
        return out
    x, y = np.meshgrid(low[0] + step * np.arange(shape[0]), low[1] + step * np.arange(shape[1]), indexing="ij")
    return _depth(looks, frame, a, b, low, step, shape, x.ravel(), y.ravel()).reshape(shape)


def _depth(looks: list[Look], frame: np.ndarray, a: float, b: float, low: np.ndarray, step: float, shape: tuple[int, int], x: np.ndarray, y: np.ndarray) -> np.ndarray:
    out = np.full(len(x), np.inf, np.float32)
    for v in looks:
        eye = frame.T @ (-v.r.T @ v.t)
        aim = np.r_[low + step * np.array(shape) / 2, b]
        up = abs(eye[2] - b) / np.linalg.norm(eye - aim)
        trim = (0.03 if up > 0.25 else 0.12) * (b - a)  # 真横に近い写真は、高さのわずかなずれで全部を消してしまう
        for z in np.linspace(a + trim, b - trim, 5):
            uv, far = v.put(np.c_[x, y, np.full(len(x), z)] @ frame.T)
            out = np.minimum(out, v.off(uv) * far / v.focal)
    return out


def _even(c: np.ndarray, gap: float) -> np.ndarray:
    """閉じた線の点を、同じ間隔に並べ直す。"""
    c = np.vstack([c, c[:1]])
    s = np.r_[0, np.cumsum(np.linalg.norm(np.diff(c, axis=0), axis=1))]
    u = np.linspace(0, s[-1], max(8, int(s[-1] / gap)), endpoint=False)
    return np.c_[np.interp(u, s, c[:, 0]), np.interp(u, s, c[:, 1])]


def _area(c: np.ndarray) -> float:
    x, y = c.T
    return float((x * np.roll(y, -1) - np.roll(x, -1) * y).sum() / 2)


def _loops(phi: np.ndarray, low: np.ndarray, step: float, size: float) -> list[np.ndarray]:
    from skimage.measure import find_contours

    out = [_even(c[:-1] * step + low, 2 * step) for c in find_contours(phi, 0) if len(c) > 12 and np.allclose(c[0], c[-1])]
    return [c for c in out if abs(_area(c)) > _CORNER * size * size]


def _raster(loops: list[np.ndarray], low: np.ndarray, step: float, shape: tuple[int, int]) -> np.ndarray:
    im = np.zeros(shape, np.uint8)
    cv2.fillPoly(im, [np.round((c - low)[:, ::-1] / step * 16).astype(np.int32) for c in loops], 1, cv2.LINE_8, 4)
    return im


def _ends(p: Prism) -> tuple[np.ndarray, np.ndarray]:
    """輪郭の点の、始まりの面と終わりの面での位置（世界座標）。"""
    c = np.vstack(p.loops)
    return tuple(np.c_[c, np.full(len(c), z)] @ p.frame.T for z in (p.low, p.high))


def draw(v: Look, prisms: list[Prism], r=None, t=None) -> np.ndarray:
    """押し出し立体を写した範囲。"""
    out = np.zeros(v.mask.shape, np.uint8)
    for p in prisms:
        at = np.cumsum([0, *map(len, p.loops)])
        ends = [np.round(v.put(q, r, t)[0].clip(-4000, 6000) * 16).astype(np.int32) for q in _ends(p)]
        for q in ends:
            one = np.zeros_like(out)
            cv2.fillPoly(one, [q[i:j] for i, j in zip(at[:-1], at[1:])], 1, cv2.LINE_8, 4)
            out |= one
        for i, j in zip(at[:-1], at[1:]):
            a, b = (q[i:j] for q in ends)
            for wall in np.stack([a, np.roll(a, -1, 0), np.roll(b, -1, 0), b], 1):
                cv2.fillConvexPoly(out, wall, 1, cv2.LINE_8, 4)
    return out


def _rims(v: Look, prisms: list[Prism], reach: float = 2.0) -> list[tuple[np.ndarray, np.ndarray]]:
    """押し出し立体ごとの、写真の中で外形の線になっている点（始まりの面, 終わりの面）。"""
    from _fine import sample

    inner = cv2.distanceTransform(draw(v, prisms), cv2.DIST_L2, 5)
    return [tuple(sample(inner, v.put(q)[0]) < reach for q in _ends(p)) for p in prisms]


def _outward(loops: list[np.ndarray]) -> np.ndarray:
    """輪郭の点ごとの、輪郭に垂直な向き。"""
    out = []
    for q in loops:
        along = np.roll(q, -2, 0) - np.roll(q, 2, 0)
        along /= np.linalg.norm(along, axis=1, keepdims=True) + 1e-12
        out.append(np.c_[along[:, 1], -along[:, 0]])
    return np.vstack(out)


def _refine(looks: list[Look], prisms: list[Prism], trust: np.ndarray, size: float, scale: float, cap: float, rounds: int = 4) -> list[list[np.ndarray]]:
    """カメラ・押し出しの端の高さ・輪郭を、写真の縁に合うように同時に動かす。カメラと高さは書き換え、動かした輪郭を返す。

    別々に動かすと、互いに相手のずれに引きずられて、なかなか合わない。輪郭の点の動きは 1 点ずつ式から消せる（Schur の補行列）
    ので、解くのはカメラと高さの分だけの小さい式になる。
    """
    n, many = len(looks), len(prisms)
    rims = [_rims(v, prisms) for v in looks]
    base = [_outward(p.loops) for p in prisms]
    moves = [np.zeros(len(b)) for b in base]
    hold = np.concatenate([np.full(6, 0.002 if v.firm else 0.03) for v in looks] + [np.full(2 * many, 0.03)])
    shift = np.zeros(len(hold))
    for _ in range(rounds):
        left = np.diag(1 / hold**2)
        right = -shift / hold**2
        kept = []
        for k, p in enumerate(prisms):
            c = np.vstack(p.loops) + base[k] * moves[k][:, None]
            out3 = np.c_[base[k], np.zeros(len(c))] @ p.frame.T * size
            up = p.frame[:, 2] * size
            m = len(c)
            ss, se, sj = np.full(m, 1e-2), np.zeros(m), np.zeros((m, len(hold)))
            for i, v in enumerate(looks):
                for e, z in enumerate((p.low, p.high)):
                    ids = np.flatnonzero(rims[i][k][e])
                    if not len(ids):
                        continue
                    x = np.c_[c[ids], np.full(len(ids), z)] @ p.frame.T
                    q = x @ v.r.T + v.t
                    uv = v.put(x)[0]
                    d = v.off(uv)
                    h = 1.5
                    grad = np.stack([v.off(uv + a) - v.off(uv - a) for a in (np.array([h, 0]), np.array([0, h]))], 1) / (2 * h)
                    f = v.focal / q[:, 2]
                    g = np.c_[grad * f[:, None], -(grad * (q[:, :2] / q[:, 2:])).sum(1) * f] / v.span * 1000  # カメラの座標での傾き
                    d = d / v.span * 1000
                    w = trust[i] / (1 + (d / scale) ** 2)
                    slope = (g * (out3[ids] @ v.r.T)).sum(1)
                    clear = np.abs(slope) / (np.linalg.norm(g, axis=1) * size + 1e-9)
                    w = np.where(clear > 0.2, w, 0)
                    j = np.zeros((len(ids), len(hold)))
                    j[:, 6 * i : 6 * i + 3] = np.cross(x @ v.r.T, g)
                    j[:, 6 * i + 3 : 6 * i + 6] = g * size
                    j[:, 6 * n + 2 * k + e] = g @ (v.r @ up)
                    left += (j * w[:, None]).T @ j
                    right -= j.T @ (w * d)
                    ss[ids] += w * slope**2
                    se[ids] += w * slope * d
                    sj[ids] += (w * slope)[:, None] * j
            left -= (sj / ss[:, None]).T @ sj
            right += sj.T @ (se / ss)
            kept.append((ss, se, sj))
        step = np.linalg.solve(left, right)
        step *= min(1, 0.05 / np.abs(step).max())
        shift += step
        for i, v in enumerate(looks):
            v.r = cv2.Rodrigues(step[6 * i : 6 * i + 3])[0] @ v.r
            v.t = v.t + step[6 * i + 3 : 6 * i + 6] * size
        for k, (p, (ss, se, sj)) in enumerate(zip(prisms, kept)):
            p.low += step[6 * n + 2 * k] * size
            p.high += step[6 * n + 2 * k + 1] * size
            moves[k] = np.clip(moves[k] - (se + sj @ step) / ss * size, -cap, cap)
    for k, p in enumerate(prisms):  # ほかの立体に埋まって、どの写真にも見えない端は、いっしょに並んでいる立体の端にそろえる
        for e, name in enumerate(("low", "high")):
            if sum(int(rims[i][k][e].sum()) for i in range(n)) >= 0.05 * len(base[k]):
                continue
            near = [getattr(q, name) for m, q in enumerate(prisms) if m != k and p.frame[:, 2] @ q.frame[:, 2] > 0.999 and sum(int(rims[i][m][e].sum()) for i in range(n)) >= 0.05 * len(base[m])]
            if near:
                setattr(p, name, min(near, key=lambda z: abs(z - getattr(p, name))))
    out = []
    for p, b, d in zip(prisms, base, moves):
        at = np.cumsum([0, *map(len, p.loops)])
        loops = []
        for q, i, j in zip(p.loops, at[:-1], at[1:]):
            m = d[i:j]
            m = np.convolve(np.r_[m[-2:], m, m[:2]], np.array([1, 4, 6, 4, 1]) / 16, "valid")
            loops.append(q + b[i:j] * m[:, None])
        out.append(loops)
    return out


def _reseat(looks: list[Look], prisms: list[Prism], size: float) -> None:
    """ほかの写真より大きくずれている写真のカメラだけを、できている立体に合わせ直す。

    真横の写真は、外形の線がほとんど上下の線で、線を寄せるだけでは左右の幅（カメラの距離）が決まらない。写る範囲の全体を
    ぼかして重ねる。
    """
    g = gaps(looks, prisms)[:, 0]
    light = [replace(p, loops=[_even(q, size / 250) for q in p.loops]) for p in prisms]
    for k in np.flatnonzero(g > max(2 * np.median(g), 0.3)):
        v = looks[k]
        side = 504
        small = replace(v, focal=v.focal * side / v.mask.shape[0], mask=np.zeros((side, side), np.uint8))
        want = cv2.resize(v.mask.astype(np.float32), (side, side), interpolation=cv2.INTER_AREA)
        middle = -v.r.T @ v.t
        aim = np.vstack([np.c_[q, np.full(len(q), p.low)] @ p.frame.T for p in prisms for q in p.loops]).mean(0)
        far = np.linalg.norm(aim - middle)
        turn, x = v.r, np.zeros(6)

        def pose(x):  # 物の真ん中を中心に回し、距離は倍率で変える
            r = cv2.Rodrigues(x[:3])[0] @ turn
            c = turn @ aim + v.t
            c = np.array([c[0] + x[3] * size, c[1] + x[4] * size, c[2]]) * np.exp([0, 0, x[5]])
            return r, c - r @ aim

        for blur in (12, 5, 2):

            def miss(x):
                r, t = pose(x)
                d = cv2.GaussianBlur(draw(small, light, r, t).astype(np.float32) - want, (0, 0), blur)
                return np.r_[d[::3, ::3].ravel(), x * 0.5]

            x = least_squares(miss, x, diff_step=None, jac=lambda x: np.stack([(miss(x + e) - miss(x - e)) / 0.01 for e in np.eye(6) * 0.005], 1), max_nfev=8).x
        r, t = pose(x)
        if far > 0 and (now := float(gaps([replace(v, r=r, t=t)], prisms)[0, 0])) < 0.9 * g[k]:
            v.r, v.t, g[k] = r, t, now


def _odds(v: Look) -> np.ndarray:
    """画素ごとの、物の色らしさ（対数の比。正なら物）。"""
    lab = cv2.cvtColor(v.image, cv2.COLOR_RGB2LAB) >> 3
    at = (lab[..., 0].astype(np.int32) * 32 + lab[..., 1]) * 32 + lab[..., 2]
    edge = 0.01 * v.span
    share = []
    for where in (v.far > edge, (v.far < -edge) & (v.far > -0.2 * v.span)):
        h = np.bincount(at[where], minlength=32**3).reshape(32, 32, 32).astype(np.float32)
        for axis in range(3):
            h = (np.roll(h, 1, axis) + 2 * h + np.roll(h, -1, axis)) / 4
        share.append(h.ravel() / max(h.sum(), 1) + 1e-6)
    return np.log(share[0] / share[1])[at]


def _mend(looks: list[Look], prisms: list[Prism], sheets: list, size: float, good: np.ndarray) -> list[int]:
    """ほかの写真からは物があるはずなのに切り抜きから漏れている所を、色が物の色なら切り抜きに足す。足した写真の番号を返す。

    輪郭は「どの写真でも物の中」の所だけを残して作るので、1 枚の切り抜きの漏れが、そのまま立体の欠けになる。
    陰などで色が物の色と言えない所も、ほかの 2 枚以上の縁が同じ輪郭を示していれば足す（1 枚からしか見えないくぼみの所は、
    ほかの写真の範囲の重なりの端が 1 枚ずつばらばらの縁でできるので、足されない）。
    """
    if good.sum() < 4:
        return []
    step = size / 400
    each = []
    for p, (a, b) in zip(prisms, sheets):
        shape = tuple(np.ceil((b - a) / step).astype(int) + 1)
        each.append((a, shape, [_hull([v], p.frame, p.low, p.high, a, step, shape) for v in looks]))
    changed = []
    for i, v in enumerate(looks):
        rest, vouched = [], []
        for p, (a, shape, phi) in zip(prisms, each):
            others = np.array([f for k, f in enumerate(phi) if k != i and good[k]])
            most = others.min(0)
            if not (loops := _loops(most, a, step, size)):
                continue
            rest.append(replace(p, loops=loops))
            touch = ((np.abs(others) < 0.003 * size).sum(0) >= 2)
            rim = (most > 0) & (most < 1.6 * step)
            n, label = cv2.connectedComponents(((most > 0) & (phi[i] < -0.003 * size)).astype(np.uint8))
            sure = np.zeros(shape, np.uint8)
            for k in range(1, n):
                here = label == k
                if here.sum() > 12 and (edge := here & rim).sum() > 6 and touch[edge].mean() > 0.35:
                    sure |= cv2.dilate(here.astype(np.uint8), np.ones((9, 9), np.uint8))
            if sure.any() and (loops := _loops(np.where(sure > 0, most, -step), a, step, size)):
                vouched.append(replace(p, loops=loops))
        if not rest or not good[i]:  # 位置の合っていない写真は、足す所も間違える
            continue
        thin = max(1, int(0.002 * v.span))
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * thin + 1,) * 2)
        lost = cv2.morphologyEx(draw(v, rest) & (1 - v.mask), cv2.MORPH_OPEN, kernel)
        if not lost.any():
            continue
        odds = _odds(v)
        n, label, stats, _ = cv2.connectedComponentsWithStats(lost)
        add = np.zeros_like(lost)
        for k in range(1, n):
            here = label == k
            if stats[k, cv2.CC_STAT_AREA] > 4 * thin**2 and (odds[here] > 0).mean() > 0.6 and np.median(odds[here]) > 0.7:
                add |= (here & (cv2.blur(odds, (3, 3)) > 0)).astype(np.uint8)
        if vouched:
            add |= lost & draw(v, vouched)
        if add.any():
            m = cv2.morphologyEx(v.mask | add, cv2.MORPH_CLOSE, kernel)
            v.mask, v.far = m, signed(m)
            changed.append(i)
    return changed


def _slots(looks: list[Look], p: Prism, low: np.ndarray, step: float, shape: tuple[int, int], size: float, good: np.ndarray) -> np.ndarray | None:
    """外形の線には現れない、細くて深い切れ込みの範囲。

    平らな端の面を、どの写真からも同じ位置に重ねて見る。面の上の点はどの写真でも面の色だが、切れ込みの所には側面や奥の机が
    見える。印刷も面の色ではないので、外周につながっている所だけを選ぶ。
    """
    middle = np.vstack(p.loops).mean(0)
    best = None
    for z in (p.high, p.low):  # よく見えている方の端
        toward = p.frame[:, 2] * (1 if z == p.high else -1)
        spot = p.frame @ np.r_[middle, z]
        slant = []
        for v in looks:
            way = -v.r.T @ v.t - spot
            slant.append(way @ toward / np.linalg.norm(way))
        slant = np.where(good, slant, 0)
        if best is None or np.sort(slant)[-3:].sum() > np.sort(best[1])[-3:].sum():
            best = z, slant
    z, slant = best
    if (slant > 0.35).sum() < 3:
        return None
    x, y = np.meshgrid(low[0] + step * np.arange(shape[0]), low[1] + step * np.arange(shape[1]), indexing="ij")
    face = np.c_[x.ravel(), y.ravel(), np.full(x.size, z)] @ p.frame.T
    body = _raster(p.loops, low, step, shape) > 0
    # 外側は、いちばん近い内側の点の色で埋める（細い所でも、まわりの色が自分の色になるように）
    _, ids = cv2.distanceTransformWithLabels((~body).astype(np.uint8), cv2.DIST_L2, 5, labelType=cv2.DIST_LABEL_PIXEL)
    inside = np.flatnonzero(body)
    source = np.zeros(ids.max() + 1, np.int64)
    source[ids.ravel()[inside]] = inside
    source = source[ids]
    reach = max(4, int(0.02 * size / step))
    vote, total = np.zeros(shape), 0.0
    for v, c in zip(looks, slant):
        if c < 0.35:
            continue
        uv = (v.put(face)[0] - 0.5).astype(np.float32).reshape(*shape, 2)
        flat = cv2.remap(cv2.cvtColor(v.image, cv2.COLOR_RGB2LAB), uv[..., 0], uv[..., 1], cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
        full = flat.reshape(-1, 3)[source]
        near = np.stack([cv2.medianBlur(full[..., k].copy(), 2 * reach + 1) for k in range(3)], -1).astype(np.float32)
        d = np.full(shape, np.inf)
        for i in (-reach, 0, reach):  # まわりのどれかの面の色と同じなら、面の色（色の違う面の境目を、切れ込みと間違えない）
            for j in (-reach, 0, reach):
                d = np.minimum(d, np.linalg.norm((flat - np.roll(near, (i, j), (0, 1))) * [0.7, 1, 1], axis=2))
        vote += c * (d > max(12.0, 5 * np.median(d[body])))
        total += c
    other = body & (vote > 0.7 * total)
    room = 0.6 * (p.high - p.low) / step  # 高さより広い切れ込みは、外形の線に現れる
    r = max(1, int(room))
    if 2 * r + 1 < min(shape):
        core = cv2.distanceTransform(other.astype(np.uint8), cv2.DIST_L2, 5) > r
        if core.any():
            other &= cv2.distanceTransform((~core).astype(np.uint8), cv2.DIST_L2, 5) > r + 1
    other = cv2.morphologyEx(other.astype(np.uint8), cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    n, label, stats, _ = cv2.connectedComponentsWithStats(other, connectivity=4)
    outer = cv2.dilate((~body).astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
    keep = np.zeros(n, bool)
    for k in range(1, n):
        here = label == k
        if stats[k, cv2.CC_STAT_AREA] * step**2 < (0.006 * size) ** 2:
            continue
        inward = cv2.distanceTransform(body.astype(np.uint8), cv2.DIST_L2, 5)[here].max() * step
        keep[k] = (here & outer).any() and inward > 0.006 * size  # 外周の縁に沿った細い帯は、縁の丸みや陰
    return keep[label] if keep.any() else None


def gaps(looks: list[Look], prisms: list[Prism]) -> np.ndarray:
    """写真ごとの、外形の線のずれの (平均, 98 % 点)。物の大きさに対する %。"""

    def one(v: Look) -> tuple[float, float]:
        have = draw(v, prisms)
        if not have.any():
            return 100.0, 100.0
        ys, xs = np.nonzero(cv2.resize(have | v.mask, None, fx=0.125, fy=0.125, interpolation=cv2.INTER_AREA) | cv2.resize(have | v.mask, None, fx=0.125, fy=0.125, interpolation=cv2.INTER_NEAREST))
        near = np.s_[max(8 * ys.min() - 24, 0) : 8 * ys.max() + 32, max(8 * xs.min() - 24, 0) : 8 * xs.max() + 32]
        have, want = have[near], v.mask[near]
        a, b = (np.vstack(cv2.findContours(m, cv2.RETR_LIST, cv2.CHAIN_APPROX_NONE)[0])[:, 0] for m in (have, want))
        e, f = (np.abs(signed(m))[q[:, 1], q[:, 0]] for m, q in ((want, a), (have, b)))
        return 100 * (e.mean() + f.mean()) / 2 / v.span, 100 * max(np.percentile(e, 98), np.percentile(f, 98)) / v.span

    with ThreadPoolExecutor(4) as pool:
        return np.array(list(pool.map(one, looks)))


def _steepness(v: Look) -> np.ndarray:
    """画素ごとの、明るさや色の境目らしさ（0〜1）。"""
    im = cv2.GaussianBlur(v.image, (0, 0), 1.5).astype(np.float32)
    g = np.sqrt(sum(cv2.Scharr(im, cv2.CV_32F, *d) ** 2 for d in ((1, 0), (0, 1))).max(2))
    usual = float(np.median(g[v.mask > 0])) + 1e-3
    return g / (g + 4 * usual)


def _inside(looks: list[Look], prisms: list[Prism], size: float) -> list[Prism]:
    """外形の線に出ない縁（台の上に乗った部分など）を、写真の中に見える明るさの境目に合わせる。

    端の高さと輪郭のずらし方を少しずつ変えて、見えている全部の写真で境目に重なるものを選ぶ。1 枚だけの模様や影には引かれない。
    """
    steep = [_steepness(v) for v in looks]
    eyes = [-v.r.T @ v.t for v in looks]
    step = size / 400
    solids = []
    for p in prisms:
        c = np.vstack(p.loops)
        low = c.min(0) - 2 * step
        shape = tuple(np.ceil((c.max(0) - low) / step).astype(int) + 3)
        solids.append((p, low, _raster(p.loops, low, step, shape)))

    def hidden(x: np.ndarray, eye: np.ndarray) -> np.ndarray:
        way = eye - x
        way /= np.linalg.norm(way, axis=1, keepdims=True)
        out = np.zeros(len(x), bool)
        for far in np.linspace(0.012, 1.2, 80) * size:
            y = x + way * far
            for p, low, body in solids:
                q = y @ p.frame
                ij = np.round((q[:, :2] - low) / step).astype(int)
                ok = (q[:, 2] > p.low) & (q[:, 2] < p.high) & (ij >= 0).all(1) & (ij < body.shape).all(1)
                out[ok] |= body[ij[ok, 0], ij[ok, 1]] > 0
        return out

    slides = np.linspace(-0.02, 0.02, 41) * size
    heights = np.linspace(-0.03, 0.03, 31) * size
    made = []
    for p in prisms:
        c, out = np.vstack(p.loops), _outward(p.loops)
        pick = np.arange(0, len(c), max(1, len(c) // 500))
        best = None
        for e, z in enumerate((p.low, p.high)):
            x = np.c_[c[pick] - out[pick] * 0.002 * size, np.full(len(pick), z)] @ p.frame.T
            face = p.frame[:, 2] * (1 if e else -1)
            see = np.array([np.zeros(len(pick), bool) if ((eye - x.mean(0)) @ face) <= 0.1 * np.linalg.norm(eye - x.mean(0)) else ~hidden(x + face * 0.004 * size, eye) for eye in eyes])
            if (see.sum(0) >= 3).mean() < 0.6:
                continue
            total = np.zeros((len(heights), len(pick), len(slides)), np.float32)
            for v, g, ok in zip(looks, steep, see):
                at = np.flatnonzero(ok)
                if not len(at):
                    continue
                flat = c[pick[at], None] + out[pick[at], None] * slides[None, :, None]
                for h, dz in enumerate(heights):
                    y = np.concatenate([flat, np.full((*flat.shape[:2], 1), z + dz)], 2).reshape(-1, 3) @ p.frame.T
                    uv = (v.put(y)[0] - 0.5).astype(np.float32).reshape(len(at), len(slides), 2)
                    total[h, at] += cv2.remap(g, uv[..., 0], uv[..., 1], cv2.INTER_LINEAR)
            total /= np.maximum(see.sum(0), 1)[None, :, None]
            total -= 0.05 * (np.abs(slides) / slides[-1])[None, None]
            score = total.max(2).mean(1) - 0.02 * np.abs(heights) / heights[-1]
            h = int(score.argmax())
            if best is None or score[h] > best[0]:
                best = score[h], e, h, total[h], total[len(heights) // 2, :, len(slides) // 2].mean()
        if best is None or best[0] < best[4] + 0.03:
            made.append(p)
            continue
        _, e, h, total, _ = best
        loops, at = [], np.cumsum([0, *map(len, p.loops)])
        for q, o, i, j in zip(p.loops, np.split(out, at[1:-1]), at[:-1], at[1:]):
            mine = np.flatnonzero((pick >= i) & (pick < j))
            if len(mine) < 8:
                loops.append(q)
                continue
            cost = -np.vstack([total[mine]] * 3)  # 輪は閉じているので、3 周分つないで真ん中を使う
            jump = 0.15 * np.abs(np.arange(41)[:, None] - np.arange(41))
            back = np.zeros(cost.shape, int)
            for k in range(1, len(cost)):
                every = cost[k - 1][None] + jump
                back[k] = every.argmin(1)
                cost[k] += every.min(1)
            path = [int(cost[-1].argmin())]
            for k in range(len(cost) - 1, 0, -1):
                path.append(int(back[k][path[-1]]))
            path = np.array(path[::-1])[len(mine) : 2 * len(mine)]
            m = np.interp(np.arange(i, j), pick[mine], slides[path], period=j - i)
            m = np.convolve(np.r_[m[-3:], m, m[:3]], np.ones(7) / 7, "valid")
            loops.append(q + o * m[:, None])
        ends = [p.low, p.high]
        ends[e] += float(heights[h])
        made.append(replace(p, low=ends[0], high=ends[1], loops=loops))
    return made


_SLACK = (0.010, 0.006, 0.004, 0.003, 0.003, 0.002, 0.002, 0.0015, 0.0015, 0.0015)  # 輪郭を、写真の範囲より外へ許す幅
_SCALE = (40, 25, 15, 10, 6)  # カメラを合わせるとき、これより大きいずれは信用を下げる（物の大きさの 1/1000）
_ROUGH = 5  # 個数を決めるまでの反復の数


class _Fit:
    """決めた数の押し出し立体を、写真に合わせていく。"""

    def __init__(self, looks, picked, grid, turn, low, high, floor, say):
        self.looks, self.say = [replace(v) for v in looks], say
        self.size = float((high - low).max())
        self.prisms, self.sheets, self.done = [], [], 0
        for axis, i, j in picked:
            flat = [(axis + 1) % 3, (axis + 2) % 3]
            self.prisms.append(Prism(turn[:, [*flat, axis]], float(low[axis] + i * grid.step), float(low[axis] + j * grid.step), []))
            self.sheets.append((low[flat] - 0.03 * self.size, high[flat] + 0.03 * self.size))
        down = [p for p in self.prisms if p.frame[2, 2] > 0.9]
        if floor and down:  # 机に置いた物なので、いちばん下の面は机に着いている
            min(down, key=lambda p: p.low).low = 0.0  # 机の高さは見積もりなので、この後の合わせ込みで動く
        self.trust = np.ones(len(looks))
        self.good = self.trust > 0
        self.gaps = np.full((len(looks), 2), 100.0)

    def run(self, until: int) -> bool:
        size = self.size
        for turn_no in range(self.done, until):
            step = size / (600 if turn_no < _ROUGH else 1100)
            mended = []
            if turn_no in (3, _ROUGH, _ROUGH + 2):
                _reseat(self.looks, self.prisms, size)
                mended = _mend(self.looks, self.prisms, self.sheets, size, self.good)
            moved = _refine(self.looks, self.prisms, self.trust, size, _SCALE[min(turn_no, len(_SCALE)) - 1], (0.01 if turn_no < _ROUGH else 0.004) * size) if turn_no else None
            good = self.trust > 0.3 if turn_no < len(_SLACK) - 2 else self.good
            used = [v for v, w in zip(self.looks, good) if w]
            fresh = mended or turn_no in (_ROUGH, _ROUGH + 2) or not np.array_equal(good, self.good)  # カメラが正確になった所と、使う写真が変わった所で、前に削った跡を残さず作り直す
            self.good = good
            for k, (p, (a, b)) in enumerate(zip(self.prisms, self.sheets)):
                shape = tuple(np.ceil((b - a) / step).astype(int) + 1)
                phi = _hull(used, p.frame, p.low, p.high, a, step, shape) + _SLACK[turn_no] * size
                if moved is not None and not fresh:
                    phi = np.minimum(phi, signed(_raster(moved[k], a, step, shape)) * step)
                p.loops = _loops(phi.astype(np.float32), a, step, size)
                if turn_no >= _ROUGH + 1 and p.loops and (cut := _slots(self.looks, p, a, step, shape, size, self.good)) is not None:
                    phi = np.minimum(phi, -signed(cut.astype(np.uint8)) * step)
                p.loops = _loops(cv2.GaussianBlur(phi.astype(np.float32), (0, 0), 0.8), a, step, size)
            keep = [k for k, p in enumerate(self.prisms) if p.loops and p.high - p.low > 0.004 * size]
            self.prisms, self.sheets = [self.prisms[k] for k in keep], [self.sheets[k] for k in keep]
            if not keep:
                return False
            self.gaps = g = gaps(self.looks, self.prisms)
            self.trust = 1 / (1 + (g[:, 0] / max(1.5 * np.median(g[:, 0]), 0.1)) ** 4) if turn_no > 0 else self.trust
            self.done = turn_no + 1
            self.say(f"  {turn_no} {[self.looks[k].number for k in mended]} {len(self.prisms)} {g[:, 0].round(2).tolist()} {[(round(float(p.low / size), 4), round(float(p.high / size), 4)) for p in self.prisms]}")
        return True

    def prune(self) -> None:
        """無くても写真とのずれが増えない立体（ほかの立体の中に埋まったものなど）を除く。"""
        good = self.trust > 0.3
        for k in sorted(range(len(self.prisms)), key=lambda k: self.prisms[k].high - self.prisms[k].low):
            rest = [p for i, p in enumerate(self.prisms) if i != k and p is not None]
            if len(rest) and self.prisms[k] is not None:
                g = gaps(self.looks, rest)
                if (g[good, 0] < 1.05 * self.gaps[good, 0] + 0.03).all():
                    self.prisms[k], self.gaps = None, g
        keep = [k for k, p in enumerate(self.prisms) if p is not None]
        self.prisms, self.sheets = [self.prisms[k] for k in keep], [self.sheets[k] for k in keep]

    def polish(self) -> None:
        """重なった立体の、互いに隠れて決まりにくい高さと輪郭を直す。

        高さのずれと角の欠けは、打ち消し合って釣り合ってしまう。輪郭をいったん単純な形に置き換えてから合わせ直すと、
        写真に写っている細かい形だけが戻ってくる。
        """
        from _extrude import simple

        if len(self.prisms) < 2:
            return
        for rough in (4.0, 4.0, 2.0, 2.0, 1.0):
            old = [replace(v) for v in self.looks], self.prisms, self.gaps
            self.prisms = [replace(p, loops=[simple(q, self.size, rough) for q in p.loops]) for p in self.prisms]
            loops = _refine(self.looks, self.prisms, self.trust, self.size, _SCALE[-1], 0.006 * self.size)
            self.prisms = [replace(p, loops=c) for p, c in zip(self.prisms, loops)]
            self.gaps = gaps(self.looks, self.prisms)
            self.say(f"  simple {rough} {self.gaps[:, 0].round(2).tolist()} {[(round(float(p.low / self.size), 4), round(float(p.high / self.size), 4)) for p in self.prisms]}")
            if self.gaps[self.good, 0].mean() > old[2][self.good, 0].mean() + 0.04:
                self.looks, self.prisms, self.gaps = old
                break
        for k, p in enumerate(_inside([v for v, w in zip(self.looks, self.good) if w], self.prisms, self.size)):
            tried = [p if i == k else q for i, q in enumerate(self.prisms)]
            g = gaps(self.looks, tried)
            self.say(f"  inside {k} {self.gaps[:, 0].round(2).tolist()} -> {g[:, 0].round(2).tolist()} {p.low / self.size:.4f} {p.high / self.size:.4f}")
            if g[self.good, 0].mean() < self.gaps[self.good, 0].mean() + 0.03:  # 切り抜きの縁とも合っているときだけ
                self.prisms, self.gaps = tried, g
        for k in range(len(self.prisms)):  # 写真との合い方が変わらないなら、単純な輪郭のほうを選ぶ
            for rough in (6.0, 3.0, 2.0):
                p = self.prisms[k]
                tried = [replace(p, loops=[simple(q, self.size, rough) for q in p.loops]) if i == k else q for i, q in enumerate(self.prisms)]
                g = gaps(self.looks, tried)
                worse = (g - self.gaps)[self.good]
                self.say(f"  plain {k} {rough} {worse.mean(0).round(3).tolist()} {worse.max(0).round(3).tolist()}")
                if worse[:, 0].mean() < 0.006 and worse[:, 0].max() < 0.03 and worse[:, 1].max() < 0.08:
                    self.prisms, self.gaps = tried, g
                    break

    def score(self) -> float:
        return float(np.minimum(self.gaps[:, 0], 2).mean())


def build(looks: list[Look], center: np.ndarray, radius: float, floor: bool, say=lambda text: None) -> tuple[list[Prism], np.ndarray] | None:
    """(押し出し立体の組, 写真ごとに形と合っているか)。説明しきれない形なら None。looks のカメラと切り抜きも、より正確なものに書き換える。"""
    if (placed := _orient(looks, center, radius, floor)) is None:
        return None
    turn, low, high = placed
    grid = _Grid(looks, turn, low, high, floor, _CELLS)
    if (picked := _search(grid)) is None:
        return None
    best = None
    for n in range(1, len(picked) + 1):  # 少ない数から試し、はっきり良くなるときだけ増やす
        fit = _Fit(looks, picked[:n], grid, turn, low, high, floor, say)
        if fit.run(_ROUGH) and (best is None or fit.score() < 0.75 * best.score()):
            best = fit
        if best is not None and best.score() < _GOOD:
            break
    if best is None:
        return None
    best.prune()
    if len(best.prisms) > 1 and best.score() > _HOPELESS:
        return None
    if not best.run(len(_SLACK)):
        return None
    best.prune()
    best.polish()
    off = best.gaps[:, 0]
    fits = off < max(_FITS, 2.5 * float(np.median(off)))
    if fits.sum() < max(3, 0.6 * len(looks)) or off[fits].mean() > (_FITS if len(best.prisms) == 1 else _FITS_MORE):
        return None
    for v, w in zip(looks, best.looks):
        v.r, v.t, v.mask, v.far = w.r, w.t, w.mask, w.far
    return best.prisms, fits
