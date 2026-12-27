"""切り抜きの選び直し。1 枚の写真で物の一部が抜けたり、後ろの別の物が入ったりしても、ほかの写真から分かる形と比べて見つける。

1 枚の間違いは、その写真だけでなく立体全体を削ってしまう（どの写真でも物の中に写る所だけが残るため）。
"""

from __future__ import annotations

import cv2
import numpy as np

import _silhouette

_CELLS = 110
_MISSING = 0.3  # 足りない分の重み。輪郭だけで作った立体は実物より太るので、はみ出しほどは当てにならない
_BETTER = 0.05  # これより良くならなければ替えない
_DOUBT = 0.003  # 輪郭のずれがこれより大きい写真の切り抜きを疑う（正しい切り抜きだけなら 0.002 以下だった）
_SUSPECTS, _ROUNDS = 2, 3  # 一度に疑う写真の数と、替える回数
_EXTRA = 0.02  # 切り落とすはみ出しの太さの下限（物の大きさに対する比）


def _signed(m: np.ndarray) -> np.ndarray:
    small = cv2.resize(m * 255, (m.shape[1] // 2, m.shape[0] // 2), interpolation=cv2.INTER_AREA)
    small = (small > 127).astype(np.uint8)
    return (cv2.distanceTransform(small, cv2.DIST_L2, 5) - cv2.distanceTransform(1 - small, cv2.DIST_L2, 5)).astype(np.float32)


class _Looks:
    """格子の点を、写真ごとに写した所。"""

    def __init__(self, views, rs, ts, masks, center, radius):
        half = radius * 1.2
        step = 2 * half / 64
        axis = np.arange(-half, half + step, step)
        p = center + np.stack(np.meshgrid(axis, axis, axis, indexing="ij"), -1).reshape(-1, 3)
        self._set(views, rs, ts, p, step)
        near = np.sort([self.inside(i, m) for i, m in enumerate(masks)], 0)[min(1, len(masks) - 1)] > -step
        q = p[near] if near.any() else p
        low, high = q.min(0) - step, q.max(0) + step
        # 平たい物でも厚みの方向の点が足りるように、体積で細かさを決める
        step = float(max((np.prod(high - low) / _CELLS**3) ** (1 / 3), (high - low).max() / 300))
        p = np.stack(np.meshgrid(*[np.arange(a, b + step, step) for a, b in zip(low, high)], indexing="ij"), -1).reshape(-1, 3)
        self._set(views, rs, ts, p, step)

    def _set(self, views, rs, ts, p, step):
        self.step, self.uv, self.scale, self.cell = step, [], [], []
        for v, r, t in zip(views, rs, ts):
            q = p @ r.T + t
            z = np.maximum(q[:, 2], 1e-6)
            side = v.image.shape[0]
            uv = q[:, :2] / z[:, None] * v.focal + side / 2
            self.uv.append(uv)
            self.scale.append((z / v.focal).astype(np.float32))
            k = 1.3 * step * v.focal / float(np.median(z))
            n = int(side / k) + 1
            ok = ((uv >= 0) & (uv < side)).all(1)
            self.cell.append((n, np.where(ok, (uv[:, 1] / k).astype(int).clip(0, n - 1) * n + (uv[:, 0] / k).astype(int).clip(0, n - 1), -1)))

    def inside(self, i: int, m: np.ndarray) -> np.ndarray:
        """輪郭までの距離（内側が正。世界座標の長さ）。"""
        far, uv = _signed(m), self.uv[i] / 2
        side = far.shape[0]
        q = np.clip(uv, 0, side - 1).astype(int)
        return (far[q[:, 1], q[:, 0]] - np.linalg.norm(uv - np.clip(uv, 0, side), axis=1)) * 2 * self.scale[i]

    def drawn(self, i: int, solid: np.ndarray, side: int) -> np.ndarray:
        """立体を i 番の写真に写した範囲。"""
        n, cell = self.cell[i]
        flat = np.zeros(n * n, np.uint8)
        c = cell[solid]
        flat[c[c >= 0]] = 255
        im = cv2.morphologyEx(flat.reshape(n, n), cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
        return (cv2.resize(im, (side, side), interpolation=cv2.INTER_LINEAR) > 127).astype(np.uint8)


def _odds(looks: _Looks, masks: list[np.ndarray]) -> float:
    """食い違い（はみ出し＋足りない分）の合計。写真ごとに、ほかの写真だけで作った立体と比べる。"""
    near = np.array([looks.inside(i, m) for i, m in enumerate(masks)])
    low, second = np.partition(near, 1, 0)[:2]
    out = 0.0
    for i, m in enumerate(masks):
        have = looks.drawn(i, np.where(near[i] <= low, second, low) > -0.3 * looks.step, m.shape[0])
        out += (int((m & (1 - have)).sum()) + _MISSING * int((have & (1 - m)).sum())) / max(int(m.sum()), 1)
    return out


def choose(views, rs, ts, off, cuts, center, radius, aim):
    """切り抜きを候補の中から選び直す（cuts を書き換える）。(向き, 位置, 輪郭のずれ, 替えたか)。

    間違った切り抜きに合わせたカメラのまま比べると、正しい候補の方が悪く見えるので、候補ごとにカメラも合わせ直す。
    aim(替えた写真, masks, 向き, 位置) は (向き, 位置, 輪郭のずれ) を返す関数。
    """

    def score(masks, r, t, off) -> float:
        return _odds(_Looks(views, r, t, masks, center, radius), masks) + 20 * float(np.sum(off))

    masks, changed = [c.mask for c in cuts], False
    if len(views) < 4 or max(off) < _DOUBT:
        return rs, ts, off, False
    now = score(masks, rs, ts, off)
    for _ in range(_ROUNDS):
        best = None
        for i in np.argsort(-np.asarray(off))[:_SUSPECTS]:
            if off[i] < _DOUBT:
                continue
            for m in (cuts[i].more, *cuts[i].others):
                if (m ^ masks[i]).sum() < 0.02 * masks[i].sum():
                    continue
                trial = masks[:i] + [m] + masks[i + 1 :]
                r, t, e = aim(i, trial, rs, ts)
                s = score(trial, r, t, e)
                if s < now - _BETTER and (best is None or s < best[0]):
                    best = s, i, m, r, t, e
        if best is None:
            break
        now, i, masks[i], rs, ts, off = best
        cuts[i].mask, cuts[i].more, changed = masks[i], masks[i].copy(), True
    return rs, ts, off, changed


def settle(views, rs, ts, cuts, center, radius, known: list[int]) -> bool:
    """机の模様で位置の決まった写真だけを使って、切り抜きを選び直す（cuts を書き換える）。替えたら True。

    カメラを動かさずに 2 枚ずつ比べるので速く、何枚か間違っていても、残りの写真の中央値で分かる。
    """
    views, rs, ts, cuts = ([x[i] for i in known] for x in (views, rs, ts, cuts))
    cams = np.array([np.r_[cv2.Rodrigues(r)[0][:, 0], t + r @ center] for r, t in zip(rs, ts)])

    def line(v, m):
        side = m.shape[0]
        return _silhouette.Outline(cv2.resize(m, (side // 2, side // 2), interpolation=cv2.INTER_AREA), (0, 0), 0.5, (side, side), v.focal)

    n = len(cuts)
    lines = [line(v, c.mask) for v, c in zip(views, cuts)]
    tries = [[m for m in (c.more, *c.others) if (m ^ c.mask).sum() > 0.02 * c.mask.sum()] for c in cuts]
    drawn = [[line(v, m) for m in some] for v, some in zip(views, tries)]

    def total(d: np.ndarray) -> float:  # 大きく外れた組は頭打ちにして、間違った 1 枚が全体を決めないようにする
        return float((d / (d + _DOUBT)).sum())

    now = _silhouette.Misfit(cams, lines, radius).pairs()
    for step in range(2 * n):
        best = None
        for k in range(n):
            for m, one in enumerate(drawn[k]):
                d = _silhouette.Misfit(cams, lines[:k] + [one] + lines[k + 1 :], radius).pairs()
                if best is None or total(d) < best[0]:
                    best = total(d), k, m, d
        if best is None or best[0] > 0.97 * total(now):
            return step > 0
        _, k, m, now = best
        lines[k], cuts[k].mask, cuts[k].more = drawn[k][m], tries[k][m], tries[k][m].copy()
    return True


def trim(views, rs, ts, masks, center, radius) -> tuple[list[np.ndarray], bool]:
    """後ろの別の物など、ほかの 2 枚以上の写真が「物は無い」と言う所を切り落とす。(切り抜き, 切ったか)。"""
    if len(masks) < 5:
        return masks, False
    looks = _Looks(views, rs, ts, masks, center, radius)
    near = np.array([looks.inside(i, m) for i, m in enumerate(masks)])
    out, changed = [], False
    for i, m in enumerate(masks):
        rest = np.partition(np.delete(near, i, 0), 1, 0)[1]
        have = looks.drawn(i, rest > -0.5 * looks.step, m.shape[0])
        ys, xs = np.nonzero(m)
        size = max(np.ptp(xs), np.ptp(ys))
        r = max(2, round(0.01 * size))
        wide = cv2.dilate(have, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1, 2 * r + 1)))
        extra = m & (1 - wide)
        count, label = cv2.connectedComponents(extra)
        deep = cv2.distanceTransform(extra, cv2.DIST_L2, 5)
        cut = m.copy()
        for k in range(1, count):
            if 2 * deep[label == k].max() > _EXTRA * size:
                cut[(cv2.dilate((label == k).astype(np.uint8), np.ones((2 * r + 1, 2 * r + 1), np.uint8)) > 0) & (have == 0)] = 0
        if (cut != m).any():
            n, label, stats, _ = cv2.connectedComponentsWithStats(cut)
            cut = (label == 1 + int(stats[1:, cv2.CC_STAT_AREA].argmax())).astype(np.uint8) if n > 1 else m
            changed |= bool((cut != m).any())
        out.append(cut)
    return out, changed
