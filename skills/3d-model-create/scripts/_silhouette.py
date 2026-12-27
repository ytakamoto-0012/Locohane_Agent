"""写真が少なく、向きが離れているときのカメラの位置。物の輪郭がすべて 1 つの立体で説明できるように合わせる。

写真どうしに共通の模様が無くても使える。予測したカメラを出発点にして、残った数度・数 % のずれを輪郭で直す。
カメラは x = R X + t（X は右手系）、画素 = f・x/z + 画像の中心。
"""

from __future__ import annotations

import cv2
import numpy as np
from scipy.optimize import least_squares

_DEPTHS = 48  # 1 本の視線の上で調べる点の数
_RAYS = 90  # 1 枚の写真から出す視線の数


class Outline:
    """輪郭までの符号付きの距離（内側が正。単位は、写っている物の大きさ）。"""

    def __init__(self, mask: np.ndarray, origin, k: float, size: tuple[int, int], focal: float):
        """mask は切り抜いた白黒画像（0 か 1）。元の画素 = mask の画素 / k + origin。focal は画素。"""
        inside = cv2.distanceTransform(mask, cv2.DIST_L2, 5) - cv2.distanceTransform(1 - mask, cv2.DIST_L2, 5)
        ys, xs = np.nonzero(mask)
        self.span = float(max(np.ptp(xs), np.ptp(ys)))
        self.mask, self.map = mask, inside.astype(np.float32) / self.span
        self.origin, self.k, self.size, self.focal = np.array(origin, float), k, np.array(size, float), focal
        outline = max(cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)[0], key=cv2.contourArea)[:, 0]
        self.rays = self.normal(outline[np.linspace(0, len(outline) - 1, _RAYS).astype(int)] / k + self.origin)
        self.center = self.normal(np.array([(xs.min() + xs.max()) / 2, (ys.min() + ys.max()) / 2]) / k + self.origin)
        self.angle = self.span / k / focal  # 物の大きさ / 距離

    def normal(self, uv: np.ndarray) -> np.ndarray:
        """画素 → 焦点距離 1 の座標。"""
        return (np.asarray(uv, float) - self.size / 2) / self.focal

    def at(self, xyz: np.ndarray, r: np.ndarray, t: np.ndarray) -> np.ndarray:
        """点を写した所の、輪郭までの距離。"""
        q = xyz.reshape(-1, 3) @ r.T + t
        uv = (q[:, :2] / np.maximum(q[:, 2:], 1e-3) * self.focal + self.size / 2 - self.origin) * self.k
        h, w = self.map.shape
        x, y = np.clip(uv[:, 0], -3 * w, 4 * w), np.clip(uv[:, 1], -3 * h, 4 * h)
        cx, cy = np.clip(x, 0, w - 1.001), np.clip(y, 0, h - 1.001)
        a, b = cx.astype(int), cy.astype(int)
        u, v, m = cx - a, cy - b, self.map
        value = (m[b, a] * (1 - u) + m[b, a + 1] * u) * (1 - v) + (m[b + 1, a] * (1 - u) + m[b + 1, a + 1] * u) * v
        value = np.where(q[:, 2] > 1e-3, value - np.hypot(x - cx, y - cy) / self.span, -1.0)  # カメラの後ろ
        return np.maximum(value, -1.0).reshape(xyz.shape[:-1])  # 切り抜きの外は、はみ出した分だけ遠い


