"""写真と、物を囲む四角から、カメラの位置・切り抜き・奥行きの縮尺・机の面を求める。LLM は使わない。

順番: 奥行きとカメラの予測 → 机の面 → 切り抜き → 輪郭どうしが矛盾しないようにカメラを直す → 切り抜きの足りない部分を足す → もう一度直す。
"""

from __future__ import annotations

from dataclasses import dataclass, replace

import cv2
import numpy as np

import _cutout
import _silhouette
from _predict import Predictor, View, look_at

_GOOD = 0.03  # 輪郭のずれがこれより大きい写真は使わない（物の大きさに対する比）
# 予測した距離と、輪郭から求めた距離がこれより違う写真は使わない。向きの予測も間違っている（真横からの写真 1 枚では、
# どの向きに置いても輪郭が合ってしまうので、輪郭のずれだけでは見抜けない）。
_MOVED = 1.8
_WORSE = 0.004  # 切り抜きに足した部分を疑う、輪郭のずれ
_BAD_FIT = 0.4  # 切り抜きが四角や奥行きとこれより合わない写真は使わない


@dataclass
class Rig:
    """1 つの立体を囲むカメラ。世界座標は右手系で、z が上、机が z = 0。長さの単位は決まっていない（後で実寸に直す）。"""

    views: list[View]
    r: list[np.ndarray]
    t: list[np.ndarray]
    masks: list[np.ndarray]
    depths: list[np.ndarray]  # 縮尺を直した奥行き
    center: np.ndarray
    radius: float  # 物が入る球の半径（余裕込み）
    misfit: np.ndarray  # 写真ごとの輪郭のずれ（物の大きさに対する比）
    dropped: dict[int, str]  # 使わなかった写真の番号と理由
    floor: bool  # 机の面が分かったか
    dents: bool = True  # 予測した奥行きでくぼみを彫ったか


def _outlines(views: list[View], masks: list[np.ndarray]) -> list[_silhouette.Outline]:
    side = views[0].image.shape[0]
    return [_silhouette.Outline(cv2.resize(m, (side // 2, side // 2), interpolation=cv2.INTER_AREA), (0, 0), 0.5, (side, side), v.focal) for v, m in zip(views, masks)]


def _aim(views, masks, rs, ts, center, radius):
    """輪郭が矛盾しないようにカメラを直す。(向き, 位置, 写真ごとのずれ, 距離を直した倍率)。"""
    lines = _outlines(views, masks)
    cams = np.array([np.r_[cv2.Rodrigues(r)[0][:, 0], t + r @ center] for r, t in zip(rs, ts)])
    first, _ = _silhouette.settle(cams, lines, radius)
    move = first[:, 5] / cams[:, 5]
    best, off = _silhouette.refine(first, lines, radius)
    pose = [_silhouette.pose(c) for c in best]
    return [p[0] for p in pose], [p[1] - p[0] @ center for p in pose], off, move / np.median(move)


def locate(photos: dict[int, np.ndarray], focals: dict[int, float], boxes: dict[int, np.ndarray], say=lambda text: None) -> Rig:
    """photos・focals（画素）・boxes（x0, y0, x1, y1 の候補。1 つ以上で、確からしいものが先）は写真の番号ごと。"""
    boxes = {i: np.atleast_2d(b) for i, b in boxes.items()}
    ids = list(photos)
    dropped: dict[int, str] = {}
    span = {i: float(np.hypot(*(b[0, 2:] - b[0, :2]))) / focals[i] for i, b in boxes.items()}
    wide = min(1.15 * max(span.values()), 1.3)
    views = [look_at(photos[i], focals[i], boxes[i][0], wide, i) for i in ids]
    say("predicting the cameras and the depth")
    rs, ts, depths, _ = Predictor()(views)
    scenes, up = _cutout.find_desk(views, rs, depths)
    say("cutting out the object")
    cutter = _cutout.Cutter()
    cuts = []
    for k, (v, s) in enumerate(zip(views, scenes)):
        best = None
        for n, b in enumerate(boxes[v.number]):  # 四角の候補のうち、切り抜きと奥行きにいちばん合うもの
            w = replace(v, box=v.seen(b))
            c = cutter(w, s)
            if c is not None and (best is None or c.fit - 0.03 * n > best[0].fit):
                best = c, w
        cuts.append(best and best[0])
        views[k] = best[1] if best else v

    def keep(ok: list[bool], why: str) -> None:
        nonlocal views, rs, ts, depths, scenes, cuts
        for v, good in zip(views, ok):
            if not good:
                dropped[v.number] = why
        views, rs, ts, depths, scenes, cuts = ([x for x, good in zip(a, ok) if good] for a in (views, rs, ts, depths, scenes, cuts))

    keep([c is not None and c.fit > _BAD_FIT for c in cuts], "the object could not be separated from the background")
    say("fitting the cameras to the outlines")
    while True:
        if len(views) < 3:
            raise ValueError("fewer than 3 usable images: " + "; ".join(f"image {n}: {w}" for n, w in dropped.items()))
        center, radius = _cutout.center_of(views, rs, ts, scenes)
        r1, t1, off, move = _aim(views, [c.mask for c in cuts], rs, ts, center, radius)
        strange = np.maximum(off / _GOOD, np.abs(np.log(move)) / np.log(_MOVED))
        k = int(strange.argmax())
        if strange[k] <= 1 or len(views) <= 3:
            break
        keep([j != k for j in range(len(views))], "the outline does not agree with the other images")
    masks = _cutout.agree(views, r1, t1, scenes, cuts)
    before = off
    r2, t2, off, _ = _aim(views, masks, r1, t1, center, radius)
    worse = off > np.maximum(_WORSE, 3 * before)
    if worse.any():  # 足したら矛盾が増えた写真では、足した部分は影や別の物なので、足す前に戻す
        masks = [c.mask if w else m for m, c, w in zip(masks, cuts, worse)]
        r2, t2, off, _ = _aim(views, masks, r1, t1, center, radius)
    scales = _cutout.depth_scales(views, r2, t2, scenes, masks)

    # 向きをそろえる: 机の法線を z にし、物を原点に置く。
    floor = up is not None
    if up is None:  # 机が分からないときは、写真の上の方向を上とみなす
        up = -np.mean([r[1] for r in r2], 0)
        up /= np.linalg.norm(up)
    x = np.cross([0.0, 1.0, 0.0] if abs(up[1]) < 0.9 else [0.0, 0.0, 1.0], up)
    x /= np.linalg.norm(x)
    turn = np.stack([x, np.cross(up, x), up])
    level = 0.0
    if floor:
        # 机の高さ。写真ごとの値の重み付き中央値。
        h = np.array([-(s.desk[3] * k + s.desk[:3] @ t) if s.desk is not None else np.nan for s, k, t in zip(scenes, scales, t2)])
        w = np.array([s.sure for s in scenes])
        ok = np.isfinite(h)
        order = np.argsort(h[ok])
        c = np.cumsum(w[ok][order])
        level = float(h[ok][order][int(np.searchsorted(c, c[-1] / 2))])
    r3 = [r @ turn.T for r in r2]
    shift = np.array([0, 0, level]) if floor else np.zeros(3)
    t3 = [t + r @ shift for r, t in zip(r3, t2)]
    return Rig(views, r3, t3, masks, [(d * k).astype(np.float32) for d, k in zip(depths, scales)], turn @ center - shift, radius, off, dropped, floor)
