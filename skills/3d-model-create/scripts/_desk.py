"""机の模様（木目・紙・定規など）を写真どうしで照合して、カメラの位置を決める。LLM は使わない。

物の輪郭だけからカメラを決めると、切り抜きの間違いにそのまま引っ張られる。机と物を動かさずに撮った写真なら、
物の形によらず、机の模様だけで正確に決まる。模様の無い机や、机がほとんど写らない写真では決まらないので、
その写真は輪郭で決める（_fit.py）。
"""

from __future__ import annotations

import cv2
import numpy as np
from scipy.optimize import least_squares

from _predict import View

_SIDE = 1100  # 机を真上から見た絵の一辺
_REACH = 1.6  # 絵に入れる範囲（物の大きさに対する、中心からの長さ）
_LOW = 0.12  # これより低い角度（sin）から撮った写真は、机の模様が読めない
_ENOUGH = 25  # 位置を決めるのに要る、一致した点の数（でたらめな対応では 10 前後まで揃う）
_NEAR = 0.004  # 一致とみなすずれ（画像の一辺に対する比）
_USE = 150  # カメラを直すときに使う、写真 1 組あたりの点の数の上限
_SOLID = 40  # 全体で要る点の数


def _above(v: View, s, mask: np.ndarray):
    """机を真上から見た絵。(絵, 机が写っている所, 絵の画素 → 写真の画素, 絵の画素 → カメラの座標)。"""
    if s.desk is None:
        return None
    up, d = s.desk[:3], s.desk[3]
    look = np.r_[v.normal((v.box[:2] + v.box[2:]) / 2), 1.0]
    down = -float(up @ look)
    if down / np.linalg.norm(look) < _LOW:
        return None
    x = np.cross(up, [0, 1, 0.3])
    x /= np.linalg.norm(x)
    y = np.cross(up, x)
    k = 2 * _REACH * s.size / _SIDE
    place = np.c_[x * k, y * k, look * d / down - (x + y) * k * _SIDE / 2]
    side = v.image.shape[0]
    to = np.array([[v.focal, 0, side / 2], [0, v.focal, side / 2], [0, 0, 1]]) @ place
    return *_flat(v, mask, to), to, place


