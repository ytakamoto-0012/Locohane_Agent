"""画像上の点（角・印・くぼみの位置）から、箱形・くさび形の寸法比とカメラの位置を求める。

座標系: 幅 W=1。x は左右（中心 0）、y は後ろ（印のある側）0 → 前 D、z は底 0 → 上。
点の名前: t=上面 / b=底 + R=後ろ / F=前 + L/R、m=印の中心、i<番号>=くぼみの角（同じ RL/RR/FR/FL）。

LLM は見えていない角も答えることがある。そのまま使うと高さが大きくずれるので、次の順に捨てる:
上面の内側に落ちた底の角 → 求めた形から見て裏に隠れる底の角 → ずれの大きい点 → ずれの大きい画像。
"""

from __future__ import annotations

import cv2
import numpy as np
from PIL import Image
from scipy.ndimage import map_coordinates
from scipy.optimize import least_squares
from scipy.sparse import lil_matrix
from scipy.spatial import ConvexHull

from _common import FOCAL, agree

CORNERS = ("RL", "RR", "FR", "FL")
POINT_LIMIT = 4.0  # 点のずれの上限（写っている物の大きさに対する %）
IMAGE_LIMIT = 3.0  # 画像ごとのずれ（RMS）の上限（%）
OUTER_PEAK = 0.6  # 外側の線とみなす強さ（いちばん強い線に対する比）
LINE_LIMIT = 1.5  # 台座の線のずれの上限（%）。LLM の読みのばらつきはこれより小さい
NO_BASE = np.zeros(2)
NO_MARK = "the mark is not visible on the top face"


def _area(q: np.ndarray) -> float:
    x, y = q[:, 0], q[:, 1]
    return float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1))) / 2


def label_points(ans: dict, turn: int | None = None) -> tuple[dict[str, np.ndarray], str]:
    """LLM の答え（画素座標）に名前を付ける。前後左右は印の位置から決める。

    Args:
        ans: top（4点）/ bottom（4点か None）/ mark（1点か None）/ insets（4点か None のリスト）。
        turn: 後ろの辺が top の何番目の辺か（0〜3）。指定すると印とくぼみを使わず、上面と底の角だけに名前を付ける。

    Returns:
        ({名前: 座標}, 使えないときの理由)。
    """
    top = np.array(ans["top"], float)
    bottom = list(ans["bottom"])
    if _area(top) < 0:  # 画像上で時計回りにそろえる
        top, bottom = top[::-1], bottom[::-1]
    size = np.ptp(top, 0).max()
    sides = np.linalg.norm(top - np.roll(top, -1, 0), axis=1)
    if size <= 0 or sides.min() < 0.06 * size or _area(top) < 0.06 * size * size or not cv2.isContourConvex(np.float32(top)):
        return {}, "the top face is seen too flat, or its corners could not be found"
    h = cv2.getPerspectiveTransform(np.float32(top), np.float32([[0, 0], [1, 0], [1, 1], [0, 1]]))

    def flat(p) -> np.ndarray:
        q = h @ np.array([p[0], p[1], 1.0])
        return q[:2] / q[2]

    pts: dict[str, np.ndarray] = {}
    if turn is None:
        if ans["mark"] is None:
            return {}, NO_MARK
        u, v = flat(ans["mark"]) - 0.5
        if max(abs(u), abs(v)) > 0.5:
            return {}, NO_MARK
        k = int(np.argmax([-v, u, v, -u]))  # 印に近い辺（=後ろ）が top の何番目の辺か
        pts["m"] = np.array(ans["mark"], float)
    else:
        k = turn
    contour = np.float32(top)
    seen: list[np.ndarray] = []
    for j in range(4):
        name = CORNERS[(j - k) % 4]
        pts["t" + name] = top[j]
        if bottom[j] is None:
            continue
        b = np.array(bottom[j], float)
        # 上面の内側・上面の角と同じ位置・他の底の角と同じ位置は、見えていない角の作り話。
        if cv2.pointPolygonTest(contour, (float(b[0]), float(b[1])), True) > -0.03 * size:
            continue
        if any(np.linalg.norm(b - s) < 0.05 * size for s in seen):
            continue
        seen.append(b)
        pts["b" + name] = b
    for n, inset in enumerate(ans.get("insets") or []):
        if inset is None or turn is not None:
            continue
        q = np.array([flat(p) for p in inset])
        c = q.mean(0)
        for p, f in zip(inset, q):
            d = f - c
            for _ in range(k):
                d = np.array([d[1], -d[0]])
            pts[f"i{n}" + ("R" if d[1] < 0 else "F") + ("L" if d[0] < 0 else "R")] = np.array(p, float)
    return pts, ""


