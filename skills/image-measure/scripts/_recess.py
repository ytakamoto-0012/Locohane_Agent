"""上面の部品（--inset）のまわりの斜面と、部品が上面からどれだけ沈んでいるかを調べる。

「斜面か」と聞くと小さいモデルは「平ら」と答えがちなので、「四角の外側に明るい帯か暗い帯があるか」と見たままを聞く。
沈みの深さは、低い面ほど画像ごとに位置がずれて写ることを使い、全画像の模様がいちばん重なる深さを計算で探す。
"""

from __future__ import annotations

from itertools import combinations
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from _common import ask_images
from _views import plane, project
from grid_image import flatten

_SEEN = 0.3
_SIDES = ("left", "top", "right", "bottom")
_PROMPT = """The image shows a part of the flat top of an object, seen straight from above. In the middle there is this: {what}. Below it is called "the part".
Look at the surface just outside each of the 4 edges of the part. Is there a soft band along that edge that is brighter or darker than the rest of the surface further out?
- left, right, top, bottom: "bright", "dark" or "none" for the band along that edge.
- part: the box of the part as [left, top, right, bottom], 0-1000 of the image.
- all: the box of the part together with the bands around it, up to where the bands end, as [left, top, right, bottom], 0-1000 of the image. The same as part if there are no bands.
Output only JSON like {{"left": "none", "right": "none", "top": "none", "bottom": "none", "part": [300,300,700,700], "all": [300,300,700,700]}}."""
_BOX = {"type": "array", "items": {"type": "integer"}, "minItems": 4, "maxItems": 4}
_SCHEMA = {
    "type": "object",
    "properties": {**dict.fromkeys(_SIDES, {"enum": ["bright", "dark", "none"]}), "part": _BOX, "all": _BOX},
    "required": [*_SIDES, "part", "all"],
}


def _crop(m: dict, im: Image.Image, view: dict, part: dict) -> tuple[Image.Image, float] | None:
    """(部品のまわりを真上から見た画像, 1 画素の mm)。よく見えない画像なら None。"""
    flat, box, seen = flatten(m, im, view, "top")
    if seen < _SEEN:
        return None
    k = flat.width / (box[2] - box[0])
    w, h = 1.25 * part["width"], 1.25 * part["depth"]
    corner = [(part["x"] - w - box[0]) * k, (part["y"] - h - box[1]) * k, (part["x"] + w - box[0]) * k, (part["y"] + h - box[1]) * k]
    a = flat.crop((max(0, int(corner[0])), max(0, int(corner[1])), min(flat.width, int(corner[2])), min(flat.height, int(corner[3]))))
    zoom = 900 / a.width
    q = np.asarray(a.resize((900, round(a.height * zoom)), Image.LANCZOS), np.float32)
    low, high = np.percentile(q.max(2), [1, 97])
    q = 255 * np.clip((q - low) / max(high - low, 15), 0, 1) ** 0.7  # 斜面のわずかな明暗の差を見えるようにする
    return Image.fromarray(q.astype(np.uint8)), 1 / (k * zoom)


def find_slope(m: dict, images: dict[int, Image.Image], part: dict, what: str, tmp: Path, again: bool) -> dict | None:
    """部品のまわりが斜めに下がっていれば、その外側の縁 {x, y, width, depth}（mm）。無ければ None。"""
    crops = {v["number"]: c for v in m["views"] if (c := _crop(m, images[v["number"]], v, part))}

    def read(a: dict, box: list[float]) -> tuple | None:
        try:
            size = np.array([box[2] - box[0], box[3] - box[1]] * 2) / 1000
            wide = (np.array(a["all"], float) - np.array(a["part"], float)) * size * [-1, -1, 1, 1]
        except (KeyError, TypeError, ValueError):
            return None
        return [w if a.get(s) in ("bright", "dark") and w > 0 else 0.0 for s, w in zip(_SIDES, wide)] if wide.shape == (4,) else None

    answers, _ = ask_images({i: c[0] for i, c in crops.items()}, f"{m['object']} slope", _PROMPT.format(what=what), _SCHEMA, read, tmp, again, whole=True, rounds=3)
    yes, rows = 0, []
    for i, asked in answers.items():
        found = [np.array(a) * crops[i][1] for a in asked if any(a)]
        if 2 * len(found) > len(asked):
            yes += 1
            rows += found
    if yes < 2 or 2 * yes <= len(answers):
        return None
    rows = np.array(rows)
    # 光の向きによって見えない辺があるので、見えた答えだけの中央値を使い、どの画像でも見えない辺は他の辺の値で補う。
    usual = float(np.median(rows[rows > 0]))
    left, top, right, bottom = (float(np.median(c[c > 0])) if (c > 0).any() else usual for c in rows.T)
    d = m["dimensions"]
    x0, x1 = max(part["x"] - part["width"] / 2 - left, -d["width"] / 2), min(part["x"] + part["width"] / 2 + right, d["width"] / 2)
    y0, y1 = max(part["y"] - part["depth"] / 2 - top, 0.0), min(part["y"] + part["depth"] / 2 + bottom, d["depth"])
    return {"x": round((x0 + x1) / 2, 2), "y": round((y0 + y1) / 2, 2), "width": round(x1 - x0, 2), "depth": round(y1 - y0, 2)}


def find_sink(m: dict, images: dict[int, Image.Image], part: dict) -> float | None:
    """部品が上面から沈んでいる深さ（mm）。はっきり決まらなければ None。"""
    point, normal = plane(m, "top")
    normal = normal * np.sign(normal[2])
    w, h = 0.65 * part["width"], 0.65 * part["depth"]
    xy = np.array([(part["x"] + sx * w, part["y"] + sy * h) for sx, sy in ((-1, -1), (1, -1), (1, 1), (-1, 1))])
    top = np.c_[xy, point[2] - ((xy - point[:2]) @ normal[:2]) / normal[2]]
    size = (160, max(8, round(160 * h / w)))
    target = np.float32([[0, 0], [size[0], 0], size, [0, size[1]]])
    width = m["dimensions"]["width"]
    depths = np.arange(-0.06, 0.1501, 0.004) * width
    stacks = []
    for v in m["views"]:
        if flatten(m, images[v["number"]], v, "top")[2] < _SEEN:
            continue
        light = np.log(np.asarray(images[v["number"]].convert("L"), np.float32) + 6)
        rows = []
        for t in depths:
            matrix = cv2.getPerspectiveTransform(np.float32(project(top - normal * t, v)), target)
            a = cv2.GaussianBlur(cv2.warpPerspective(light, matrix, size, flags=cv2.INTER_AREA), (0, 0), 2.5)
            e = np.hypot(cv2.Sobel(a, cv2.CV_32F, 1, 0), cv2.Sobel(a, cv2.CV_32F, 0, 1))  # 明るさは画像ごとに違うので、境目の位置だけを比べる
            rows.append((e - e.mean()) / max(float(e.std()), 1e-6))
        stacks.append(np.array(rows))
    if len(stacks) < 3:
        return None
    score = np.mean([(a * b).mean((1, 2)) for a, b in combinations(stacks, 2)], axis=0)
    best = int(score.argmax())
    clear = score[best] > 0.3 and score[best] - score[int(np.abs(depths).argmin())] > 0.1 and 0 < best < len(depths) - 1
    return round(float(depths[best]), 2) if clear and depths[best] >= 0.02 * width else None
