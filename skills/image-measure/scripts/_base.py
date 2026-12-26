"""側面を真正面から見た向きに直して LLM に見せ、机との境目に「一段細い台座」があるかを調べる。

写真全体を見せて角の位置だけを聞くと、LLM は小さな段に気づかない。仮のカメラ位置で面を真正面に直し、
下の縁だけを拡大して 1 つのことだけを聞くと、小さいモデルでも気づける。
読んだ位置は参考値として扱い、_box_solver.fit_rounding が全画像で合うように寸法を決める。
"""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
from PIL import Image

import _box_solver
from _common import ask_images

FACES = ("front", "rear", "left", "right")
_VIEWS = 5  # 面がよく見えるものから、この数まで聞く
_SEEN = 0.3  # これより斜めにしか見えない面は、引き伸ばすとぼやけて段が分からない
_ROUNDS = 3  # 1 つの面を聞く回数
_LONG_SIDE = 1200
_PROMPT = """The image shows one side wall of an object standing on a desk, seen straight from the front. Look only at the bottom of the wall, where it comes down to the desk.
- shape: "straight" if the wall goes straight down to the desk. "set_back" if the wall ends a little above the desk and below it there is a narrower base, seen as a thin darker band between the wall and the desk. "unclear" if you cannot tell.
- wall_bottom: vertical position of the lower end of the wall, 0-1000 from the top of the image.
- desk_line: vertical position of the line where the object touches the desk, 0-1000 from the top of the image. The same as wall_bottom if straight.
Output only JSON like {"shape": "straight", "wall_bottom": 700, "desk_line": 700}."""
_SCHEMA = {
    "type": "object",
    "properties": {"shape": {"enum": ["straight", "set_back", "unclear"]}, "wall_bottom": {"type": "integer"}, "desk_line": {"type": "integer"}},
    "required": ["shape", "wall_bottom", "desk_line"],
}


def _corners(face: str, g: np.ndarray) -> np.ndarray:
    """側面の下側の四角（左上から時計回り。幅 = 1 の座標）。机より少し下まで入れる。"""
    d, hr, hf = g[:3]
    k = 0.12
    if face in ("front", "rear"):
        s, y, high = (1, d, hf) if face == "front" else (-1, 0.0, hr)
        ends = [(s * (-0.5 - k), y), (s * (0.5 + k), y)]
    else:
        s, high = (1 if face == "left" else -1), min(hr, hf)
        ends = [(-0.5 * s, -k), (-0.5 * s, d + k)][::s]
    top = 0.65 * high
    return np.array([(*ends[0], top), (*ends[1], top), (*ends[1], -k), (*ends[0], -k)])


def _flat(im: Image.Image, corners: np.ndarray, cam: np.ndarray, focal: float) -> tuple[Image.Image, float]:
    """(真正面に直して明るさを広げた画像, どれだけ正面から見えているか。裏側なら負)。"""
    source = np.float32(_box_solver.project(corners, cam, focal, im.size))
    seen = 4 * np.pi * cv2.contourArea(source, True) / cv2.arcLength(source, True) ** 2
    w, h = np.linalg.norm(corners[1] - corners[0]), np.linalg.norm(corners[2] - corners[1])
    size = (round(w * _LONG_SIDE / max(w, h)), round(h * _LONG_SIDE / max(w, h)))
    if seen < _SEEN:
        return im, float(seen)
    matrix = cv2.getPerspectiveTransform(source, np.float32([[0, 0], [size[0], 0], size, [0, size[1]]]))
    a = cv2.warpPerspective(np.array(im), matrix, size, flags=cv2.INTER_AREA)
    low, high = np.percentile(a.max(2), [1, 99])
    a = 255 * np.clip((a - low) / max(high - low, 20), 0, 1) ** 0.6  # 黒い物の、壁と段の暗さの違いを見えるようにする
    return Image.fromarray(a.astype(np.uint8)), float(seen)


def find_base(result: dict, images: dict[int, Image.Image], obj: str, tmp: Path, again: bool) -> list[tuple] | None:
    """台座があれば、画像の上で読んだ線 [(画像, 面, "wall" か "desk", 画素座標)] を返す。無ければ None。"""
    g, views = result["shape"], []
    for i, cam in result["cams"].items():
        focal = result["focal"] * np.exp(cam[6])
        for face in FACES:
            corners = _corners(face, g)
            flat, seen = _flat(images[i], corners, cam, focal)
            if seen >= _SEEN:
                views.append((seen, i, face, corners, flat))
    views = sorted(views, key=lambda v: -v[0])[:_VIEWS]
    if len(views) < 2:
        return None

    def read(a: dict, box: list[float]) -> tuple | None:
        try:
            y = [box[1] + float(a[k]) / 1000 * (box[3] - box[1]) for k in ("wall_bottom", "desk_line")]
        except (KeyError, TypeError, ValueError):
            return None
        return a.get("shape"), *y

    answers, _ = ask_images({n: v[4] for n, v in enumerate(views)}, f"{obj} base", _PROMPT, _SCHEMA, read, tmp, again, whole=True, rounds=_ROUNDS)
    lines, yes, no = [], 0, 0
    for n, (_, i, face, corners, flat) in enumerate(views):
        said = [a[0] for a in answers.get(n, [])]
        found = [a[1:] for a in answers.get(n, []) if a[0] == "set_back" and a[2] > a[1]]
        if len(found) < 2:
            no += said.count("straight") >= 2
            continue
        yes += 1
        for kind, y in zip(("wall", "desk"), np.median(found, 0) / flat.height):
            ends = corners[0] + (corners[3] - corners[0]) * y, corners[1] + (corners[2] - corners[1]) * y
            p = np.array([ends[0] + (ends[1] - ends[0]) * t for t in (0.35, 0.5, 0.65)])  # 端は丸い角で曲がるので使わない
            cam = result["cams"][i]
            lines.append((i, face, kind, _box_solver.project(p, cam, result["focal"] * np.exp(cam[6]), images[i].size)))
    # 1 つの面だけの答えは、影などの見間違いのことがある。
    return lines if yes >= 2 and yes > no else None