def _flat(v: View, mask: np.ndarray, to: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(to で決まる平面の絵, 本当に机が写っている所)。"""
    side = v.image.shape[0]
    image = cv2.warpPerspective(v.image, to, (_SIDE, _SIDE), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP)
    real = cv2.warpPerspective(np.full(v.photo_size[::-1], 1, np.uint8), v.warp, (side, side))
    r = 2 * int(0.03 * max(v.box[2:] - v.box[:2])) + 1
    free = real & (1 - cv2.dilate(mask, np.ones((r, r), np.uint8)))  # 物の表面は机の高さではないので使わない
    seen = cv2.warpPerspective(free, to, (_SIDE, _SIDE), flags=cv2.INTER_NEAREST | cv2.WARP_INVERSE_MAP)
    return image, cv2.erode(seen, np.ones((9, 9), np.uint8))


def _matches(views: list[View], looks: list) -> dict[tuple[int, int], np.ndarray]:
    """写真の組ごとの、対応していそうな点 (x, y, x', y')。"""
    sift, even = cv2.SIFT_create(4000, contrastThreshold=0.015), cv2.createCLAHE(3, (8, 8))
    marks = []
    for q in looks:
        found = None
        if q is not None:
            points, kind = sift.detectAndCompute(even.apply(cv2.cvtColor(q[0], cv2.COLOR_RGB2GRAY)), q[1] * 255)
            if len(points) > 50:
                found = cv2.perspectiveTransform(np.array([p.pt for p in points], float)[None], q[2])[0], kind
        marks.append(found)
    out = {}
    for i in range(len(views)):
        for j in range(i + 1, len(views)):
            if marks[i] is None or marks[j] is None:
                continue
            m = [a for a, b in cv2.BFMatcher().knnMatch(marks[i][1], marks[j][1], k=2) if a.distance < 0.8 * b.distance]
            if len(m) >= 8:
                out[i, j] = np.c_[marks[i][0][[a.queryIdx for a in m]], marks[j][0][[a.trainIdx for a in m]]]
    return out


def _on_desk(v: View, uv: np.ndarray, r: np.ndarray, t: np.ndarray, zoom: float = 1.0) -> np.ndarray:
    ray = np.c_[v.normal(uv) / zoom, np.ones(len(uv))] @ r
    eye = -r.T @ t
    return (eye - ray * (eye[2] / ray[:, 2])[:, None])[:, :2]


def _same(a: np.ndarray, b: np.ndarray, near: float) -> tuple[int, np.ndarray | None]:
    if len(a) < 8:
        return 0, None
    _, ok = cv2.findHomography(a.astype(np.float32), b.astype(np.float32), cv2.RANSAC, near, maxIters=20000, confidence=0.9999)
    return (0, None) if ok is None else (int(ok.sum()), ok.ravel() > 0)


def _again(views, scenes, masks, pose, center: np.ndarray, reach: float) -> dict[tuple[int, int], np.ndarray]:
    """決まった位置で全部の写真を同じ「机を真上から見た絵」に直し、近くだけを探して照合し直す。

    向きも大きさもそろうので、最初の照合よりずっと多くの点が、机の広い範囲で一致する。reach は探す半径（物の大きさに対する比）。
    """
    wide = 2 * _REACH / _SIDE
    sift, even, marks = cv2.SIFT_create(2500, contrastThreshold=0.01), cv2.createCLAHE(3, (8, 8)), {}
    for i, (r, t) in pose.items():
        v, side = views[i], views[i].image.shape[0]
        corner = np.r_[center - _REACH * np.array([1, -1]), 0]
        to = np.array([[v.focal, 0, side / 2], [0, v.focal, side / 2], [0, 0, 1]]) @ np.c_[r[:, 0] * wide, -r[:, 1] * wide, t + r @ corner]
        image, seen = _flat(v, masks[i], to)
        points, kind = sift.detectAndCompute(even.apply(cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)), seen * 255)
        if len(points) > 50:
            q = np.array([p.pt for p in points], float)
            marks[i] = q * wide, cv2.perspectiveTransform(q[None], to)[0], kind, np.array([p.angle for p in points]), np.log([p.size for p in points])
    out = {}
    for i in marks:
        for j in marks:
            if i >= j:
                continue
            a, b = marks[i], marks[j]
            far = ((a[2] ** 2).sum(1)[:, None] + (b[2] ** 2).sum(1)[None] - 2 * a[2] @ b[2].T).clip(0) ** 0.5
            turn = np.abs((a[3][:, None] - b[3][None] + 180) % 360 - 180)
            near = (np.linalg.norm(a[0][:, None] - b[0][None], axis=2) < reach) & (turn < 25) & (np.abs(a[4][:, None] - b[4][None]) < 0.5)
            far = np.where(near, far, np.inf)
            best = far.argmin(1)
            first = far[np.arange(len(far)), best]
            rest = far.copy()
            rest[np.linalg.norm(b[0][None] - b[0][best][:, None], axis=2) < 0.01] = np.inf  # 同じ所の重なった点は、次点に数えない
            ok = np.isfinite(first) & (first < 0.85 * rest.min(1)) & (far.argmin(0)[best] == np.arange(len(far)))
            if ok.sum() < 12:
                continue
            m = np.c_[a[1][ok], b[1][best[ok]]]
            n, good = _same(a[0][ok], b[0][best[ok]], max(0.1 * reach, 0.004))
            if n >= 12:
                out[i, j] = m[good]
    return out


def _polish(views, pose, found, free: bool, near: float = 0.05):
    """対応する点が机の上で同じ所に来るように、全部のカメラを一緒に直す。(カメラ, 焦点距離の倍率, 点の数, ずれの中央値)。"""
    ids = sorted(pose)
    pairs = []
    for a, i in enumerate(ids):
        for b in range(a + 1, len(ids)):
            if (m := found.get((i, ids[b]))) is not None:
                gap = np.linalg.norm(_on_desk(views[i], m[:, :2], *pose[i]) - _on_desk(views[ids[b]], m[:, 2:], *pose[ids[b]]), axis=1)
                if (gap < near).any():
                    m = m[gap < near]
                    pairs.append((a, b, m[np.linspace(0, len(m) - 1, min(len(m), _USE)).astype(int)]))
    first = np.array([np.r_[cv2.Rodrigues(pose[i][0])[0][:, 0], pose[i][1]] for i in ids])

    def across(p, pairs) -> list[np.ndarray]:
        cams, zoom = first + p[:-1].reshape(-1, 6), float(np.exp(p[-1]))
        rt = [(cv2.Rodrigues(c[:3])[0], c[3:]) for c in cams]
        out = []
        for a, b, m in pairs:
            both = []
            for g, h, p1, p2 in ((a, b, m[:, :2], m[:, 2:]), (b, a, m[:, 2:], m[:, :2])):
                v = views[ids[h]]
                q = np.c_[_on_desk(views[ids[g]], p1, *rt[g], zoom), np.zeros(len(p1))] @ rt[h][0].T + rt[h][1]
                both.append(q[:, :2] / q[:, 2:] * v.focal * zoom + v.image.shape[0] / 2 - p2)
            out.append(np.hstack(both))
        return out

    p = np.zeros(6 * len(ids) + 1)
    for _ in range(3):
        fit = least_squares(
            lambda p: np.r_[np.vstack(across(p, pairs)).ravel() / 1.5, p[:6] * 1000, p[-1] / (0.2 if free else 1e-3)],  # 1 枚目は、机の座標を決めるために動かさない
            p, loss="soft_l1", x_scale="jac", max_nfev=30,
        )  # fmt: skip
        p = fit.x
        errors = [np.linalg.norm(e, axis=1) / np.sqrt(2) for e in across(p, pairs)]
        middle = float(np.median(np.concatenate(errors)))
        pairs = [(a, b, m[e < max(3 * middle, 3)]) for (a, b, m), e in zip(pairs, errors)]
        pairs = [q for q in pairs if len(q[2])]
    cams = first + p[:-1].reshape(-1, 6)
    return {i: (cv2.Rodrigues(c[:3])[0], c[3:]) for i, c in zip(ids, cams)}, float(np.exp(p[-1])), sum(len(m) for *_, m in pairs), middle


def cameras(views: list[View], scenes: list, masks: list[np.ndarray], free: bool = False) -> tuple[dict[int, tuple[np.ndarray, np.ndarray]], float]:
    """(写真の並びの番号 → カメラ (向き, 位置), 焦点距離の倍率)。座標は、机の面が z = 0、上が z。決まらなければ空。

    free は、焦点距離が写真の記録から分からないとき（一緒に求める）。
    """
    looks = [_above(v, s, m) for v, s, m in zip(views, scenes, masks)]
    found = _matches(views, looks)
    near = _NEAR * views[0].image.shape[0]
    votes = np.zeros(len(views))
    for (i, j), m in found.items():
        n = max(_same(m[:, :2], m[:, 2:], near)[0] - 12, 0)
        votes[i] += n
        votes[j] += n
    if votes.max() < _ENOUGH - 12:
        return {}, 1.0
    ref = int(votes.argmax())
    place = looks[ref][3]
    x, y = (place[:, k] / np.linalg.norm(place[:, k]) for k in (0, 1))
    pose = {ref: (np.stack([x, y, np.cross(x, y)], 1), place @ [_SIDE / 2, _SIDE / 2, 1] / scenes[ref].size)}
    while True:  # 位置の決まった写真の全部と照合して、いちばん確かなものから加える
        best = None
        for j in range(len(views)):
            pairs = [(i, found[i, j] if (i, j) in found else found[j, i][:, [2, 3, 0, 1]]) for i in pose if j not in pose and ((i, j) in found or (j, i) in found)]
            if not pairs:
                continue
            a = np.vstack([_on_desk(views[i], m[:, :2], *pose[i]) for i, m in pairs])
            b = np.vstack([m[:, 2:] for _, m in pairs])
            n, ok = _same(a, b, 1.5 * near)
            if n >= _ENOUGH and (best is None or n > best[0]):
                best = n, j, a[ok], b[ok]
        if best is None:
            break
        _, j, a, b = best
        v, side = views[j], views[j].image.shape[0]
        k = np.array([[v.focal, 0, side / 2], [0, v.focal, side / 2], [0, 0, 1]])
        _, rs, ts, _ = cv2.solvePnPGeneric(np.c_[a, np.zeros(len(a))], b, k, None, flags=cv2.SOLVEPNP_IPPE)
        r, t = max(((cv2.Rodrigues(r)[0], t[:, 0]) for r, t in zip(rs, ts)), key=lambda p: p[0][:, 2] @ scenes[j].desk[:3])  # 裏返しの解を除く
        if r[:, 2] @ scenes[j].desk[:3] < np.cos(np.radians(40)):
            break
        pose[j] = r, t
    if len(pose) < 3:
        return {}, 1.0
    pose, zoom, count, off = _polish(views, pose, found, free, 0.1)
    for reach in (0.15, 0.05, 0.02):
        middle = [_on_desk(views[i], (views[i].box[None, :2] + views[i].box[None, 2:]) / 2, *pose[i])[0] for i in pose]
        found = _again(views, scenes, masks, pose, np.median(middle, 0), reach)
        linked, grown = {ref}, True
        while grown:  # ほかの写真とつながらなくなった写真は、位置が決まらなかったものとする
            grown = False
            for i, j in found:
                if (i in linked) != (j in linked):
                    linked |= {i, j}
                    grown = True
        pose = {i: p for i, p in pose.items() if i in linked}
        if len(pose) < 3:
            return {}, 1.0
        pose, zoom, count, off = _polish(views, pose, found, free, reach)
    return (pose, zoom) if count >= _SOLID and off < near else ({}, 1.0)
