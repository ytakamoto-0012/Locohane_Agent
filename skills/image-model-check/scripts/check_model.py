"""3D モデル（STEP / STL）が画像と合っているかを、画像の上の輪郭のずれで判定する。モデルの作り方は問わない。

image-measure の measure_box.py が保存したカメラの位置を使い、モデルを画像と同じ見え方で描いて、画像そのものと比べる。
測定で求めた輪郭とだけ比べると、測定が見落とした形や間違いに気づけない。モデルを作った AI の説明や仕様は見ない。
輪郭の中の形（くぼみ・斜面・丸み）は、画像と同じ色と光で塗ったモデルを画像と並べて確かめられるようにする。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import traceback
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps

try:  # スマートフォンの写真（HEIC）も開けるようにする
    import pillow_heif

    pillow_heif.register_heif_opener()
except ImportError:
    pass

# 輪郭のずれの上限（写っている物の大きさに対する %）。寸法が 1 か所だけ 10 % 違うモデルを通さない値。
MEAN_LIMIT = 0.7  # 全画像の平均
SLOPE_ANGLE = 3.0  # 上面からこれより傾いていれば斜面とみなす（度）
IMAGE_LIMIT = 1.0  # いちばんずれた画像
_SIDE = 640


def _register(path: Path) -> dict[str, str]:
    src = os.environ.get("AGENT_SRC_DIR")
    if not src:
        return {}
    if src not in sys.path:
        sys.path.insert(0, src)
    try:
        import path_memory
    except ImportError:
        return {}
    thread_id, pm_dir, max_entries = path_memory.env_params()
    idx = path_memory.register(thread_id, str(path), pm_dir, max_entries, description="image-model-check")
    return {} if idx is None else {f"@{idx}": str(path)}


def _sealed(m: dict) -> bool:
    """measure_box.py が書いたままの JSON か（image-measure の _common.seal と同じ計算）。"""
    return m.get("seal") == hashlib.sha256(("image-measure:" + json.dumps({k: v for k, v in m.items() if k != "seal"}, sort_keys=True)).encode()).hexdigest()


def project(xyz: np.ndarray, view: dict) -> np.ndarray:
    r = cv2.Rodrigues(np.array(view["rotation"], float))[0]
    q = (np.asarray(xyz, float) * [1, 1, -1]) @ r.T + view["translation"]
    return q[:, :2] / np.maximum(q[:, 2:], 1e-6) * view["focal_px"] + np.array(view["size"]) / 2


def body_points(m: dict) -> np.ndarray:
    """画像から求めた形（角の丸い箱）の表面の点。"""
    d = m["dimensions"]
    w, y, hr, hf = d["width"], d["depth"], d["height_rear"], d["height_front"]
    rounding = m.get("rounding") or {}
    side = rounding.get("side_edges", 0)
    top = min(rounding.get("top_edges", 0), side)
    a = np.linspace(0, np.pi / 2, 7)

    def ring(inset: float) -> np.ndarray:
        r = max(side - inset, 0.0)
        corners = enumerate(((1, 1), (-1, 1), (-1, -1), (1, -1)))
        return np.vstack([np.c_[sx * (w / 2 - side) + r * np.cos(a + n * np.pi / 2), y / 2 + sy * (y / 2 - side) + r * np.sin(a + n * np.pi / 2)] for n, (sx, sy) in corners])

    q = ring(0)
    base = m.get("base") or {"inset": 0, "height": 0}
    foot = ring(base["inset"])
    out = [np.c_[foot, np.zeros(len(foot))], np.c_[q, np.full(len(q), base["height"])]]
    for t in a:
        q = ring(top * (1 - np.cos(t)))
        out.append(np.c_[q, hr + (hf - hr) * q[:, 1] / y - top * (1 - np.sin(t))])
    return np.vstack(out)


def base_gap(vertices: np.ndarray, m: dict) -> str | None:
    """底の大きさが測定と違うときの説明。台座の段は小さく、輪郭のずれの平均には表れにくいので別に調べる。"""
    base = m.get("base")
    if not base:
        return None
    d = m["dimensions"]
    want = np.array([d["width"], d["depth"]]) - 2 * base["inset"]
    have = np.ptp(vertices[vertices[:, 2] < vertices[:, 2].min() + 0.25 * base["height"]][:, :2], 0)
    if (np.abs(have - want) <= max(base["inset"], 0.01 * d["width"])).all():
        return None
    return f"the bottom of the model is {have[0]:.1f} x {have[1]:.1f} mm, but in the images the object stands on a narrower base of {want[0]:.1f} x {want[1]:.1f} mm, {base['height']} mm high"


def slope_gaps(vertices: np.ndarray, triangles: np.ndarray, m: dict) -> list[str]:
    """画像では部品のまわりが斜面なのに、モデルでは平らな所の説明。

    写真とモデルの絵を LLM に見比べさせると、斜面があっても「無い」と答えることが多いので、モデルの形から直接調べる。
    """
    d = m["dimensions"]
    top = np.array([0.0, d["height_rear"] - d["height_front"], d["depth"]])
    top /= np.linalg.norm(top)
    a, b, c = (vertices[triangles[:, i]] for i in range(3))
    normal = np.cross(b - a, c - a)
    size = np.linalg.norm(normal, axis=1)
    up = normal[:, 2] > 1e-6 * np.maximum(size, 1e-12)
    a, b, c, normal = a[up], b[up], c[up], normal[up] / size[up, None]
    area = (b[:, 1] - c[:, 1]) * (a[:, 0] - c[:, 0]) + (c[:, 0] - b[:, 0]) * (a[:, 1] - c[:, 1])
    out = []
    for part in m.get("insets") or []:
        s = part.get("slope")
        if not s:
            continue
        x, y = (s["width"] + part["width"]) / 4, (s["depth"] + part["depth"]) / 4  # 斜面の真ん中
        tilted = 0
        for px, py in ((s["x"] - x, s["y"]), (s["x"] + x, s["y"]), (s["x"], s["y"] - y), (s["x"], s["y"] + y)):
            u = ((b[:, 1] - c[:, 1]) * (px - c[:, 0]) + (c[:, 0] - b[:, 0]) * (py - c[:, 1])) / area
            v = ((c[:, 1] - a[:, 1]) * (px - c[:, 0]) + (a[:, 0] - c[:, 0]) * (py - c[:, 1])) / area
            hit = np.flatnonzero((u >= -1e-6) & (v >= -1e-6) & (u + v <= 1 + 1e-6))
            if len(hit):
                z = u[hit] * a[hit, 2] + v[hit] * b[hit, 2] + (1 - u[hit] - v[hit]) * c[hit, 2]
                tilted += normal[hit[z.argmax()]] @ top < np.cos(np.radians(SLOPE_ANGLE))
        if tilted < 3:
            out.append(
                f"in the images the surface around {part['name']} slopes down to it (outer edge {s['width']} x {s['depth']} mm), but the model is flat there. "
                "Give the pocket the outer size as width and height, and the size of the part as floor_width and floor_height"
            )
    return out


def split_body(vertices: np.ndarray, triangles: np.ndarray, m: dict) -> tuple[np.ndarray, dict[str, np.ndarray]]:
    """(本体の三角形, {面: その面から出ている部分の三角形})。面から幅の 8 % より外に出ている部分を、本体の外とみなす。"""
    d = m["dimensions"]
    far = 0.08 * d["width"]
    v = vertices[triangles]
    out = {
        "front": v[..., 1].max(1) - d["depth"], "rear": -v[..., 1].min(1),
        "left": -v[..., 0].min(1) - d["width"] / 2, "right": v[..., 0].max(1) - d["width"] / 2,
        "top": v[..., 2].max(1) - max(d["height_rear"], d["height_front"]),
    }  # fmt: skip
    names = list(out)
    over = np.array([out[k] for k in names])
    worst = over.argmax(0)
    outside = over.max(0) > far
    return triangles[~outside], {k: triangles[outside & (worst == n)] for n, k in enumerate(names) if (outside & (worst == n)).any()}


def attached_gaps(vertices: np.ndarray, sticking: dict[str, np.ndarray], m: dict) -> list[str]:
    """本体から出ている部分が、画像で見えた物と違うときの説明。"""
    if "attached" not in m:  # 古い測定結果
        return [f"the model has a part sticking out of the {k} face, but this measurement did not look for such parts. Run measure_box.py again" for k in sticking]
    a, d, out = m["attached"], m["dimensions"], []
    w = d["width"]
    for face, tri in sticking.items():
        if not a or a["face"] != face:
            where = f"in the images the {a['name']} is on the {a['face']} face" if a else "nothing like that was found in the images"
            out.append(f"the model has a part sticking out of the {face} face, but {where}. The rear face is at y = 0, the front face at y = {d['depth']:g}")
            continue
        axis = 0 if face in ("front", "rear") else 1
        depth = {"front": (1, d["depth"], 1), "rear": (1, 0.0, -1), "left": (0, -w / 2, -1), "right": (0, w / 2, 1)}[face]
        # 面から少し離れた所（プラグの半ば）の断面で、位置と大きさを比べる。
        cut = max(0.5 * a["length"], 0.08 * w)
        v = vertices[tri].copy()
        away = (v[..., depth[0]] - depth[1]) * depth[2] - cut
        points = []
        for i, j in ((0, 1), (1, 2), (2, 0)):
            cross = (away[:, i] > 0) != (away[:, j] > 0)
            t = (away[cross, i] / (away[cross, i] - away[cross, j]))[:, None]
            points.append(v[cross, i] + t * (v[cross, j] - v[cross, i]))
        q = np.vstack(points)[:, [axis, 2]]
        if not len(q):
            out.append(f"the part on the {face} face is too short. In the images it is {a['length']} mm long")
            continue
        low, high = q.min(0), q.max(0)
        have, size, want = (low + high) / 2, high - low, np.array([a.get("x", a.get("y")), a["z"]])
        limit = 0.1 * w
        if abs(have[0] - want[0]) > limit or ("z" not in a["estimated"] and abs(have[1] - want[1]) > limit):
            out.append(f"the part on the {face} face is centered at {'x' if axis == 0 else 'y'} = {have[0]:.1f}, z = {have[1]:.1f} mm, but in the images at {want[0]:.1f}, {want[1]:.1f} mm")
        if not 0.6 < size[0] / a["width"] < 1.6:
            out.append(f"the part next to the {face} face is {size[0]:.1f} mm wide, but in the images the {a['name']} is {a['width']} mm wide there (the plug itself is pushed into the body)")
    return out


def _outline(mask: np.ndarray) -> np.ndarray:
    found, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    return max(found, key=cv2.contourArea)[:, 0].astype(float) if found else np.zeros((0, 2))


def gap(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """2 つの塗りつぶしの輪郭どうしの距離（両方向）。"""
    pa, pb = _outline(a), _outline(b)
    if not len(pa) or not len(pb):
        return np.array([float(max(a.shape))])
    out = []
    for p, q in ((pa, pb), (pb, pa)):
        line = np.full(a.shape, 255, np.uint8)
        line[q[:, 1].astype(int), q[:, 0].astype(int)] = 0
        d = cv2.distanceTransform(line, cv2.DIST_L2, 5)
        out.append(d[p[:, 1].astype(int), p[:, 0].astype(int)])
    return np.concatenate(out)


def compare(vertices: np.ndarray, triangles: np.ndarray, measured: dict) -> list[dict]:
    corners = body_points(measured)
    rows = []
    for view in measured["views"]:
        want, have = project(corners, view), project(vertices, view)
        used = have[np.unique(triangles)]
        size = float(np.ptp(want, 0).max())
        both = np.vstack([want, used])
        mid, half = (both.min(0) + both.max(0)) / 2, float(np.ptp(both, 0).max()) * 0.6
        k, origin = _SIDE / (2 * half), mid - half
        a, b = (np.zeros((_SIDE, _SIDE), np.uint8) for _ in range(2))
        cv2.fillConvexPoly(a, cv2.convexHull(((want - origin) * k).round().astype(np.int32)), 255)
        tri = np.clip((have - origin) * k, -1e6, 1e6).round().astype(np.int32)[triangles]
        for t in tri:
            cv2.fillConvexPoly(b, t, 255)
        d = gap(a, b) / k
        rows.append({"view": view, "px": float(d.mean()), "percent": float(d.mean() / size * 100), "origin": origin, "k": k, "want": a, "have": b})
    return rows


def load_mesh(model: Path, tolerance: float) -> tuple[np.ndarray, np.ndarray]:
    """(頂点, 三角形)。"""
    if model.suffix.lower() == ".stl":
        from vtkmodules.util.numpy_support import vtk_to_numpy
        from vtkmodules.vtkIOGeometry import vtkSTLReader

        reader = vtkSTLReader()
        reader.SetFileName(str(model))
        reader.Update()
        mesh = reader.GetOutput()
        if not mesh.GetNumberOfPolys():
            raise ValueError(f"no triangles in the STL file: {model}")
        return vtk_to_numpy(mesh.GetPoints().GetData()).astype(float), vtk_to_numpy(mesh.GetPolys().GetConnectivityArray()).reshape(-1, 3)
    import cadquery as cq

    v, t = cq.importers.importStep(str(model)).combine().val().tessellate(tolerance)
    return np.array([p.toTuple() for p in v]), np.array(t)


def render(vertices: np.ndarray, triangles: np.ndarray, view: dict, origin: np.ndarray, k: float) -> tuple[np.ndarray, np.ndarray]:
    """モデルのメッシュを画像と同じ見え方で描く。(画素ごとに見えている三角形の番号。無ければ -1, 三角形の法線)。"""
    r = cv2.Rodrigues(np.array(view["rotation"], float))[0]
    depth = ((vertices * [1, 1, -1]) @ r.T + view["translation"])[:, 2]
    uv = (project(vertices, view) - origin) * k
    normal = np.cross(vertices[triangles[:, 1]] - vertices[triangles[:, 0]], vertices[triangles[:, 2]] - vertices[triangles[:, 0]])
    normal = normal / np.maximum(np.linalg.norm(normal, axis=1, keepdims=True), 1e-12)
    eye = -(r.T @ np.array(view["translation"], float)) * [1, 1, -1]
    nearest, shown = np.full((_SIDE, _SIDE), np.inf), np.full((_SIDE, _SIDE), -1)
    for t in np.flatnonzero(((eye - vertices[triangles[:, 0]]) * normal).sum(1) > 0):
        a, b, c = uv[triangles[t]]
        x0, y0 = np.maximum(np.floor(np.min((a, b, c), axis=0)).astype(int), 0)
        x1, y1 = np.minimum(np.ceil(np.max((a, b, c), axis=0)).astype(int) + 1, _SIDE)
        area = (b[1] - c[1]) * (a[0] - c[0]) + (c[0] - b[0]) * (a[1] - c[1])
        if x1 <= x0 or y1 <= y0 or abs(area) < 1e-9:
            continue
        x, y = np.meshgrid(np.arange(x0, x1), np.arange(y0, y1))
        u = ((b[1] - c[1]) * (x - c[0]) + (c[0] - b[0]) * (y - c[1])) / area
        v = ((c[1] - a[1]) * (x - c[0]) + (a[0] - c[0]) * (y - c[1])) / area
        z = 1 / np.maximum(np.stack([u, v, 1 - u - v], 2) @ (1 / depth[triangles[t]]), 1e-9)
        box = np.s_[y0:y1, x0:x1]
        front = (np.minimum(np.minimum(u, v), 1 - u - v) >= -1e-3) & (z < nearest[box])
        nearest[box][front], shown[box][front] = z[front], t
    return shown, normal


def shade(photo: np.ndarray, shown: np.ndarray, normal: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """写真と同じ色・同じ光で塗ったモデルの絵と、写真との明るさの差（-1〜1）。

    光は写真ごとに違うので、1 枚ずつ、面の向きと明るさの関係（光の向き・環境光・てかり）と画面内の明るさの傾きを
    写真から求める。文字や別の色の部品に引っ張られないよう、外れた画素の重みは下げる。
    """
    inside = shown >= 0
    y, x = np.nonzero(inside)
    a, b, c = normal[shown[inside]].T
    base = np.c_[np.ones(len(a)), a, b, c, a * b, b * c, a * c, a * a - b * b, 3 * c * c - 1, x / _SIDE - 0.5, y / _SIDE - 0.5]
    color = photo[inside].astype(float)
    light = color.mean(1) / 255
    weight = np.ones(len(light))
    hold = 0.03 * np.sqrt(len(light)) * np.eye(base.shape[1])[1:]  # 写っていない向きの面の明るさが、極端な値にならないようにする
    for _ in range(12):
        k = np.linalg.lstsq(np.vstack([base * weight[:, None], hold]), np.r_[light * weight, np.zeros(len(hold))], rcond=None)[0]
        off = light - base @ k
        weight = 1 / (1 + (off / (1.5 * np.median(np.abs(off)) + 0.02)) ** 2)
    tint = np.median(color / np.maximum(color.mean(1, keepdims=True), 1), 0)
    picture = np.full((*shown.shape, 3), 200, np.uint8)
    picture[inside] = np.clip((base @ k)[:, None] * 255 * tint, 0, 255)
    difference = np.zeros(shown.shape)
    difference[inside] = off
    return picture, difference


def photo_gap(photo: np.ndarray, mask: np.ndarray, reach: float = 0.05) -> float:
    """モデルの輪郭と、写真の中のいちばん近いはっきりした明暗の境目とのずれ（物の大きさに対する %）。測定結果は使わない。"""
    c = _outline(mask)
    if len(c) < 50:
        return 100.0
    size = float(np.ptp(c, 0).max())
    smooth = np.stack([np.convolve(np.r_[v[-6:], v, v[:6]], np.ones(13) / 13, "valid") for v in c.T], 1)
    d = np.roll(smooth, -4, 0) - np.roll(smooth, 4, 0)
    normal = np.c_[d[:, 1], -d[:, 0]] / np.maximum(np.linalg.norm(d, axis=1, keepdims=True), 1e-9)
    if ((c - c.mean(0)) * normal).sum() < 0:
        normal = -normal
    step = np.linspace(-reach, reach, 41)
    at = (c[:, None] + step[None, :, None] * size * normal[:, None]).astype(np.float32)
    light = cv2.GaussianBlur(np.log(photo.astype(np.float32).mean(2) + 8), (0, 0), 2.5)
    slope = np.abs(np.gradient(cv2.remap(light, at[..., 0], at[..., 1], cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE), axis=1))
    slope = cv2.GaussianBlur(slope, (0, 0), sigmaX=1, sigmaY=6) * np.exp(-((step / reach) ** 2)).astype(np.float32)
    peak = np.zeros(slope.shape, bool)
    peak[:, 1:-1] = (slope[:, 1:-1] >= slope[:, :-2]) & (slope[:, 1:-1] >= slope[:, 2:])
    peak &= slope >= 0.6 * slope.max(1, keepdims=True)
    ok = peak.any(1) & (slope.max(1) / (np.median(slope, 1) + 0.004) > 1.8)
    if ok.mean() < 0.2:
        return 100.0
    last = slope.shape[1] - 1 - peak[:, ::-1].argmax(1)  # 物の外側の縁を使う
    return float(np.abs(step[last[ok]]).mean() * 100)


def _bright(a: np.ndarray) -> np.ndarray:
    return (255 * (np.clip(a, 0, 255) / 255) ** 0.6).astype(np.uint8)  # 黒い物の明暗を見やすくする


def run(args: argparse.Namespace) -> dict:
    model, path = Path(args.model), Path(args.dimensions)
    for p in (model, path):
        if not p.is_file():
            raise ValueError(f"file not found: {p}")
    if model.suffix.lower() not in (".step", ".stp", ".stl"):
        raise ValueError("the model must be a .step or .stl file")
    measured = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(measured, dict) or not measured.get("views") or measured.get("shape") != "box":
        raise ValueError("the dimensions file must be the JSON made by measure_box.py of image-measure")
    if os.environ.get("AGENT_EXEC_TMP_NAME") and not _sealed(measured):
        raise ValueError("this file was not written by measure_box.py, or it was edited afterwards, so it proves nothing. Run measure_box.py of image-measure on the images again")
    if missing := [v["image"] for v in measured["views"] if not Path(v["image"]).is_file()]:
        raise ValueError("the images used for the measurement are needed for the check, but were not found: " + ", ".join(missing))
    overlay = Path(args.output).resolve() if args.output else model.resolve().with_name(model.stem + "_check.png")
    if overlay.suffix.lower() != ".png":
        raise ValueError("--output must end with .png")
    overlay.parent.mkdir(parents=True, exist_ok=True)
    vertices, triangles = load_mesh(model, max(measured["dimensions"].values()) / 300)
    # 輪郭は本体だけで比べる（ケーブルの曲がり方は写真ごとに違う）。出ている部分は、付いている面・位置・幅を別に調べる。
    body, sticking = split_body(vertices, triangles, measured)
    if not len(body):
        raise ValueError("no part of the model is where the measured body is. Check its position and unit (mm)")
    rows = compare(vertices, body, measured)
    near = np.vstack([body, *(t[(np.linalg.norm(vertices[t].mean(1) - vertices[np.unique(body)].mean(0), axis=1) < 1.5 * max(measured["dimensions"].values()))] for t in sticking.values())])

    images, files = {}, []
    for r in rows:
        view, origin, k = r["view"], r["origin"], r["k"]
        corner = [int(v) for v in origin]
        box = (*corner, corner[0] + round(_SIDE / k), corner[1] + round(_SIDE / k))
        photo = np.array(ImageOps.exif_transpose(Image.open(view["image"])).convert("RGB").crop(box).resize((_SIDE, _SIDE), Image.LANCZOS))
        shown, normal = render(vertices, near, view, origin, k)
        if not (shown >= 0).any():
            raise ValueError(f"the model is outside image {view['number']}. Check its position and unit (mm)")
        picture, difference = shade(photo, shown, normal)
        inside = shown >= 0
        r["photo"] = photo_gap(photo, r["have"])
        light = float(photo[inside].mean()) / 255
        images[f"image {view['number']}"] = {
            "gap_percent": round(r["photo"], 2),
            "shading_difference_percent": round(float(np.abs(difference[inside]).mean()) / max(light, 0.02) * 100, 1),
        }
        lined = _bright(photo)
        cv2.polylines(lined, [_outline(r["have"]).astype(np.int32)], True, (255, 60, 60), 2, cv2.LINE_AA)
        contrast = np.clip(128 + 128 * difference / max(3 * float(np.median(np.abs(difference[inside]))), 0.02) / 1.5, 0, 255).astype(np.uint8)
        tiles = [lined, _bright(photo), _bright(picture), np.repeat(contrast[..., None], 3, 2)]
        for a, text in zip(tiles, (f"image {view['number']} + model outline", "photo", "model", "difference")):
            cv2.putText(a, text, (12, 32), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 0, 0), 5, cv2.LINE_AA)
            cv2.putText(a, text, (12, 32), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (255, 255, 255), 2, cv2.LINE_AA)
        r["tiles"] = tiles
        # 小さいモデルは 1 枚に詰め込むと細部を見落とすので、画像ごとの比較も別に保存する。
        side = overlay.with_name(f"{overlay.stem}_{view['number']}.png")
        Image.fromarray(np.hstack(tiles[1:3])).save(side)
        files.append(side)
    Image.fromarray(np.vstack([np.hstack(r["tiles"]) for r in rows])).save(overlay)

    mean, worst = (float(f([r["photo"] for r in rows])) for f in (np.mean, np.max))
    apart = float(np.mean([r["percent"] for r in rows]))
    keys = ("width", "depth", "height")
    reasons = []
    if worst > IMAGE_LIMIT or mean > MEAN_LIMIT:
        reasons.append("the outline of the model is off the edges of the object in the images")
    if apart > MEAN_LIMIT or max(r["percent"] for r in rows) > IMAGE_LIMIT:
        reasons.append("the outline of the model differs from the measured shape. Compare size_mm")
    if wrong := base_gap(vertices[np.unique(body)], measured):
        reasons.append(wrong)
    reasons += slope_gaps(vertices, body, measured)
    reasons += attached_gaps(vertices, sticking, measured)
    if measured.get("match") != "good":
        reasons.append("the measurement itself does not match the images well (match is not good). Measure again first")
    attached = measured.get("attached")
    compared = [f"outer outline of the body, in images {', '.join(str(r['view']['number']) for r in rows)}"]
    compared += ["the narrower base"] if measured.get("base") else []
    compared += [f"slope around {p['name']}" for p in measured.get("insets") or [] if p.get("slope")]
    compared += [f"face, position and width of the {attached['name']}"] if attached and attached["face"] in sticking else []
    left_out = ["details inside the outline (depth of dents, small rounding, logo, color)"]
    left_out += [f"{k}: not used, because {why}" for k, why in (measured.get("images_not_used") or {}).items()]
    left_out += ["thickness of the plug, and the shape and length of the cable"] if sticking else []
    left_out += [f"the {attached['name']} on the {attached['face']} face: it is in the images but not in the model"] if attached and attached["face"] not in sticking else []
    result = {
        "result": "fail" if reasons else "pass",
        **({"reason": "; ".join(reasons), "next_step": "Fix the reason and check again. If it cannot be fixed, tell the user clearly that the check FAILED and why. Do not call the model finished or good enough"} if reasons else {}),
        "compared": compared,
        "not_compared": left_out,
        "tell_user": "Do not just say that the model matches the photos. Say what is in compared, and list everything in not_compared",
        "gap_percent": round(mean, 2),
        "limit_percent": MEAN_LIMIT,
        "limit_percent_each_image": IMAGE_LIMIT,
        "gap_to_measurement_percent": round(apart, 2),
        "size_mm": {
            "model": dict(zip(keys, np.ptp(vertices[np.unique(body)], 0).round(1).tolist())),  # 出ている部分を除いた本体
            "measured": dict(zip(keys, np.ptp(body_points(measured), 0).round(1).tolist())),  # 丸みで減る分も含めて比べる
        },
        "images": images,
        "output_path": str(overlay),
        "side_by_side_paths": [str(p) for p in files],
    }
    # 3D ビューアが、開く前にこの結果を利用者に見せる（どのモデルの結果かは中身のハッシュで見分ける）。
    model.resolve().with_name(model.stem + "_check.json").write_text(
        json.dumps({"model_sha256": hashlib.sha256(model.read_bytes()).hexdigest(), **result}, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    memory: dict[str, str] = {}
    for p in (overlay, *files):
        memory.update(_register(p))
    return {**result, "path_memory": memory} if memory else result


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("model")
    ap.add_argument("dimensions")
    ap.add_argument("--output")
    args = ap.parse_args()
    try:
        print(json.dumps(run(args), ensure_ascii=False))
        return 0
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
    except Exception as e:  # noqa: BLE001 - 原因が分かるように traceback ごと返す
        print(f"Error: {e}\n{traceback.format_exc()}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
