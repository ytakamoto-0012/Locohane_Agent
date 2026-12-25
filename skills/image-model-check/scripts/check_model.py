"""3D モデル（STEP / STL）が画像と合っているかを、画像の上の輪郭のずれで判定する。モデルの作り方は問わない。

image-measure の measure_box.py が保存したカメラの位置を使い、モデルを画像と同じ見え方で描いて、
画像から求めた輪郭と比べる。モデルを作った AI の説明や仕様は見ない（仕様どおりでも画像と違えば不合格にする）。
"""

from __future__ import annotations

import argparse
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
    out = [np.c_[q, np.zeros(len(q))]]
    for t in a:
        q = ring(top * (1 - np.cos(t)))
        out.append(np.c_[q, hr + (hf - hr) * q[:, 1] / y - top * (1 - np.sin(t))])
    return np.vstack(out)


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


def feature_edges(vertices: np.ndarray, triangles: np.ndarray, view: dict) -> np.ndarray:
    """カメラに向いた面の折れ目（稜線・くぼみや穴の縁）の両端の画素座標。くぼみなどの位置を重ね合わせ画像で確かめるために使う。"""
    grid = max(float(np.ptp(vertices, 0).max()), 1e-9) * 1e-5
    _, first, same = np.unique(np.round(vertices / grid).astype(np.int64), axis=0, return_index=True, return_inverse=True)  # 面ごとに重複する頂点をまとめる
    xyz, tri = vertices[first], same.reshape(-1)[triangles]
    normal = np.cross(xyz[tri[:, 1]] - xyz[tri[:, 0]], xyz[tri[:, 2]] - xyz[tri[:, 0]])
    area = np.linalg.norm(normal, axis=1)
    tri, normal = tri[area > 0], normal[area > 0] / area[area > 0, None]
    r = cv2.Rodrigues(np.array(view["rotation"], float))[0]
    eye = -(r.T @ np.array(view["translation"], float)) * [1, 1, -1]
    facing = ((eye - xyz[tri[:, 0]]) * normal).sum(1) > 0
    edges = np.sort(np.vstack([tri[:, [0, 1]], tri[:, [1, 2]], tri[:, [2, 0]]]), axis=1)
    owner = np.tile(np.arange(len(tri)), 3)
    order = np.lexsort((edges[:, 1], edges[:, 0]))
    edges, owner = edges[order], owner[order]
    pair = np.flatnonzero((edges[:-1] == edges[1:]).all(1))
    a, b = owner[pair], owner[pair + 1]
    sharp = ((normal[a] * normal[b]).sum(1) < np.cos(np.radians(30))) & (facing[a] | facing[b])
    return project(xyz[edges[pair[sharp]].ravel()], view).reshape(-1, 2, 2)


def compare(vertices: np.ndarray, triangles: np.ndarray, measured: dict) -> list[dict]:
    corners = body_points(measured)
    rows = []
    for view in measured["views"]:
        want, have = project(corners, view), project(vertices, view)
        size = float(np.ptp(want, 0).max())
        both = np.vstack([want, have])
        mid, half = (both.min(0) + both.max(0)) / 2, float(np.ptp(both, 0).max()) * 0.6
        k, origin = _SIDE / (2 * half), mid - half
        a, b = (np.zeros((_SIDE, _SIDE), np.uint8) for _ in range(2))
        cv2.fillConvexPoly(a, cv2.convexHull(((want - origin) * k).round().astype(np.int32)), 255)
        tri = ((have - origin) * k).round().astype(np.int32)[triangles]
        for t in tri:
            cv2.fillConvexPoly(b, t, 255)
        d = gap(a, b) / k
        rows.append({"view": view, "px": float(d.mean()), "percent": float(d.mean() / size * 100), "origin": origin, "k": k, "want": a, "have": b, "edges": (feature_edges(vertices, triangles, view) - origin) * k})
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
    vertices, triangles = load_mesh(model, max(measured["dimensions"].values()) / 300)
    rows = compare(vertices, triangles, measured)

    tiles = []
    for r in rows:
        view, origin, k = r["view"], r["origin"], r["k"]
        image = Path(view["image"])
        if image.is_file():
            box = [int(origin[0]), int(origin[1]), int(origin[0] + _SIDE / k), int(origin[1] + _SIDE / k)]
            a = np.array(ImageOps.exif_transpose(Image.open(image)).convert("RGB").crop(box).resize((_SIDE, _SIDE), Image.LANCZOS))
        else:
            a = np.zeros((_SIDE, _SIDE, 3), np.uint8)
        for u, v in r["edges"].round().astype(int).tolist():
            cv2.line(a, u, v, (255, 170, 0), 1, cv2.LINE_AA)
        for mask, color in ((r["want"], (0, 255, 90)), (r["have"], (255, 60, 60))):
            cv2.polylines(a, [_outline(mask).astype(np.int32)], True, color, 2, cv2.LINE_AA)
        text = f"image {view['number']}  gap {r['percent']:.1f}%"
        cv2.putText(a, text, (12, 32), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (255, 255, 255), 2, cv2.LINE_AA)
        tiles.append(a)
    cols = min(3, len(tiles))
    tiles += [np.zeros_like(tiles[0])] * (-len(tiles) % cols)
    overlay = Path(args.output).resolve() if args.output else model.resolve().with_name(model.stem + "_check.png")
    if overlay.suffix.lower() != ".png":
        raise ValueError("--output must end with .png")
    overlay.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(np.vstack([np.hstack(tiles[n : n + cols]) for n in range(0, len(tiles), cols)])).save(overlay)

    mean, worst = (float(f([r["percent"] for r in rows])) for f in (np.mean, np.max))
    keys = ("width", "depth", "height")
    result = {
        "result": "pass" if mean <= MEAN_LIMIT and worst <= IMAGE_LIMIT and measured.get("match") == "good" else "fail",
        "gap_percent": round(mean, 2),
        "limit_percent": MEAN_LIMIT,
        "limit_percent_each_image": IMAGE_LIMIT,
        "size_mm": {
            "model": dict(zip(keys, np.ptp(vertices, 0).round(1).tolist())),
            "measured": dict(zip(keys, np.ptp(body_points(measured), 0).round(1).tolist())),  # 丸みで減る分も含めて比べる
        },
        "images": {f"image {r['view']['number']}": {"gap_px": round(r["px"], 1), "gap_percent": round(r["percent"], 2)} for r in rows},
        "output_path": str(overlay),
    }
    if measured.get("match") != "good":
        result["reason"] = "the measurement itself does not match the images well (match is not good). Measure again first"
    memory = _register(overlay)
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
