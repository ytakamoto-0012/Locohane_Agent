"""画像上の名前付きの点から、形を仮定せずに 3 次元の位置（縮尺は不定）を求める。"""

from __future__ import annotations

from itertools import combinations

import cv2
import numpy as np
from scipy.optimize import least_squares

from _common import FOCAL

MIN_SHARED = 6  # 画像どうしで共通に見えていないといけない点の数
POINT_LIMIT = 4.0  # 点のずれの上限（写っている物の大きさに対する %）


def _project(xyz: np.ndarray, cam: np.ndarray, focal: float) -> np.ndarray:
    q = xyz @ cv2.Rodrigues(cam[:3])[0].T + cam[3:6]
    return q[:, :2] / np.maximum(q[:, 2:], 1e-3) * focal


def _bundle(xyz: np.ndarray, cams: dict, obs: dict, scales: dict, prior: tuple[float, float], f0: float):
    """obs[i] = (点の番号, 座標)。点とカメラを同時に合わせる。"""
    ids, n = list(cams), len(xyz)

    def res(v: np.ndarray) -> np.ndarray:
        p, f = v[: 3 * n].reshape(-1, 3), np.exp(v[3 * n])
        out = [[(v[3 * n] - prior[0]) / prior[1]], (p.mean(0) - center) * 10, [(np.linalg.norm(p - p.mean(0)) - spread) * 10]]
        for k, i in enumerate(ids):
            c = v[3 * n + 1 + 6 * k :][:6]
            idx, uv = obs[i]
            out.append(((_project(p[idx], c, f) - uv) / scales[i] * 100).ravel())
        return np.concatenate(out)

    center = xyz.mean(0)
    spread = float(np.linalg.norm(xyz - center))
    s = least_squares(res, np.r_[xyz.ravel(), f0, np.concatenate([cams[i] for i in ids])], loss="soft_l1", x_scale="jac", max_nfev=100)
    p, f = s.x[: 3 * n].reshape(-1, 3), float(s.x[3 * n])
    return s.cost, p, {i: s.x[3 * n + 1 + 6 * k :][:6] for k, i in enumerate(ids)}, f


def _start(a: int, b: int, uv: dict, focal: float):
    """2 枚の画像から点とカメラの初期値を作り、残りの画像を足す。"""
    both = sorted(set(uv[a]) & set(uv[b]))
    pa, pb = (np.array([uv[i][n] for n in both]) / focal for i in (a, b))
    e, _ = cv2.findEssentialMat(pa, pb, np.eye(3), method=cv2.LMEDS)
    if e is None:
        return
    for k in range(len(e) // 3):
        _, r, t, _ = cv2.recoverPose(e[3 * k : 3 * k + 3], pa, pb, np.eye(3))
        h = cv2.triangulatePoints(np.eye(3, 4), np.hstack([r, t]), pa.T, pb.T)
        xyz = dict(zip(both, (h[:3] / h[3]).T))
        if not np.isfinite(list(xyz.values())).all() or np.median([p[2] for p in xyz.values()]) <= 0:
            continue
        cams = {a: np.zeros(6), b: np.r_[cv2.Rodrigues(r)[0].ravel(), t.ravel()]}
        for i in sorted(set(uv) - {a, b}, key=lambda i: -len(set(uv[i]) & set(xyz))):
            see = [n for n in uv[i] if n in xyz]
            if len(see) < MIN_SHARED:
                continue
            ok, rv, tv = cv2.solvePnP(np.array([xyz[n] for n in see]), np.array([uv[i][n] for n in see]) / focal, np.eye(3), None, flags=cv2.SOLVEPNP_SQPNP)
            if ok and tv[2, 0] > 0:
                cams[i] = np.r_[rv.ravel(), tv.ravel()]
        for n in sorted({n for i in cams for n in uv[i]} - set(xyz)):  # 最初の 2 枚に無い点
            see = [i for i in cams if n in uv[i]]
            if len(see) >= 2:
                m = [np.hstack([cv2.Rodrigues(cams[i][:3])[0], cams[i][3:, None]]) for i in see[:2]]
                q = cv2.triangulatePoints(m[0], m[1], *((uv[i][n] / focal)[:, None] for i in see[:2]))
                if abs(q[3, 0]) > 1e-9:
                    xyz[n] = (q[:3] / q[3]).ravel()
        yield xyz, cams


def solve(points: dict[int, dict[str, np.ndarray]], sizes: dict[int, tuple[int, int]], focal: float | None = None, zoom: dict[int, float] | None = None) -> dict:
    """戻り値: xyz（名前 → 位置）/ error（画像ごとの RMS %）/ not_used（使わなかった点 [(画像, 名前)]）。"""
    zoom = zoom or {}  # 焦点距離の違う画像は、同じ焦点距離で撮った場合の座標に直してから使う
    uv = {i: {n: (p - np.array(sizes[i]) / 2) / max(sizes[i]) / np.exp(zoom.get(i, 0.0)) for n, p in q.items()} for i, q in points.items() if len(q) >= MIN_SHARED}
    scales = {i: float(np.ptp(np.array(list(q.values())), 0).max()) for i, q in uv.items()}
    prior = (float(np.log(focal)), 0.04) if focal else (float(np.log(FOCAL)), 0.15)

    def fit(uv: dict):
        best = None
        for a, b in combinations(uv, 2):
            if len(set(uv[a]) & set(uv[b])) < MIN_SHARED:
                continue
            for xyz, cams in _start(a, b, uv, float(np.exp(prior[0]))):
                # 2 枚以上に写った点だけ位置が決まる。
                names = [n for n in xyz if sum(n in uv[i] for i in cams) >= 2]
                if len(names) < MIN_SHARED:
                    continue
                obs = {}
                for i in cams:
                    see = [n for n in names if n in uv[i]]
                    obs[i] = ([names.index(n) for n in see], np.array([uv[i][n] for n in see]).reshape(-1, 2))
                cost, p, c, f = _bundle(np.array([xyz[n] for n in names]), cams, obs, scales, prior, prior[0])
                if any((q @ cv2.Rodrigues(k[:3])[0].T + k[3:6])[:, 2].min() <= 0 for k in c.values() for q in (p,)):
                    continue
                key = (-sum(len(o[0]) for o in obs.values()), cost)
                if best is None or key < best[0]:
                    best = (key, names, p, c, f)
        return best

    best = fit(uv)
    not_used = []
    while True:  # ずれの大きい点を 1 つずつ外して解き直す
        if best is None:
            raise ValueError(f"the images do not share enough points (at least {MIN_SHARED} of the same points in 2 or more images are needed)")
        _, names, p, cams, f = best
        err = {
            (i, n): float(np.linalg.norm(_project(p[[k]], c, np.exp(f))[0] - uv[i][n]) / scales[i] * 100)
            for i, c in cams.items() for k, n in enumerate(names) if n in uv[i]
        }  # fmt: skip
        worst = max(err, key=err.get)
        if err[worst] <= POINT_LIMIT or len(uv[worst[0]]) <= MIN_SHARED or len(not_used) >= 8:
            break
        not_used.append(worst)
        uv = {i: {n: q for n, q in u.items() if (i, n) != worst} for i, u in uv.items()}
        best = fit(uv)
    error = {i: float(np.sqrt(np.mean([e**2 for (j, _), e in err.items() if j == i]))) for i in cams}
    return {"xyz": dict(zip(names, p)), "error": error, "not_used": not_used}