def agreed_points(answers: list[dict]) -> tuple[dict[str, np.ndarray], str]:
    """同じ画像を何回か聞いた答えから、2 回以上一致した点だけを平均して返す（戻り値は label_points と同じ）。"""
    labelled, reasons = [], []
    for a in answers:
        pts, why = label_points(a)
        if why:
            reasons.append(why)
        else:
            labelled.append(pts)
    if len(labelled) < 2:
        return {}, reasons[0] if reasons else "the corners could not be found"
    size = float(np.median([np.ptp(np.array([p["t" + c] for c in CORNERS]), 0).max() for p in labelled]))
    out = agree(labelled, size)
    if sum(n[0] == "t" for n in out) < 3 or len(out) < 5:
        return {}, "the corners differed each time the LLM was asked"
    if len([n for n in out if n[0] == "t"]) == 3:  # 姿勢の初期値に 4 点要るので、残り 1 点は平行四辺形で補う（後で外れ値なら捨てる）
        k = next(j for j, c in enumerate(CORNERS) if "t" + c not in out)
        out["t" + CORNERS[k]] = out["t" + CORNERS[k - 1]] + out["t" + CORNERS[(k + 1) % 4]] - out["t" + CORNERS[(k + 2) % 4]]
    return out, ""


def _xyz(names: list[str], g: np.ndarray) -> np.ndarray:
    """形 g = [D, Hr, Hf, mx, my, (cx, cy, w, h)…] の点の座標。"""
    d, hr, hf = g[:3]
    out = []
    for n in names:
        if n == "m":
            x, y = g[3], g[4]
        elif n[0] == "i":
            cx, cy, w, h = g[5 + 4 * int(n[1:-2]) :][:4]
            x = cx + (w / 2 if n[-1] == "R" else -w / 2)
            y = cy + (h / 2 if n[-2] == "F" else -h / 2)
        else:
            x = 0.5 if n[2] == "R" else -0.5
            y = d if n[1] == "F" else 0.0
        out.append((x, y, 0.0 if n[0] == "b" else hr + (hf - hr) * y / d))
    return np.array(out)


def project(xyz: np.ndarray, cam: np.ndarray, focal: float, size: tuple[int, int]) -> np.ndarray:
    """cam=[回転3, tx, ty, log z] で画素座標へ写す（x 右・y 手前・z 上 → 画像は y 下）。"""
    q = (np.asarray(xyz) * [1, 1, -1]) @ cv2.Rodrigues(np.asarray(cam[:3], float))[0].T + [cam[3], cam[4], np.exp(cam[5])]
    return q[:, :2] / np.maximum(q[:, 2:], 0.05) * focal * max(size) + [size[0] / 2, size[1] / 2]


def _hidden_bottoms(g: np.ndarray, cam: np.ndarray) -> set[str]:
    """求めた形で、箱の裏に隠れる底の角（その角に接する側面が両方とも裏向き）。"""
    r = cv2.Rodrigues(np.asarray(cam[:3], float))[0]
    x, y, _ = (-r.T @ np.array([cam[3], cam[4], np.exp(cam[5])])).tolist()
    face = {"R": y < 0, "F": y > g[0]}
    side = {"L": x < -0.5, "R": x > 0.5}
    return {"b" + c for c in CORNERS if not face[c[0]] and not side[c[1]]}


def _start_cams(pts: dict, g: np.ndarray, size: tuple[int, int], scale: float, focal: float = FOCAL) -> np.ndarray:
    names = list(pts)
    p = np.array([pts[n] for n in names])
    flat = [i for i, n in enumerate(names) if n[0] == "t"]
    obj = _xyz([names[i] for i in flat], g) * [1, 1, -1]
    # 傾いた上面を z=0 の面に置き直して、平面の姿勢推定（解が 2 つ出る）を使う。
    a = np.arctan2(obj[:, 2].max() - obj[:, 2].min(), g[0]) * np.sign(g[1] - g[2] or 1)
    tilt = cv2.Rodrigues(np.array([-a, 0, 0]))[0]
    local = obj @ tilt.T
    z0 = local[:, 2].mean()
    f = focal * max(size)
    k = np.array([[f, 0, size[0] / 2], [0, f, size[1] / 2], [0, 0, 1.0]])
    plane = local - [0, 0, z0]
    plane[:, 2] = 0
    _, rv, tv, _ = cv2.solvePnPGeneric(plane, p[flat], k, None, flags=cv2.SOLVEPNP_IPPE)
    best = None
    for r, t in zip(rv, tv):
        rot = cv2.Rodrigues(r)[0]
        tr = t.ravel() - rot @ np.array([0, 0, z0])
        c0 = np.r_[cv2.Rodrigues(rot @ tilt)[0].ravel(), tr[:2], np.log(max(tr[2], 0.3))]
        s = least_squares(
            lambda c: ((project(_xyz(names, g), c, focal, size) - p) / scale * 50).ravel(), c0, loss="soft_l1", max_nfev=30
        )
        if best is None or s.cost < best.cost:
            best = s
    return best.x


