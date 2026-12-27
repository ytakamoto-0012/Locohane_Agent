"""写真ごとに予測した奥行きを、互いに一致するように直す。

予測した奥行きは、細かい形は正しいが、全体の縮尺や傾きが写真ごとに少しずつ違う。そのまま重ねると継ぎ目ができるので、
写真ごとにゆるい曲面（2 次式）を掛けて、(1) 別の写真から見た同じ表面が重なる、(2) 表面がどの写真の輪郭にもちょうど接する、
の両方に合わせる。
"""

from __future__ import annotations

import cv2
import numpy as np

_COUNT = 2500  # 写真 1 枚から取る点の数
_TERMS = 6
_LOOSE = np.array([0.1, 0.06, 0.06, 0.06, 0.06, 0.06])  # 補正の大きさの目安（奥行きに対する比）


def _basis(x: np.ndarray, y: np.ndarray) -> np.ndarray:
    return np.stack([np.ones_like(x), x, y, x * x, x * y, y * y], -1)


class _Sheet:
    """1 枚の写真の表面。"""

    def __init__(self, view, r, t, mask, depth):
        n, side = depth.shape[0], mask.shape[0]
        self.r, self.t, self.n, self.f = r, t, n, view.focal * n / side
        self.depth = depth.astype(np.float32)
        small = cv2.resize(mask, (n, n), interpolation=cv2.INTER_AREA)
        inner = cv2.erode(small, np.ones((3, 3), np.uint8))
        self.inner = inner if inner.sum() > 100 else small
        ys, xs = np.nonzero(small)
        self.mid, self.half = np.array([xs.mean(), ys.mean()]), max(np.ptp(xs), np.ptp(ys)) / 2
        far = cv2.distanceTransform(mask, cv2.DIST_L2, 5) - cv2.distanceTransform(1 - mask, cv2.DIST_L2, 5)
        self.line = cv2.resize(far, (n, n), interpolation=cv2.INTER_AREA).astype(np.float32) * n / side  # 輪郭までの距離（画素。内側が正）
        self.set(self.depth)

    def set(self, depth: np.ndarray) -> None:
        self.depth = depth.astype(np.float32)
        u, v = np.meshgrid(np.arange(self.n) + 0.5, np.arange(self.n) + 0.5)
        ray = np.stack([(u - self.n / 2) / self.f, (v - self.n / 2) / self.f, np.ones_like(u)], 2)
        self.ray = (ray @ self.r).astype(np.float32)
        self.eye = -self.r.T @ self.t
        p = self.ray * self.depth[..., None] + self.eye
        smooth = cv2.GaussianBlur(p.astype(np.float32), (0, 0), 1.2)
        du, dv = (cv2.Sobel(smooth, cv2.CV_32F, *k, ksize=3) for k in ((1, 0), (0, 1)))
        normal = np.cross(dv, du)
        self.normal = normal / np.maximum(np.linalg.norm(normal, axis=2, keepdims=True), 1e-12)  # カメラの方を向く
        self.points = p
        self.face = np.clip(-(self.normal * self.ray).sum(2) / np.linalg.norm(self.ray, axis=2), 0, 1)  # 正面を向いている度合い

    def terms(self, a: np.ndarray, b: np.ndarray) -> np.ndarray:
        return _basis((a - self.mid[0]) / self.half, (b - self.mid[1]) / self.half)

    def see(self, p: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        """(列, 行, 奥行き, 写真の中か)。"""
        q = p @ self.r.T + self.t
        z = np.maximum(q[:, 2], 1e-6)
        a, b = (np.floor(q[:, k] / z * self.f + self.n / 2) for k in (0, 1))
        ok = (a >= 1) & (b >= 1) & (a < self.n - 1) & (b < self.n - 1)
        return np.clip(a, 0, self.n - 1).astype(int), np.clip(b, 0, self.n - 1).astype(int), z, ok


def align(views, rs, ts, masks, depths, size: float, rounds: int = 8) -> tuple[list[np.ndarray], list[np.ndarray], float]:
    """(直した奥行き, 画素ごとの信用（0〜1）, 写真どうしの表面のずれの中央値（物の大きさに対する比）)。"""
    sheets = [_Sheet(v, r, t, m, d) for v, r, t, m, d in zip(views, rs, ts, masks, depths)]
    n = len(sheets)
    raw = [s.depth.copy() for s in sheets]
    rng = np.random.default_rng(0)
    c = np.zeros((n, _TERMS))
    gap = 1.0
    for step in range(rounds):
        near = size * (0.12 if step < 2 else 0.06 if step < 5 else 0.035)
        ata, atb = np.diag((1 / _LOOSE**2)[None].repeat(n, 0).ravel()) * 0.002, np.zeros(n * _TERMS)
        atb -= ata @ c.ravel()
        gaps = []

        def add(i: int, ai: np.ndarray, j: int | None, aj: np.ndarray | None, e: np.ndarray, w: np.ndarray) -> None:
            si, sj = np.s_[i * _TERMS : (i + 1) * _TERMS], None if j is None else np.s_[j * _TERMS : (j + 1) * _TERMS]
            w = w / _COUNT
            ata[si, si] += (ai * w[:, None]).T @ ai
            atb[si] -= (ai * w[:, None]).T @ e
            if sj is not None:
                ata[sj, sj] += (aj * w[:, None]).T @ aj
                ata[si, sj] += (ai * w[:, None]).T @ aj
                ata[sj, si] += (aj * w[:, None]).T @ ai
                atb[sj] -= (aj * w[:, None]).T @ e

        picks = []
        for s in sheets:
            ys, xs = np.nonzero(s.inner)
            k = rng.permutation(len(ys))[:_COUNT]
            picks.append((xs[k], ys[k]))
        for i, s in enumerate(sheets):
            x, y = picks[i]
            p, ray, normal = s.points[y, x], s.ray[y, x], s.normal[y, x]
            move = ray * s.depth[y, x][:, None]
            base = s.terms(x, y)
            for j, o in enumerate(sheets):
                if j == i:
                    continue
                a, b, z, ok = o.see(p)
                # (1) 同じ表面が重なる
                nj = o.normal[b, a]
                e = ((p - o.points[b, a]) * nj).sum(1)
                good = ok & (o.inner[b, a] > 0) & ((nj * normal).sum(1) > 0.5) & (np.abs(e) < near)
                if good.sum() > 20:
                    w = np.minimum(s.face[y, x], o.face[b, a])[good] / (1 + (e[good] / (0.3 * near)) ** 2)
                    mj = o.ray[b, a] * o.depth[b, a][:, None]
                    add(i, (base * (move * nj).sum(1)[:, None])[good] / size, j, -(o.terms(a, b) * (mj * nj).sum(1)[:, None])[good] / size, e[good] / size, w)
                    gaps.append(np.abs(e[good]) / size)
                # (2) 輪郭に接する。はみ出した点は戻し、輪郭の近くまで届くはずの点は届かせる。
                far = o.line[b, a]
                gx, gy = o.line[b, np.minimum(a + 1, o.n - 1)] - o.line[b, np.maximum(a - 1, 0)], o.line[np.minimum(b + 1, o.n - 1), a] - o.line[np.maximum(b - 1, 0), a]
                inward = np.c_[gx, gy] / np.maximum(np.hypot(gx, gy), 1e-6)[:, None] @ o.r[:2]
                e = far * z / o.f
                angle = np.floor(np.arctan2(b - o.mid[1], a - o.mid[0]) / np.pi * 36).astype(int) % 72
                touch = np.zeros(len(e), bool)
                order = np.argsort(e)
                first = np.unique(angle[order], return_index=True)[1]
                touch[order[first]] = True
                # 表面が輪郭に接する所では、面はその写真から見て真横を向いている。
                side = np.abs((normal * (p - o.eye)).sum(1)) / np.linalg.norm(p - o.eye, axis=1) < 0.35
                use = ok & (((e < 0) & (e > -near)) | (touch & side & (e < near)))
                if use.any():
                    w = np.where(e < 0, 1.0, 8.0)[use] / (1 + (e[use] / (0.3 * near)) ** 2)
                    add(i, (base * (move * inward).sum(1)[:, None])[use] / size, None, None, e[use] / size, w)
        c = c + np.linalg.solve(ata + 1e-9 * np.eye(len(ata)), atb).reshape(n, _TERMS)
        for s, d, k in zip(sheets, raw, c):
            u, v = np.meshgrid(np.arange(s.n), np.arange(s.n))
            s.set(d * np.exp(np.clip(s.terms(u, v) @ k, -0.5, 0.5)))
        gap = float(np.median(np.concatenate(gaps))) if gaps else 1.0
    return [s.depth for s in sheets], [_trust(i, sheets, size) for i in range(n)], gap


def _trust(i: int, sheets: list[_Sheet], size: float) -> np.ndarray:
    """画素ごとの奥行きの信用。ほかの写真の表面と一致すれば 1、食い違えば小さく、ほかの写真に写っていなければ中くらい。"""
    s = sheets[i]
    ys, xs = np.nonzero(s.inner)
    p, normal = s.points[ys, xs], s.normal[ys, xs]
    agree, against = np.zeros(len(p), np.float32), np.zeros(len(p), np.float32)
    for j, o in enumerate(sheets):
        if j == i:
            continue
        a, b, z, ok = o.see(p)
        toward = -((p - o.eye) * normal).sum(1) / np.linalg.norm(p - o.eye, axis=1)  # この面が、もう 1 枚の写真の方を向いている度合い
        e = np.abs(((p - o.points[b, a]) * o.normal[b, a]).sum(1)) / size
        behind = (z - o.depth[b, a]) / size  # 正なら、もう 1 枚で見えている面より奥（遠ければ、手前の物に隠れているだけ）
        w = ok * np.clip(toward / 0.5, 0, 1) * (o.inner[b, a] > 0)
        agree += w * np.exp(-((e / 0.015) ** 2))
        against += w * (e > 0.03) * (behind < 0.18)
        against += ok * (o.line[b, a] < -0.02 * o.half) * 2.0  # 輪郭の外
    out = np.zeros(s.depth.shape, np.float32)
    out[ys, xs] = (0.15 + agree) / (0.3 + agree + 2 * against)
    return cv2.GaussianBlur(out, (0, 0), 1.5) * (s.inner > 0)
