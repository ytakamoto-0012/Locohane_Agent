"""本体の側面から出ている物（プラグ・ケーブル）が、どの面のどこに付いているかを、全画像から計算で求める。

LLM には画像の中の位置だけを聞く。「背面にあるか」を言葉で聞くと取り違えるので、
面はカメラの位置から決める。4 つの側面それぞれに付いていると仮定し、全画像の点に最も合う面を選ぶ。
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
from PIL import Image
from scipy.optimize import least_squares

from _common import MAYBE_POINT, QUAD, ask_images, quad_to_pixels, to_pixels
from _views import project, ray

_ROUNDS = 3
_KEYS = ("root", "end")
_OUT = {"front": (0, 1, 0), "rear": (0, -1, 0), "left": (-1, 0, 0), "right": (1, 0, 0)}
_PROMPT = """The image shows a {obj} (the body). Look for a cable or plug that comes out of the side of the body.
- seen: "yes" if you can see where a plug or cable is attached to the body, "no" if nothing is attached or the place is hidden.
- root: [x, y] of the middle of the plug or cable exactly where it touches the body.
- end: [x, y] of the middle of the place where the thick plug ends and becomes the thin cable.
Coordinates are normalized to 0-1000. Give null for points that cannot be seen.
Output only JSON like {{"seen": "yes", "root": [400, 500], "end": [300, 520]}}."""
_SCHEMA = {
    "type": "object",
    "properties": {"seen": {"enum": ["yes", "no"]}, **dict.fromkeys(_KEYS, MAYBE_POINT)},
    "required": ["seen", *_KEYS],
}

_PLUG_PROMPT = """The image shows a plug at the end of a cable. The plug is pushed into the side of a {obj}.
Give the four corners of the upper face of the thick part of the plug (its housing, not the thin cable), as [x, y] normalized to 0-1000, in order around the face, starting with the two corners next to the body.
Give null if the plug cannot be seen.
Output only JSON like {{"corners": [[400, 300], [500, 300], [500, 500], [400, 500]]}}."""
_PLUG_SCHEMA = {"type": "object", "properties": {"corners": {"anyOf": [QUAD, {"type": "null"}]}}, "required": ["corners"]}


def _region(d: dict, view: dict) -> tuple[int, int, int, int]:
    """本体と、その周りのプラグが入る広めの範囲。"""
    q = project(np.array([(x, y, z) for x in (-d["width"] / 2, d["width"] / 2) for y in (0, d["depth"]) for z in (0, max(d["height_rear"], d["height_front"]))]), view)
    k = 0.75 * float(np.ptp(q, 0).max())
    (x0, y0), (x1, y1), (w, h) = q.min(0) - k, q.max(0) + k, view["size"]
    return max(0, int(x0)), max(0, int(y0)), min(w, int(x1)), min(h, int(y1))


def _at(d: dict, face: str, u: float, z: float) -> np.ndarray:
    return {"front": np.array([u, d["depth"], z]), "rear": np.array([u, 0, z]), "left": np.array([-d["width"] / 2, u, z]), "right": np.array([d["width"] / 2, u, z])}[face]


def _range(d: dict, face: str) -> tuple[float, float]:
    """面の横方向の端から端。"""
    return (-d["width"] / 2, d["width"] / 2) if face in ("front", "rear") else (0.0, d["depth"])


def _fit(d: dict, face: str, seen: list[tuple[dict, dict]]) -> float:
    """その面に付いているとしたときの、画像の点とのずれ（本体の大きさに対する比）。"""
    w, high = d["width"], max(d["height_rear"], d["height_front"])
    low, top = _range(d, face)
    n = np.array(_OUT[face], float)

    def off(p: np.ndarray) -> np.ndarray:
        root = _at(d, face, p[0], p[1])
        out = []
        for view, q in seen:
            size = view["focal_px"] * w / np.linalg.norm(view["translation"])
            for key, at in (("root", root), ("end", root + n * p[2])):
                if q.get(key) is not None:
                    out.append((project(at[None], view)[0] - q[key]) / size)
        return np.ravel(out)

    start = [(low + top) / 2, high / 2, 0.4 * w]
    r = least_squares(off, start, bounds=([low, 0, 0.03 * w], [top, high, 1.5 * w]), loss="soft_l1", f_scale=0.05)
    return float(np.median(np.linalg.norm(off(r.x).reshape(-1, 2), axis=1)))


def find_face(m: dict, answers: dict[int, list[dict]]) -> str | None:
    """{画像: [{"root": 画素, "end": …}]} から、付いている面。言い切れなければ None。"""
    views = {v["number"]: v for v in m["views"]}
    seen = [(views[i], q) for i, a in answers.items() for q in a if q.get("root") is not None and q.get("end") is not None]
    if len({v["number"] for v, _ in seen}) < 2:
        return None
    score = {face: _fit(m["dimensions"], face, seen) for face in _OUT}
    face, second = sorted(score, key=score.get)[:2]
    return None if score[face] > 0.35 or score[face] > 0.5 * score[second] else face


def _plate(d: dict, face: str, p: np.ndarray) -> np.ndarray:
    """プラグの上面の四隅。p = [面の上の横位置, 上面の高さ, 長さ, 幅, 本体とのすき間]。"""
    n = np.array(_OUT[face], float)
    side = np.abs(np.cross(n, [0, 0, 1]))
    root = _at(d, face, p[0], p[1])
    return np.array([root + n * (p[4] + t) + side * s * p[3] / 2 for t, s in ((0, -1), (0, 1), (p[2], 1), (p[2], -1))])


def fit_plug(d: dict, face: str, seen: list[tuple[dict, np.ndarray]]) -> np.ndarray:
    """全画像の「上面の四隅」に合うプラグ。角の順番は画像ごとに違ってよい。"""
    w, (low, high) = d["width"], _range(d, face)

    def off(p: np.ndarray) -> np.ndarray:
        out = []
        for view, corners in seen:
            q = project(_plate(d, face, p), view)
            orders = [np.roll(c, r, 0) for c in (corners, corners[::-1]) for r in range(4)]
            out.append((q - min(orders, key=lambda c: np.abs(c - q).sum())) / (view["focal_px"] * w / np.linalg.norm(view["translation"])))
        return np.ravel(out)

    top = max(d["height_rear"], d["height_front"])
    bounds = [low, 0, 0.03 * w, 0.03 * w, 0], [high, top, 1.5 * w, w, 0.1 * w]
    starts = [[(low + high) / 2, z * top, 0.4 * w, k * w, 0.03 * w] for z in (0.2, 0.5, 0.8) for k in (0.15, 0.3)]
    return min((least_squares(off, p, bounds=bounds, loss="soft_l1", f_scale=0.03) for p in starts), key=lambda r: r.cost).x


def _facing(v: dict, d: dict, face: str) -> tuple[float, float]:
    """(その面をどれだけ正面から見ているか, どれだけ上から見ているか)。"""
    away = ray(np.array(v["size"]) / 2, v)[0] - _at(d, face, sum(_range(d, face)) / 2, 0)
    away /= np.linalg.norm(away)
    return float(away @ _OUT[face]), float(away[2])


def find_attached(m: dict, images: dict[int, Image.Image], tmp: Path, again: bool) -> dict | None:
    """付いている物の面と位置・大きさ（mm）。

    Returns:
        None: 何も付いていない、または決められない。"z" は中心の高さ。"estimated" は画像から測れず見当で入れた項目。
    """
    d, views = m["dimensions"], {v["number"]: v for v in m["views"]}
    region = {i: _region(d, v) for i, v in views.items()}

    def read(a: dict, box: list[float]) -> dict:
        return {k: to_pixels(a.get(k), box) for k in _KEYS} if a.get("seen") == "yes" else {}

    parts = {i: images[i].crop(region[i]) for i in views}
    answers, _ = ask_images(parts, f"{m['object']} attached", _PROMPT.format(obj=m["object"]), _SCHEMA, read, tmp, again, whole=True, rounds=_ROUNDS)
    moved = {i: [{k: None if p is None else np.add(p, region[i][:2]) for k, p in q.items()} for q in a if q] for i, a in answers.items()}
    face = find_face(m, {i: a for i, a in moved.items() if len(a) >= 2})
    if face is None:
        return None

    # 根元の中心を 1 点で聞くと角を答えることがあるので、面が決まったら、プラグだけを拡大して上面の四隅を聞く。
    w, n = d["width"], np.array(_OUT[face], float)
    side = np.abs(np.cross(n, [0, 0, 1]))
    middle = _at(d, face, sum(_range(d, face)) / 2, 0)
    around = np.array([middle + n * t + side * u + np.array([0, 0, z]) for t in (0, 0.6 * w) for u in (-0.3 * w, 0.3 * w) for z in (0, 0.7 * d["height_rear"])])
    boxes, high = {}, False
    for i, v in views.items():
        front, above = _facing(v, d, face)
        if (front > 0 or above > 0.8) and above > 0.2:  # 上面が見える画像だけ
            q = project(around, v)
            boxes[i] = [float(k) for k in (*q.min(0), *q.max(0))]
            x0, y0, x1, y1 = boxes[i]
            if x1 <= 0 or y1 <= 0 or x0 >= v["size"][0] or y0 >= v["size"][1]:
                del boxes[i]
    if not boxes:
        return None
    answers, _ = ask_images(
        {i: images[i] for i in boxes}, f"{m['object']} plug", _PLUG_PROMPT.format(obj=m["object"]), _PLUG_SCHEMA,
        lambda a, box: quad_to_pixels(a.get("corners"), box), tmp, again, rounds=4, boxes=boxes,
    )  # fmt: skip
    seen = [(views[i], np.array(q)) for i, a in answers.items() for q in a]
    if len(seen) < 3:
        return None
    u, top, length, width, gap = fit_plug(d, face, seen)
    # 真上からの画像だけでは、高さは決まらない。
    known = len(answers) >= 2 and any(_facing(views[i], d, face)[0] > 0.3 for i in answers)
    thick = 0.55 * width
    z = max(top - thick / 2, thick / 2) if known else (d["height_front"] if face == "front" else d["height_rear"] if face == "rear" else (d["height_rear"] + d["height_front"]) / 2) / 2
    size = {"x" if face in ("front", "rear") else "y": u, "z": z, "length": length + gap, "width": width, "thickness": thick}
    return {"name": "plug with cable", "face": face, **{k: round(float(v), 2) for k, v in size.items()}, "estimated": ["thickness"] if known else ["z", "thickness"]}