def focal_prior(focal: float | None) -> tuple[float, float]:
    """焦点距離の対数の (中心, ばらつき)。EXIF で分かっていれば狭くする。"""
    return (float(np.log(focal)), 0.04) if focal else (float(np.log(FOCAL)), 0.15)


def _joint(use: dict, sizes: dict, scales: dict, g0: np.ndarray, cams: dict, f0: float, prior: tuple[float, float], zoom: dict[int, float]):
    ids = list(use)
    ng = len(g0)
    names = {i: list(use[i]) for i in ids}
    obs = {i: np.array([use[i][n] for n in names[i]]) for i in ids}
    weight = {i: np.array([0.4 if n == "m" else 1.0 for n in names[i]])[:, None] for i in ids}

    def res(v: np.ndarray) -> np.ndarray:
        out = [[(v[ng] - prior[0]) / prior[1]], (v[1:3] - 0.4) * 0.3]
        for k, i in enumerate(ids):
            c = v[ng + 1 + 7 * k :][:7]
            p = project(_xyz(names[i], v[:ng]), c, np.exp(v[ng] + c[6]), sizes[i])
            out += [((p - obs[i]) / scales[i] * 100 * weight[i]).ravel(), [(c[6] - zoom.get(i, 0.0)) / 0.03]]
        return np.concatenate(out)

    x0 = np.r_[g0, f0, np.concatenate([np.r_[cams[i], zoom.get(i, 0.0)] if len(cams[i]) == 6 else cams[i] for i in ids])]
    lo = np.full(len(x0), -np.inf)
    lo[:3] = 0.02
    s = least_squares(res, x0, bounds=(lo, np.inf), loss="cauchy", f_scale=1.5, x_scale="jac", max_nfev=120)
    return s, {i: s.x[ng + 1 + 7 * k :][:7] for k, i in enumerate(ids)}


def _errors(pts: dict, g, cam, f, size, scale) -> dict[str, float]:
    names = list(pts)
    d = np.linalg.norm(project(_xyz(names, g), cam, np.exp(f + cam[6]), size) - np.array([pts[n] for n in names]), axis=1)
    return dict(zip(names, (d / scale * 100).tolist()))


def solve(points: dict[int, dict], sizes: dict[int, tuple[int, int]], n_insets: int = 0, focal: float | None = None, zoom: dict[int, float] | None = None) -> dict:
    """全画像に同時に合う形を求める。

    zoom は画像ごとの焦点距離の比の対数（_common.split_focal）。

    Returns:
        shape / cams / focal / error（画像ごとの RMS %）/ points（画像ごとの採用した点）/ dropped（使わなかった画像と理由）。
    """
    scales = {i: float(np.ptp(np.array(list(p.values())), 0).max()) for i, p in points.items()}
    prior, zoom = focal_prior(focal), zoom or {}
    active = dict(points)
    dropped: dict[int, str] = {}
    while True:
        if len(active) < 2:
            raise ValueError("fewer than 2 images agree on one shape")
        best = None
        for hr, hf in ((0.6, 0.3), (0.3, 0.3), (0.3, 0.6)):
            for d in (1.0, 1.6):
                g0 = np.r_[d, hr, hf, 0, 0.25 * d, np.tile([0, 0.6 * d, 0.3, 0.3], n_insets)]
                cams = {i: _start_cams(p, g0, sizes[i], scales[i], np.exp(prior[0] + zoom.get(i, 0.0))) for i, p in active.items()}
                s, c = _joint(active, sizes, scales, g0, cams, prior[0], prior, zoom)
                if best is None or s.cost < best[0].cost:
                    best = (s, c)
        s, cams = best
        ng = 5 + 4 * n_insets
        used = active
        for _ in range(6):
            g, f = s.x[:ng], s.x[ng]
            new = {}
            for i, p in active.items():
                e = _errors(p, g, cams[i], f, sizes[i], scales[i])
                hidden = _hidden_bottoms(g, cams[i])
                new[i] = {n: q for n, q in p.items() if n not in hidden and e[n] <= POINT_LIMIT}
            if any(len(q) < 5 for q in new.values()) or {i: set(q) for i, q in new.items()} == {i: set(q) for i, q in used.items()}:
                used = {i: q if len(q) >= 5 else used[i] for i, q in new.items()}
                break
            used = new
            s, cams = _joint(used, sizes, scales, g, cams, f, prior, zoom)
        g, f = s.x[:ng], s.x[ng]
        rms = {i: float(np.sqrt(np.mean(np.square(list(_errors(q, g, cams[i], f, sizes[i], scales[i]).values()))))) for i, q in used.items()}
        bad = {i: r for i, r in rms.items() if r > IMAGE_LIMIT or len(used[i]) < 0.6 * len(active[i])}
        if not bad:
            break
        worst = max(bad, key=lambda i: rms[i])
        dropped[worst] = "its points do not fit the shape seen in the other images"
        active = {i: p for i, p in active.items() if i != worst}
    return {"shape": g, "cams": cams, "focal": float(np.exp(f)), "error": rms, "points": used, "dropped": dropped}


