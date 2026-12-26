"""measure_box.py が保存したカメラの位置を使い、画像の画素と実物の位置（mm）を行き来する。

実物の座標: x=左右（中心 0、右が正）、y=後ろの辺 0 → 前、z=底 0 → 上。
"""

from __future__ import annotations

import json
from pathlib import Path

import cv2
import numpy as np

FACES = ("top", "front", "rear", "left", "right", "desk")


def load_measurement(path: str) -> dict:
    p = Path(path)
    if not p.is_file():
        raise ValueError(f"file not found: {p}")
    try:
        m = json.loads(p.read_text(encoding="utf-8-sig"))
    except ValueError as e:
        raise ValueError(f"the measurement is not JSON: {e}") from e
    if not isinstance(m, dict) or not m.get("views") or m.get("shape") != "box":
        raise ValueError("the measurement must be the JSON made by measure_box.py")
    return m


def view_of(m: dict, number: int) -> dict:
    for v in m["views"]:
        if v["number"] == number:
            return v
    raise ValueError(f"image {number} was not used in the measurement. Usable images: {[v['number'] for v in m['views']]}")


def project(xyz: np.ndarray, view: dict) -> np.ndarray:
    r = cv2.Rodrigues(np.array(view["rotation"], float))[0]
    q = (np.asarray(xyz, float) * [1, 1, -1]) @ r.T + view["translation"]
    return q[:, :2] / np.maximum(q[:, 2:], 1e-6) * view["focal_px"] + np.array(view["size"]) / 2


def ray(uv, view: dict) -> tuple[np.ndarray, np.ndarray]:
    """画素を通る視線の (カメラの位置, 向き)。"""
    r = cv2.Rodrigues(np.array(view["rotation"], float))[0]
    c = (np.asarray(uv, float) - np.array(view["size"]) / 2) / view["focal_px"]
    d = r.T @ np.array([c[0], c[1], 1.0]) * [1, 1, -1]
    return -(r.T @ np.array(view["translation"], float)) * [1, 1, -1], d / np.linalg.norm(d)


def plane(m: dict, name: str) -> tuple[np.ndarray, np.ndarray]:
    """面の (通る点, 法線)。top / front / rear / left / right / desk / center、または x= / y= / z= と mm。"""
    d = m["dimensions"]
    w, y, hr, hf = d["width"], d["depth"], d["height_rear"], d["height_front"]
    known = {
        "top": ((0, 0, hr), (0, hr - hf, y)),
        "front": ((0, y, 0), (0, 1, 0)),
        "rear": ((0, 0, 0), (0, 1, 0)),
        "left": ((-w / 2, 0, 0), (1, 0, 0)),
        "right": ((w / 2, 0, 0), (1, 0, 0)),
        "desk": ((0, 0, 0), (0, 0, 1)),
        "center": ((0, 0, 0), (1, 0, 0)),
    }
    if name in known:
        p, n = known[name]
    else:
        axis, sep, value = name.partition("=")
        try:
            v = float(value)
        except ValueError:
            v = float("nan")
        if not sep or axis not in ("x", "y", "z") or not np.isfinite(v):
            raise ValueError(f'the plane must be one of {", ".join(known)}, or like "z=5": {name!r}')
        n = np.eye(3)["xyz".index(axis)]
        p = n * v
    n = np.array(n, float)
    return np.array(p, float), n / np.linalg.norm(n)


def hit(uv, view: dict, surface: tuple[np.ndarray, np.ndarray]) -> np.ndarray:
    """画素を通る視線が面と交わる位置。"""
    eye, d = ray(uv, view)
    p, n = surface
    slope = float(d @ n)
    if abs(slope) < 0.05:
        raise ValueError("this plane is seen almost edge-on in this image. Use another image")
    t = float((p - eye) @ n) / slope
    if t <= 0:
        raise ValueError("the point is not on this plane (it is behind the camera). Check the plane and the coordinates")
    return eye + t * d


def meet(rays: list[tuple[np.ndarray, np.ndarray]]) -> tuple[np.ndarray, float]:
    """複数の視線に最も近い位置と、そこから視線までの最大の距離。"""
    a = [np.eye(3) - np.outer(d, d) for _, d in rays]
    total = sum(a)
    if np.linalg.cond(total) > 1e3:
        raise ValueError("the images were taken from almost the same direction. Use images from more different directions")
    x = np.linalg.solve(total, sum(k @ eye for k, (eye, _) in zip(a, rays)))
    return x, max(float(np.linalg.norm(k @ (x - eye))) for k, (eye, _) in zip(a, rays))
