"""写真と、物を囲む四角から、カメラの位置・切り抜き・奥行きの縮尺・机の面を求める。LLM は使わない。

順番: 奥行きとカメラの予測 → 机の面 → 切り抜き → 輪郭どうしが矛盾しないようにカメラを直す → 切り抜きの足りない部分を足す → もう一度直す。
"""

from __future__ import annotations

from dataclasses import dataclass, replace

import cv2
import numpy as np

import _agree
import _cutout
import _desk
import _silhouette
from _predict import Predictor, View, look_at

_GOOD = 0.03  # 輪郭のずれがこれより大きい写真は使わない（物の大きさに対する比）
# 予測した距離と、輪郭から求めた距離がこれより違う写真は使わない。向きの予測も間違っている（真横からの写真 1 枚では、
# どの向きに置いても輪郭が合ってしまうので、輪郭のずれだけでは見抜けない）。
_MOVED = 1.8
_FIRM = 25.0  # 机の模様で決まったカメラを、輪郭のために動かしにくくする重み
_MOVED_OBJECT = 0.012  # 机の模様で決めたカメラで、輪郭がこれよりずれたら（中央値）、撮る間に物が動いている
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
    known: tuple[int, ...] = ()  # 机の模様からカメラの位置が決まった写真（並びの番号）