EDGES = [("t" + CORNERS[k], "t" + CORNERS[(k + 1) % 4]) for k in range(4)]
EDGES += [("b" + CORNERS[k], "b" + CORNERS[(k + 1) % 4]) for k in range(4)] + [("t" + c, "b" + c) for c in CORNERS]
_ROUNDS = (0.045, 0.03, 0.02, 0.015)  # 稜線を探す幅（物の大きさに対する比）を狭めていく
_SAMPLES = 10  # 1 本の稜線を調べる点の数


def _find_edges(gray: np.ndarray, k: float, scale: float, g, cam, f, size, half: float) -> list[tuple]:
    """求めた形の稜線の近くで、画像の明るさが最も急に変わる位置を探す。[(端1, 端2, 位置 0〜1, 法線, 画素座標)]"""
    hidden = _hidden_bottoms(g, cam)
    offsets = np.linspace(-half, half, 41)
    t = np.linspace(0.15, 0.85, _SAMPLES)
    found = []
    for a, b in EDGES:
        if a in hidden or b in hidden:
            continue
        ends = _xyz([a, b], g)
        uv = project(ends[0] + (ends[1] - ends[0]) * t[:, None], cam, np.exp(f + cam[6]), size)
        d = uv[-1] - uv[0]
        length = float(np.linalg.norm(d))
        if length < 0.08 * scale:
            continue
        normal = np.array([-d[1], d[0]]) / length
        s = uv[:, None] + offsets[None, :, None] * scale * normal
        v = map_coordinates(gray, [s[..., 1] * k, s[..., 0] * k], order=1, mode="nearest")
        # 稜線に沿ってならしてから山を探す（傷・ほこり・文字に引かれにくくする）。
        slope = cv2.GaussianBlur(np.abs(np.gradient(v, axis=1)).astype(np.float32), (0, 0), sigmaX=1, sigmaY=2)
        slope *= np.exp(-((offsets / half) ** 2)).astype(np.float32)
        j = slope.argmax(1)
        clear = slope.max(1) / (np.median(slope, 1) + 0.004) > 1.8
        found += [(a, b, t[m], normal, uv[m] + offsets[j[m]] * scale * normal) for m in range(len(t)) if clear[m] and 0 < j[m] < 40]
    return found


def _views(result: dict, images: dict[int, Image.Image], ids: list[int]) -> dict[int, tuple[np.ndarray, float, float]]:
    """画像ごとの (明るさの対数をぼかした画像, 縮小率, 写っている物の大きさ px)。"""
    view = {}
    f = np.log(result["focal"])
    for i in ids:
        cam = result["cams"][i]
        q = project(_xyz([a for a, _ in EDGES], result["shape"]), cam, np.exp(f + cam[6]), images[i].size)
        scale = float(np.ptp(q, 0).max())
        k = min(1.0, 700 / scale)
        im = images[i].convert("L")
        im = im.resize((round(im.width * k), round(im.height * k)), Image.LANCZOS)
        view[i] = (cv2.GaussianBlur(np.log(np.asarray(im, np.float32) + 8), (0, 0), 2.5), k, scale)
    return view