def pose(v: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    return cv2.Rodrigues(np.asarray(v[:3], float))[0], np.asarray(v[3:6], float)


def _along(line: Outline, v: np.ndarray, radius: float) -> np.ndarray:
    """輪郭の上を通る視線の上の点。"""
    r, t = pose(v)
    z = np.linspace(max(t[2] - radius, 0.05 * t[2]), t[2] + radius, _DEPTHS)
    return (np.c_[line.rays, np.ones(_RAYS)][:, None] * z[None, :, None] - t) @ r


class Misfit:
    """輪郭の上を通る視線が、ほかの写真の物の範囲をどれだけ外れるか（視線ごと。0 なら矛盾が無い）。

    正しいカメラなら、輪郭に接する視線の上には物の表面の点があり、その点はどの写真でも物の範囲の中に写る。
    カメラを 1 台ずつ動かしても、変わる所だけ計算し直せるように、組ごとの値を覚えておく。
    """

    def __init__(self, cams: np.ndarray, lines: list[Outline], radius: float):
        self.lines, self.radius, self.n = lines, radius, len(lines)
        self.poses = [pose(c) for c in cams]
        self.xyz = [_along(lines[i], cams[i], radius) for i in range(self.n)]
        self.v = np.ones((self.n, self.n, _RAYS, _DEPTHS), np.float32)
        for i in range(self.n):
            for j in range(self.n):
                if i != j:
                    self.v[i, j] = lines[j].at(self.xyz[i], *self.poses[j])

    def value(self) -> np.ndarray:
        return np.minimum(self.v.min(1).max(2), 0.0)

    def pairs(self) -> np.ndarray:
        """i 番の輪郭が、j 番の写真の物の範囲をどれだけ外れるか（正の値。2 枚ずつの比較なので、ほかの写真の間違いに影響されない）。"""
        return -np.minimum(self.v.max(3), 0.0).mean(2)

    def moved(self, k: int, cam: np.ndarray) -> np.ndarray:
        """k 番のカメラだけを cam にしたときの値。"""
        v, p = self.v.copy(), pose(cam)
        xyz = _along(self.lines[k], cam, self.radius)
        for j in range(self.n):
            if j != k:
                v[k, j] = self.lines[j].at(xyz, *self.poses[j])
                v[j, k] = self.lines[k].at(self.xyz[j], *p)
        return np.minimum(v.min(1).max(2), 0.0)


def settle(cams: np.ndarray, lines: list[Outline], radius: float, known=()) -> tuple[np.ndarray, np.ndarray]:
    """向きはそのままにして、物の中心が輪郭の真ん中に来るようにカメラをずらし、物までの距離を探す（原点は物の中心）。

    予測したカメラは、向きに比べて距離が大きく外れることがある。写真 2 枚ずつの組で比べるので、1 枚だけ切り抜きを
    間違えていても、ほかの写真は影響を受けない。(カメラ, 写真ごとの合い方（0 が最良、-1 が最悪）) を返す。
    known の写真は、位置が分かっているので動かさない。
    """
    cams = cams.copy()
    for k, (c, v) in enumerate(zip(cams, lines)):
        if k not in known:
            c[3:] = np.r_[v.center, 1.0] * c[5]

    def fit(field, k, cam):
        p, xyz = pose(cam), _along(lines[k], cam, radius)
        out = [np.minimum(lines[j].at(xyz, *field.poses[j]).max(1), 0).mean() + np.minimum(lines[k].at(field.xyz[j], *p).max(1), 0).mean() for j in range(len(cams)) if j != k]
        return float(np.median(out)) + 0.3 * float(np.mean(out))

    good = np.zeros(len(cams))
    for step in (0.12, 0.12, 0.04, 0.015):
        for k in range(len(cams)):
            if k in known:
                continue
            field = Misfit(cams, lines, radius)
            tries = [np.r_[cams[k, :3], cams[k, 3:] * np.exp(step * a)] for a in range(-5, 6)]
            score = [fit(field, k, c) - 0.002 * abs(a) for a, c in zip(range(-5, 6), tries)]
            cams[k], good[k] = tries[int(np.argmax(score))], max(score) / 2.6
    return cams, good


def refine(cams: np.ndarray, lines: list[Outline], radius: float, rounds: int = 15, hold=1.0, only: int | None = None) -> tuple[np.ndarray, np.ndarray]:
    """カメラを、輪郭がどの写真とも矛盾しないように直す（原点は物の中心）。(カメラ, 写真ごとの輪郭のずれの平均) を返す。

    hold は、はじめのカメラから離れることへの重み（写真ごとでもよい）。輪郭だけでは決まらない向きがあるので、縛らないと間違った向きへ動く。
    only を渡すと、その写真のカメラだけを動かす。
    """
    n = len(cams)
    size0 = float(np.linalg.norm(cams[0, 3:]))
    start = cams.ravel().copy()
    free = np.arange(6 * n) if only is None else np.arange(6 * only, 6 * only + 6)

    def full(w):
        v = start.copy()
        v[free] = w
        return v

    def soft(e, scale):  # 切り抜きの間違いに引っ張られないようにする
        return scale * np.sqrt(np.log1p((e / scale) ** 2)) * np.sign(e)

    def outline(v):
        return soft(v, 0.02).ravel() * 100 / np.sqrt(_RAYS)

    def rest(c):
        far = (c - cams) / np.r_[np.full(3, 0.1), np.full(3, 0.1 * size0)]
        k = np.broadcast_to(hold, n)[:, None]
        far = np.where(k > 1, far, soft(far, 1.0)) * k  # 位置の分かっているカメラは、大きく外れるほど強く引き戻す
        return np.r_[far.ravel(), 10 * (np.linalg.norm(c[0, 3:]) / size0 - 1)]  # 縮尺は決まらないので固定する

    def res(w):
        c = full(w).reshape(n, 6)
        return np.r_[outline(Misfit(c, lines, radius).value()), rest(c)]

    def jac(w):
        v = full(w)
        c = v.reshape(n, 6)
        field = Misfit(c, lines, radius)
        a, b = outline(field.value()), rest(c)
        J = np.zeros((len(a) + len(b), len(free)))
        for at, k in enumerate(free):
            d = 3e-4 * (size0 if k % 6 >= 3 else 1.0)
            w = v.copy()
            w[k] += d
            moved = w.reshape(n, 6)
            J[: len(a), at] = (outline(field.moved(k // 6, moved[k // 6])) - a) / d
            J[len(a) :, at] = (rest(moved) - b) / d
        return J

    c = full(least_squares(res, start[free], jac=jac, x_scale="jac", max_nfev=rounds).x).reshape(n, 6)
    return c, -Misfit(c, lines, radius).value().mean(1)