def _outlines(views: list[View], masks: list[np.ndarray]) -> list[_silhouette.Outline]:
    side = views[0].image.shape[0]
    return [_silhouette.Outline(cv2.resize(m, (side // 2, side // 2), interpolation=cv2.INTER_AREA), (0, 0), 0.5, (side, side), v.focal) for v, m in zip(views, masks)]


def _aim(views, masks, rs, ts, center, radius, known=(), rounds: int = 15):
    """輪郭が矛盾しないようにカメラを直す。(向き, 位置, 写真ごとのずれ, 距離を直した倍率)。

    known は、机の模様から位置の決まった写真の番号（並びの）。ほとんど動かさない。
    """
    lines = _outlines(views, masks)
    cams = _cams(rs, ts, center)
    if len(known) >= 3:
        best, off = cams.copy(), np.zeros(len(cams))
        firm = sorted(known)
        for k in range(len(cams)):  # 位置の分からない写真は、分かっている写真だけを相手に、1 枚ずつ合わせる
            if k not in known:
                ids = [*firm, k]
                one = _silhouette.settle(best[ids], [lines[i] for i in ids], radius, range(len(firm)))[0]
                best[k] = _silhouette.refine(one, [lines[i] for i in ids], radius, rounds, only=len(firm))[0][-1]
        off = _apart(best, lines, radius)
        fit = [i for i in range(len(cams)) if i in known or off[i] < _GOOD / 3]  # はっきり合わない写真は、ほかのカメラを動かす根拠にしない
        best[fit] = _silhouette.refine(best[fit], [lines[i] for i in fit], radius, rounds, np.where(np.isin(fit, firm), _FIRM, 1.0))[0]
        off = _apart(best, lines, radius)
        first = best
        move = np.where(np.isin(np.arange(len(cams)), firm), 1.0, best[:, 5] / cams[:, 5])
        move = np.exp(0.5 * np.log(move))  # はじめの距離は四角の大きさから見積もっただけなので、あまり当てにしない
    else:
        first, _ = _silhouette.settle(cams, lines, radius)
        move = first[:, 5] / cams[:, 5]
        best, off = _silhouette.refine(first, lines, radius, rounds)
        move = move / np.median(move)
    pose = [_silhouette.pose(c) for c in best]
    return [p[0] for p in pose], [p[1] - p[0] @ center for p in pose], off, move


def _apart(cams, lines, radius) -> np.ndarray:
    """写真ごとの輪郭のずれ。2 枚ずつ比べた中央値なので、ほかの写真の切り抜きの間違いに引きずられない。"""
    d = _silhouette.Misfit(cams, lines, radius).pairs()
    d = d + d.T
    return np.array([np.median(np.delete(d[i], i)) for i in range(len(d))])


def _cams(rs, ts, center) -> np.ndarray:
    return np.array([np.r_[cv2.Rodrigues(r)[0][:, 0], t + r @ center] for r, t in zip(rs, ts)])


def _misfit(views, masks, rs, ts, center, radius) -> np.ndarray:
    """カメラを動かさずに見た、写真ごとの輪郭のずれ。"""
    return _apart(_cams(rs, ts, center), _outlines(views, masks), radius)


def _anchor(views, rs, ts, scenes, cuts, free: bool):
    """机の模様でカメラを決める。(向き, 位置, 位置の決まった写真)。決まらないか、輪郭と矛盾すれば None。

    決まらなかった写真は、予測した向きを同じ座標に直しておき、位置は輪郭で決める。
    """
    pose, zoom = _desk.cameras(views, scenes, [c.mask for c in cuts], free)
    if not pose:
        return None
    if abs(zoom - 1) > 0.02:
        for v in views:
            v.focal *= zoom
    ids = sorted(pose)
    u, _, w = np.linalg.svd(sum(rs[i].T @ pose[i][0] for i in ids))  # 予測の座標 ← 机の座標
    turn = u @ np.diag([1, 1, np.linalg.det(u @ w)]) @ w
    center, radius = _cutout.center_of([views[i] for i in ids], *([pose[i][k] for i in ids] for k in (0, 1)), [scenes[i] for i in ids])
    r2, t2 = [], []
    for i, v in enumerate(views):
        if i in pose:
            r2.append(pose[i][0])
            t2.append(pose[i][1])
            continue
        r = rs[i] @ turn
        far = 2 * radius / 1.2 * v.focal / float(np.linalg.norm(v.box[2:] - v.box[:2]))
        r2.append(r)
        t2.append(np.r_[v.normal((v.box[:2] + v.box[2:]) / 2), 1.0] * far - r @ center)
    off = _misfit([views[i] for i in ids], [cuts[i].mask for i in ids], [r2[i] for i in ids], [t2[i] for i in ids], center, radius)
    if np.median(off) > _MOVED_OBJECT:  # 撮る間に物を動かしたか、机ごと回した
        return None
    return r2, t2, set(ids)


def locate(photos: dict[int, np.ndarray], focals: dict[int, float], boxes: dict[int, np.ndarray], say=lambda text: None, guessed: bool = False) -> Rig:
    """photos・focals（画素）・boxes（x0, y0, x1, y1 の候補。1 つ以上で、確からしいものが先）は写真の番号ごと。

    guessed は、焦点距離が写真の記録から分からず、仮の値を使っているとき。
    """
    boxes = {i: np.atleast_2d(b) for i, b in boxes.items()}
    ids = list(photos)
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

    return place(views, rs, ts, depths, scenes, up, cuts, say, guessed)


def place(views, rs, ts, depths, scenes, up, cuts, say=lambda text: None, guessed: bool = False) -> Rig:
    """切り抜きの候補とおおよそのカメラから、正確なカメラと切り抜きを決める。"""
    dropped: dict[int, str] = {}
    known: set[int] = set()  # 机の模様から位置の決まった写真（並びの番号）

    def keep(ok: list[bool], why: str) -> None:
        nonlocal views, rs, ts, depths, scenes, cuts, known
        for v, good in zip(views, ok):
            if not good:
                dropped[v.number] = why
        known = {n for n, i in enumerate(i for i, good in enumerate(ok) if good) if i in known}
        views, rs, ts, depths, scenes, cuts = ([x for x, good in zip(a, ok) if good] for a in (views, rs, ts, depths, scenes, cuts))

    keep([c is not None and c.fit > _BAD_FIT for c in cuts], "the object could not be separated from the background")
    say("fitting the cameras to the outlines")
    if (got := _anchor(views, rs, ts, scenes, cuts, guessed)) is not None:
        rs, ts, known = got
        up = np.array([0.0, 0.0, 1.0])
        say(f"{len(known)} cameras were found from the pattern of the desk")
    on_desk, chosen = bool(known), False
    while True:
        if len(views) < 3:
            raise ValueError("fewer than 3 usable images: " + "; ".join(f"image {n}: {w}" for n, w in dropped.items()))
        center, radius = _cutout.center_of(views, rs, ts, scenes)
        r1, t1, off, move = _aim(views, [c.mask for c in cuts], rs, ts, center, radius, known)
        if not chosen and (len(known) >= 4 or max(off) > _agree._DOUBT):  # 写真を捨てる前に、切り抜きの間違いを疑う（1 枚の間違いで、正しい写真の方が外れて見える）
            chosen = True
            say("comparing the cut-outs with each other")

            def quick(i, masks, r, t):
                return _aim(views, masks, r, t, center, radius, known, 6)[:3]

            sure = _agree.settle(views, rs, ts, cuts, center, radius, sorted(known)) if len(known) >= 4 else None
            if sure if sure is not None else _agree.choose(views, r1, t1, off, cuts, center, radius, quick)[3]:
                continue
        strange = np.maximum(off / _GOOD, np.abs(np.log(move)) / np.log(_MOVED))
        k = int(strange.argmax())
        if strange[k] <= 1 or len(views) <= 3:
            break
        keep([j != k for j in range(len(views))], "the outline does not agree with the other images")
    masks = _cutout.agree(views, r1, t1, scenes, cuts)
    before = off
    r2, t2, off, _ = _aim(views, masks, r1, t1, center, radius, known)
    worse = off > np.maximum(_WORSE, 3 * before)
    if worse.any():  # 足したら矛盾が増えた写真では、足した部分は影や別の物なので、足す前に戻す
        masks = [c.mask if w else m for m, c, w in zip(masks, cuts, worse)]
        r2, t2, off, _ = _aim(views, masks, r1, t1, center, radius, known)
    masks, cut = _agree.trim(views, r2, t2, masks, center, radius)
    if cut:
        r2, t2, off, _ = _aim(views, masks, r2, t2, center, radius, known)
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
    if floor and not on_desk:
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
    return Rig(views, r3, t3, masks, [(d * k).astype(np.float32) for d, k in zip(depths, scales)], turn @ center - shift, radius, off, dropped, floor, known=tuple(sorted(known)))