def snap(result: dict, images: dict[int, Image.Image], focal: float | None = None, without: int | None = None, zoom: dict[int, float] | None = None) -> np.ndarray:
    """LLM の点で求めた形を、画像の稜線に合うように動かす。形を返し、without が None なら result も更新する。

    LLM の点は数 % ばらつくが、稜線の位置は画像から正確に読める。LLM の点は弱い重みで残し、別の線に合うのを防ぐ。
    """
    g, f = result["shape"].copy(), float(np.log(result["focal"]))
    ng, ids = len(g), [i for i in result["cams"] if i != without]
    cams = {i: result["cams"][i].copy() for i in ids}
    prior, zoom = focal_prior(focal), zoom or {}
    view = _views(result, images, ids)
    for half in _ROUNDS:
        lines = {}
        for i in ids:
            found = _find_edges(*view[i], g, cams[i], f, images[i].size, half)
            if found:
                lines[i] = ([x[0] for x in found], [x[1] for x in found], *(np.array([x[n] for x in found]) for n in (2, 3, 4)))

        def res(v: np.ndarray) -> np.ndarray:
            out = [[(v[ng] - prior[0]) / prior[1]]]
            for n, i in enumerate(ids):
                c, size, scale = v[ng + 1 + 7 * n :][:7], images[i].size, view[i][2]
                out.append([(c[6] - zoom.get(i, 0.0)) / 0.03])
                fc = np.exp(v[ng] + c[6])
                if i in lines:
                    a, b, t, normal, seen = lines[i]
                    pa, pb = _xyz(a, v[:ng]), _xyz(b, v[:ng])
                    out.append(((project(pa + (pb - pa) * t[:, None], c, fc, size) - seen) * normal).sum(1) / scale * 50)
                if pts := result["points"].get(i):
                    names = list(pts)
                    out.append(((project(_xyz(names, v[:ng]), c, fc, size) - np.array([pts[m] for m in names])) / scale * 10).ravel())
            return np.concatenate(out)

        x0 = np.r_[g, f, np.concatenate([cams[i] for i in ids])]
        lo = np.full(len(x0), -np.inf)
        lo[:3] = 0.02
        s = least_squares(res, x0, bounds=(lo, np.inf), loss="cauchy", f_scale=0.5, x_scale="jac", max_nfev=40)
        g, f = s.x[:ng], float(s.x[ng])
        cams = {i: s.x[ng + 1 + 7 * n :][:7] for n, i in enumerate(ids)}
    if without is None:
        result.update(shape=g, focal=float(np.exp(f)), cams=cams)
        # 形の良し悪しは、LLM の点のばらつきではなく、画像の稜線とのずれで表す。
        result["error"], result["lost"] = {}, set()  # lost = 形の稜線が見つからなかった画像（ずれは探した幅より大きく、値は分からない）
        for i in ids:
            gray, k, scale = view[i]
            size = images[i].size
            off = []
            for a, b, t, normal, seen in _find_edges(gray, k, scale, g, cams[i], f, size, _ROUNDS[0]):
                ends = _xyz([a, b], g)
                uv = project(ends[:1] + (ends[1:] - ends[:1]) * t, cams[i], np.exp(f + cams[i][6]), size)[0]
                off.append(abs(float((uv - seen) @ normal)) / scale * 100)
            result["error"][i] = float(np.mean(off)) if len(off) >= 10 else 100 * _ROUNDS[0]
            if len(off) < 10:
                result["lost"].add(i)
    return g


def _rounded(g: np.ndarray, side: float, top: float, base: np.ndarray = NO_BASE) -> np.ndarray:
    """縦の角を side、上の縁を top の半径で丸めた立体の表面の点（輪郭を求めるため）。base = 台座の (内側への引っ込み, 高さ)。"""
    d, hr, hf = g[:3]
    top = min(top, side)
    a = np.linspace(0, np.pi / 2, 6)

    def ring(inset: float) -> np.ndarray:
        r = max(side - inset, 0.0)
        return np.vstack([
            np.c_[sx * (0.5 - side) + r * np.cos(a + n * np.pi / 2), d / 2 + sy * (d / 2 - side) + r * np.sin(a + n * np.pi / 2)]
            for n, (sx, sy) in enumerate(((1, 1), (-1, 1), (-1, -1), (1, -1)))
        ])  # fmt: skip

    q = ring(0)
    foot = ring(base[0])
    out = [np.c_[foot, np.zeros(len(foot))], np.c_[q, np.full(len(q), base[1])]]
    for t in a:
        q = ring(top * (1 - np.cos(t)))
        out.append(np.c_[q, hr + (hf - hr) * q[:, 1] / d - top * (1 - np.sin(t))])
    return np.vstack(out)


