"""少ない写真から、カメラのおおよその位置と奥行きを予測する（Depth Anything 3 Base。ONNX を CPU で動かす）。LLM は使わない。

写真ごとに、物を真ん中に置いて拡大した画像（カメラをその場で物に向け直した見え方）を作って渡す。物が大きく写り、
画角も分かっているので、写真全体を渡すより正確になる。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

SIDE = 1008  # 物を真ん中に置いた画像の一辺
_INPUT = 504  # モデルに渡す大きさ（14 の倍数）
FILES = ("da3-base-backbone-fp16.onnx", "da3-base-head-fp16.onnx")
MODEL_ENV = "LOCOHANE_MESH_MODEL_DIR"


@dataclass
class View:
    """物を真ん中に置いた画像。元の写真の向きのカメラから turn だけ回したカメラで見たもの。"""

    number: int
    image: np.ndarray  # RGB
    focal: float  # 画素
    turn: np.ndarray  # 元のカメラの座標 → この画像のカメラの座標
    box: np.ndarray  # LLM の答えた四角（この画像の画素）
    warp: np.ndarray  # 元の写真の画素 → この画像の画素
    photo_size: tuple[int, int]  # 元の写真の (幅, 高さ)

    def normal(self, uv: np.ndarray) -> np.ndarray:
        return (np.asarray(uv, float) - self.image.shape[0] / 2) / self.focal

    def seen(self, box) -> np.ndarray:
        """元の写真の四角を囲む、この画像の四角。"""
        corners = np.array([[box[0], box[1]], [box[2], box[1]], [box[2], box[3]], [box[0], box[3]]], np.float32)[None]
        c = cv2.perspectiveTransform(corners, self.warp)[0]
        return np.r_[c.min(0), c.max(0)]


def vision_dir() -> Path:
    """画像用のモデルの置き場。"""
    return Path(os.environ.get(MODEL_ENV) or Path(__file__).resolve().parents[3] / "models" / "vision")


MODEL = vision_dir() / "depth-anything-3-base"


def open_model(path: Path):
    import onnxruntime as ort

    o = ort.SessionOptions()
    o.intra_op_num_threads = max(1, min(8, (os.cpu_count() or 2) - 1))
    o.log_severity_level = 3
    return ort.InferenceSession(str(path), o, providers=["CPUExecutionProvider"])


def look_at(photo: np.ndarray, focal: float, box: list[float], angle: float, number: int, side: int = SIDE) -> View:
    """カメラをその場で回して box の中心に向けた、縦横の画角が angle（ラジアン）の画像。"""
    h, w = photo.shape[:2]
    d = np.array([((box[0] + box[2]) / 2 - w / 2) / focal, ((box[1] + box[3]) / 2 - h / 2) / focal, 1.0])
    d /= np.linalg.norm(d)
    x = np.cross([0.0, 1.0, 0.0], d)
    x /= np.linalg.norm(x)
    turn = np.stack([x, np.cross(d, x), d])
    f = side / 2 / np.tan(angle / 2)
    warp = np.array([[f, 0, side / 2], [0, f, side / 2], [0, 0, 1]]) @ turn @ np.linalg.inv([[focal, 0, w / 2], [0, focal, h / 2], [0, 0, 1]])
    k = f / focal
    if k < 0.7:  # 大きく縮めるときに細かい模様がざらつかないよう、先にぼかす
        photo = cv2.GaussianBlur(photo, (0, 0), 0.5 / k)
    image = cv2.warpPerspective(photo, warp, (side, side), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    view = View(number, image, f, turn, np.zeros(4), warp, (w, h))
    view.box = view.seen(box)
    return view


def _rotation(q: np.ndarray) -> np.ndarray:
    x, y, z, w = q / np.linalg.norm(q)
    return np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
        [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
        [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
    ])  # fmt: skip


class Predictor:
    """モデルを 1 度だけ読み込んで、何度か使う。"""

    def __init__(self) -> None:
        self.body, self.head = (open_model(MODEL / f) for f in FILES)

    def __call__(self, views: list[View]) -> tuple[list[np.ndarray], list[np.ndarray], list[np.ndarray], np.ndarray]:
        """(カメラの向き, カメラの位置 t, 奥行き, 確信度)。奥行きと t は、本当の画角に合わせて直してある。"""
        x = np.stack([cv2.resize(v.image, (_INPUT, _INPUT), interpolation=cv2.INTER_AREA) for v in views]) / 255.0
        x = ((x - [0.485, 0.456, 0.406]) / [0.229, 0.224, 0.225]).transpose(0, 3, 1, 2)[None].astype(np.float32)
        names = [o.name for o in self.body.get_outputs()]
        out = dict(zip(names, self.body.run(None, {"images": x})))
        rs, ts, depths, sure = [], [], [], []
        n = _INPUT // 14
        for i, (v, p) in enumerate(zip(views, out["pose_enc"][0].astype(float))):
            depth, conf = self.head.run(None, {f"feat{k}": out[f"feat{k}"][0, i].reshape(1, n, n, -1) for k in range(4)})
            r = _rotation(p[3:7]).T
            # 予測した画角が本当の画角より狭ければ、その分だけ物を遠くに見積もっている（写っている大きさは同じなので）。
            zoom = np.tan(p[7:9].mean() / 2) / np.tan(np.arctan(v.image.shape[0] / 2 / v.focal))
            d = depth[0].astype(np.float32)
            low, high = (np.clip(v.box * _INPUT / v.image.shape[0], 0, _INPUT - 1)).astype(int).reshape(2, 2)
            z = float(np.median(d[low[1] : high[1] + 1, low[0] : high[0] + 1]))
            rs.append(r)
            ts.append(-r @ p[:3] + [0, 0, z * (zoom - 1)])
            depths.append(d + z * (zoom - 1))
            sure.append(float(conf[0][low[1] : high[1] + 1, low[0] : high[0] + 1].mean()))
        return rs, ts, depths, np.array(sure)
