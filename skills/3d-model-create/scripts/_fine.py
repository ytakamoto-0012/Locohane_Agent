"""切り抜きの縁を、元の写真の細かさで取り直す。

切り抜き専用のモデルの答えは 256 x 256 の粗い絵なので、そのままでは物の長さの 0.5 % ほどの細かさしか無く、小さい角や細い
切れ込みが消える。縁の近くの色だけを見て（guided filter）、色の境目まで縁を動かす。色の差が無い所は、元の縁のまま残る。
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import cv2
import numpy as np

SIDE = 2016
_STEPS = ((0.012, 0.014), (0.006, 0.007), (0.003, 0.003))  # (色を見る範囲, 縁を動かしてよい幅)。物の大きさに対する比


@dataclass
class Look:
    """1 枚の写真。画素は、物を真ん中に置いた画像（_predict.View）を細かくしたもの。"""

    number: int
    r: np.ndarray
    t: np.ndarray
    focal: float
    mask: np.ndarray
    far: np.ndarray  # 縁までの距離（内側が正。画素）
    span: float  # 写っている物の大きさ（画素）
    image: np.ndarray | None = None
    firm: bool = False  # カメラの位置が机の模様から決まっている

    def put(self, p: np.ndarray, r=None, t=None) -> tuple[np.ndarray, np.ndarray]:
        q = p @ (self.r if r is None else r).T + (self.t if t is None else t)
        z = np.maximum(q[:, 2], 1e-6)
        return q[:, :2] / z[:, None] * self.focal + self.mask.shape[0] / 2, z

    def off(self, uv: np.ndarray) -> np.ndarray:
        """縁までの距離（内側が正。画素）。"""
        return sample(self.far, uv)


def sample(image: np.ndarray, uv: np.ndarray) -> np.ndarray:
    n = 30000
    pad = -len(uv) % n
    m = np.vstack([uv, np.zeros((pad, 2))]).astype(np.float32).reshape(-1, n, 2) - 0.5
    c = np.clip(m, 0, image.shape[0] - 1)
    return (cv2.remap(image, c[..., 0], c[..., 1], cv2.INTER_LINEAR) - np.linalg.norm(m - c, axis=2)).reshape(-1)[: len(uv)]


def signed(m: np.ndarray) -> np.ndarray:
    d = cv2.distanceTransform(m, cv2.DIST_L2, 5) - cv2.distanceTransform(1 - m, cv2.DIST_L2, 5)
    return (d - np.sign(d) * 0.5).astype(np.float32)


def _guided(image: np.ndarray, p: np.ndarray, r: int, eps: float = 1e-4) -> np.ndarray:
    """p を、image の色の境目に沿わせてならす。"""

    def mean(a):
        return cv2.blur(a, (2 * r + 1, 2 * r + 1), borderType=cv2.BORDER_REFLECT)

    mi, mp = mean(image), mean(p)
    cov = mean(image * p[..., None]) - mi * mp[..., None]
    s = np.empty((*p.shape, 3, 3), np.float32)
    for i in range(3):
        for j in range(i, 3):
            s[..., i, j] = s[..., j, i] = mean(image[..., i] * image[..., j]) - mi[..., i] * mi[..., j]
    s += np.eye(3, dtype=np.float32) * eps
    a = np.linalg.solve(s, cov[..., None])[..., 0]
    return (mean(a) * image).sum(-1) + mean(mp - (a * mi).sum(-1))


def sharpen(image: np.ndarray, mask: np.ndarray) -> np.ndarray:
    """image（RGB）と同じ大きさの切り抜き mask の縁を、色の境目に合わせる。"""
    ys, xs = np.nonzero(mask)
    size = max(np.ptp(xs), np.ptp(ys))
    pad = int(0.06 * size) + 4
    y0, x0 = max(ys.min() - pad, 0), max(xs.min() - pad, 0)
    y1, x1 = ys.max() + pad + 1, xs.max() + pad + 1
    part, m = image[y0:y1, x0:x1].astype(np.float32) / 255, mask[y0:y1, x0:x1].copy()
    for reach, band in _STEPS:
        d = signed(m)
        soft = _guided(part, m.astype(np.float32), max(2, int(reach * size)))
        m = np.where(np.abs(d) < max(2, band * size), soft > 0.5, d > 0).astype(np.uint8)
    n, label, stats, _ = cv2.connectedComponentsWithStats(m)
    out = np.zeros_like(mask)
    out[y0:y1, x0:x1] = label == 1 + int(stats[1:, cv2.CC_STAT_AREA].argmax()) if n > 1 else m
    return out


def looks(rig, photos: dict[int, np.ndarray]) -> list[Look]:
    """rig の写真を、細かい切り抜きにしたもの。photos は写真の番号ごとの元の写真。"""

    def one(k: int) -> Look:
        v, m = rig.views[k], rig.masks[k]
        zoom = SIDE / m.shape[0]
        image = cv2.warpPerspective(photos[v.number], np.diag([zoom, zoom, 1.0]) @ v.warp, (SIDE, SIDE), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
        rough = (cv2.resize(m.astype(np.float32), (SIDE, SIDE), interpolation=cv2.INTER_LINEAR) > 0.5).astype(np.uint8)
        fine = sharpen(image, rough)
        ys, xs = np.nonzero(fine)
        return Look(v.number, rig.r[k].copy(), rig.t[k].copy(), v.focal * zoom, fine, signed(fine), float(max(np.ptp(xs), np.ptp(ys))), image, k in getattr(rig, "known", ()))

    with ThreadPoolExecutor(4) as pool:
        return list(pool.map(one, range(len(rig.views))))