def _hull(p: np.ndarray) -> np.ndarray:
    return p[ConvexHull(p).vertices]


def _hull_distance(p: np.ndarray, h: np.ndarray) -> np.ndarray:
    """凸な輪郭 h までの距離（内側は負）。"""
    d = np.roll(h, -1, 0) - h
    t = np.clip(((p[:, None] - h) * d).sum(2) / (d * d).sum(1), 0, 1)
    near = np.linalg.norm(p[:, None] - (h + t[..., None] * d), axis=2).min(1)
    inside = (d[:, 0] * (p[:, None, 1] - h[:, 1]) - d[:, 1] * (p[:, None, 0] - h[:, 0]) >= 0).all(1)
    return near * np.where(inside, -1, 1)


def _outline_points(gray: np.ndarray, k: float, scale: float, h: np.ndarray, half: float, outer: bool = False) -> np.ndarray:
    """求めた輪郭 h の近くで、画像の明るさが最も急に変わる点。

    outer: いちばん強い線ではなく、はっきりした線のうち外側のものを選ぶ（台座があると、輪郭のすぐ内側に壁の下端の強い線があるため）。
    """
    c = np.vstack([h, h[:1]])
    length = np.r_[0, np.cumsum(np.linalg.norm(np.diff(c, axis=0), axis=1))]
    u = np.linspace(0, length[-1], 121)[:-1]
    p = np.c_[np.interp(u, length, c[:, 0]), np.interp(u, length, c[:, 1])]
    d = np.diff(c, axis=0)[np.clip(np.searchsorted(length, u, "right") - 1, 0, len(h) - 1)]
    normal = np.c_[d[:, 1], -d[:, 0]] / np.linalg.norm(d, axis=1)[:, None]
    offsets = np.linspace(-half, half, 41)
    s = p[:, None] + offsets[None, :, None] * scale * normal[:, None]
    v = map_coordinates(gray, [s[..., 1] * k, s[..., 0] * k], order=1, mode="nearest")
    slope = cv2.GaussianBlur(np.abs(np.gradient(v, axis=1)).astype(np.float32), (0, 0), sigmaX=1, sigmaY=1.5)
    slope *= np.exp(-((offsets / half) ** 2)).astype(np.float32)
    j = slope.argmax(1)
    if outer:
        peak = np.zeros(slope.shape, bool)
        peak[:, 1:-1] = (slope[:, 1:-1] >= slope[:, :-2]) & (slope[:, 1:-1] >= slope[:, 2:])
        peak &= slope >= OUTER_PEAK * slope.max(1, keepdims=True)
        outward = ((p - h.mean(0)) * normal).sum(1) > 0
        last = slope.shape[1] - 1 - peak[:, ::-1].argmax(1)
        j = np.where(peak.any(1), np.where(outward, last, peak.argmax(1)), j)
    ok = (j > 0) & (j < 40) & (slope.max(1) / (np.median(slope, 1) + 0.004) > 1.8)
    return (p + offsets[j][:, None] * scale * normal)[ok]


def _side_line(face: str, kind: str, g: np.ndarray, base: np.ndarray) -> np.ndarray:
    """側面の下の線の両端。wall = 壁の下端、desk = 台座が机に接する線。"""
    e, z = (0.0, base[1]) if kind == "wall" else (base[0], 0.0)
    if face in ("front", "rear"):
        y = g[0] - e if face == "front" else e
        return np.array([(-0.4, y, z), (0.4, y, z)])
    x = (e - 0.5) * (1 if face == "left" else -1)
    return np.array([(x, 0.1 * g[0], z), (x, 0.9 * g[0], z)])


def fit_rounding(result: dict, images: dict[int, Image.Image], lines: list[tuple] | None = None, without: int | None = None) -> tuple[float, float, np.ndarray]:
    """角の丸い立体の輪郭が画像に合うように、丸み・台座・寸法・カメラを同時に動かす。

    result を更新し、(縦の角の半径, 上の縁の半径, 台座の (引っ込み, 高さ)) を返す。
    角が丸いと「角の点」は画像に写っていないので、点ではなく輪郭（投影した表面の凸包）で合わせる。
    lines は _base.find_base が読んだ線。1 枚ずつの読みは参考値なので、弱い重みで全画像の輪郭と一緒に合わせる。

    Args:
        lines: None なら台座の無い形として求める。
        without: この画像を外して求める（ばらつきの見積もり用）。result は書き換えない。
    """
    ids = [i for i in result["cams"] if i != without]
    view = _views(result, images, ids)
    focal = {i: float(result["focal"] * np.exp(result["cams"][i][6])) for i in ids}
    first = {i: result["cams"][i][:6].copy() for i in ids}
    g0 = result["shape"][:3].copy()
    m = 8 if lines else 6  # カメラより前にある変数の数
    lines = [t for t in lines or [] if t[0] in ids]
    # 台座があると、底まで真っすぐな箱として求めたここまでの形とカメラは偏っているので、大きく動けるようにする。
    loose = 10.0 if m == 8 else 1.0
    head = np.r_[g0, 0.08, 0.05, 0.0, [0.04, 0.04][: m - 6]]
    corners = {i: {n: p for n, p in result.get("points", {}).get(i, {}).items() if n[0] == "t"} for i in ids}
    x = np.r_[head, np.concatenate([first[i] for i in ids])]
    low = np.r_[[0.02] * 3, 0.005, 0.002, -0.2, [0.0, 0.0][: m - 6], np.full(6 * len(ids), -np.inf)]
    high = np.r_[[50.0] * 3, min(0.4, 0.45 * g0[0]), min(0.25, 0.8 * g0[1:3].min()), 0.2, [0.2, 0.5 * g0[1:3].min()][: m - 6], np.full(6 * len(ids), np.inf)]

    def solid(x: np.ndarray) -> np.ndarray:
        return _rounded(x[:3], x[3], x[4], x[6:8] if m == 8 else NO_BASE)

    def outline(x: np.ndarray, n: int, body: np.ndarray) -> np.ndarray:
        i = ids[n]
        return _hull(project(body, x[m + 6 * n :][:6], focal[i] * np.exp(x[5]), images[i].size))

    def off_lines(x: np.ndarray, n: int) -> np.ndarray:
        i, out = ids[n], []
        for _, face, kind, seen in (t for t in lines if t[0] == i):
            a, b = project(_side_line(face, kind, x[:3], x[6:8]), x[m + 6 * n :][:6], focal[i] * np.exp(x[5]), images[i].size)
            d = (b - a) / max(float(np.linalg.norm(b - a)), 1e-6)
            out.append(((seen - a) @ [-d[1], d[0]]) / view[i][2] * 50)
        return np.concatenate(out) if out else np.zeros(0)

    def off_corners(x: np.ndarray, n: int) -> np.ndarray:
        """LLM が答えた上面の角とのずれ。弱い重みで残し、背景の線など別の輪郭に合うのを防ぐ。"""
        i = ids[n]
        if not corners[i]:
            return np.zeros(0)
        p = project(_xyz(list(corners[i]), np.r_[x[:3], 0, 0]), x[m + 6 * n :][:6], focal[i] * np.exp(x[5]), images[i].size)
        return ((p - np.array(list(corners[i].values()))) / view[i][2] * 10).ravel()

    if lines:
        # 真っすぐな箱として合わせた形は、本体の下端を机との境目と取り違えていることがある。
        # 輪郭を探す前に、LLM が面ごとに読んだ線と上面の角だけに合わせて、出発点を決め直す。
        def start(x: np.ndarray) -> np.ndarray:
            out = [(x[:3] - g0) / 0.5, (x[3:5] - head[3:5]) / 0.01, [x[5] / 0.02], (x[6:8] - 0.04) / 0.1]
            for n, i in enumerate(ids):
                out += [off_lines(x, n) * 2, off_corners(x, n), (x[m + 6 * n :][:6] - first[i]) / 0.1]
            return np.concatenate(out)

        x = least_squares(start, np.clip(x, low, high), bounds=(low, high), loss="soft_l1", x_scale="jac", max_nfev=30).x
        g0, first = x[:3].copy(), {i: x[m + 6 * n :][:6].copy() for n, i in enumerate(ids)}
    for half in (*((0.06, 0.045) if m == 8 else ()), 0.03, 0.025, 0.02, 0.015):
        body = solid(x)
        seen = [_outline_points(*view[i], outline(x, n, body), half, m == 8) for n, i in enumerate(ids)]

        def res(x: np.ndarray) -> np.ndarray:
            body = solid(x)
            out = [(x[:3] - g0) / (0.03 * loose), (x[3:5] - [0.08, 0.05]) / 0.1, [x[5] / 0.02], (x[6:m] - 0.04) / 0.1]
            for n, i in enumerate(ids):
                c = x[m + 6 * n :][:6]
                out.append(_hull_distance(seen[n], outline(x, n, body)) / view[i][2] * 50 if len(seen[n]) else np.zeros(0))
                out.append((c - first[i]) / (np.array([0.02, 0.02, 0.02, 0.05, 0.05, 0.05]) * loose))
                out += [off_lines(x, n) * 2, off_corners(x, n)]
            return np.concatenate(out)

        # 画像ごとのカメラは他の画像の残差に効かないので、その分の計算を省く。
        rows = [len(s) + 6 + 3 * sum(t[0] == i for t in lines) + 2 * len(corners[i]) for i, s in zip(ids, seen)]
        sparse = lil_matrix((m + sum(rows), len(x)), dtype=int)
        sparse[:, :m] = 1
        row = m
        for n, size in enumerate(rows):
            sparse[row : row + size, m + 6 * n : m + 6 + 6 * n] = 1
            row += size
        x = least_squares(res, np.clip(x, low, high), bounds=(low, high), loss="soft_l1", f_scale=0.5, x_scale="jac", jac_sparsity=sparse, max_nfev=12).x
    found = float(x[3]), float(min(x[3], x[4])), x[6:8].copy() if m == 8 else NO_BASE
    if without is not None:
        return *found[:2], x[:3]
    body = solid(x)
    for n, i in enumerate(ids):
        # 合わせ込みより広い範囲で探す。狭いと、別の線に合ってしまった画像でもずれが小さく見える。
        p = _outline_points(*view[i], outline(x, n, body), 0.05, m == 8)
        if len(p) >= 15:
            result["error"][i] = float(np.abs(_hull_distance(p, outline(x, n, body))).mean() / view[i][2] * 100)
            result.get("lost", set()).discard(i)
        # 輪郭が本体の下端など別の線に合っていれば、LLM が面で読んだ線から離れるので、そのずれを使う。
        if len(off := np.abs(off_lines(x, n)) * 2) and np.median(off) > LINE_LIMIT:
            result["error"][i] = max(result["error"][i], float(np.median(off)))
        result["cams"][i] = np.r_[x[m + 6 * n :][:6], result["cams"][i][6]]
    result["shape"] = np.r_[x[:3], result["shape"][3:]]
    result["focal"] = float(result["focal"] * np.exp(x[5]))
    return found


def add_by_shape(result: dict, answers: dict[int, list[dict]], sizes: dict[int, tuple[int, int]], zoom: dict[int, float] | None = None) -> None:
    """印が見えない・合わなかった画像を、求まった形に当てはめて向きを決め、合えば result に加える（形は変えない）。

    形の確かめ（重ね合わせ画像）に使える画像を増やすためのもの。向きが 1 つに決まらない画像は加えない。
    """
    g, f = result["shape"], np.log(result["focal"])
    for i, asked in answers.items():
        fits, own = [], (zoom or {}).get(i, 0.0)
        for turn, ans in ((t, a) for t in range(4) for a in asked):
            pts, why = label_points(ans, turn)
            if why:
                continue
            scale = float(np.ptp(np.array(list(pts.values())), 0).max())
            cam = np.r_[_start_cams(pts, g, sizes[i], scale, np.exp(f + own)), own]
            hidden = _hidden_bottoms(g, cam)
            pts = {n: p for n, p in pts.items() if n not in hidden}
            names = list(pts)
            if len(names) < 6:
                continue
            obs = np.array([pts[n] for n in names])
            s = least_squares(
                lambda c: ((project(_xyz(names, g), c, np.exp(f + own), sizes[i]) - obs) / scale * 100).ravel(),
                cam[:6],
                loss="soft_l1",
                max_nfev=60,
            )
            cam = np.r_[s.x, own]
            e = np.array(list(_errors(pts, g, cam, f, sizes[i], scale).values()))
            fits.append((float(np.sqrt(np.mean(e**2))), cam, pts))
        fits.sort(key=lambda t: t[0])
        # 後ろの辺の向き（カメラから見た y 軸）が違う答えを「別の向き」として、次点とはっきり差があるか見る。
        front = [cv2.Rodrigues(c[:3])[0][:, 1] for _, c, _ in fits]
        other = [e for (e, _, _), v in zip(fits, front) if v @ front[0] < 0.7]
        if fits and fits[0][0] <= IMAGE_LIMIT and (not other or other[0] > 1.5 * fits[0][0]):
            result["error"][i], result["cams"][i], result["points"][i] = fits[0]
            result["dropped"].pop(i, None)
