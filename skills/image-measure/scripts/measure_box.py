"""複数の画像から、箱形（上面が傾いていてもよい）の物の寸法を求める。

LLM には「角がどこに写っているか」だけを答えさせ、寸法は全画像に同時に合うように計算で求める
（LLM に寸法を推測させない）。結果は画像に重ねた画像と、ずれの大きさで確かめられる。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Callable

import cv2
import numpy as np
from PIL import Image

import _attached
import _base
import _box_solver
import _recess
from _common import MAYBE_POINT, QUAD, RETAKE, PoorImages, agree, ask_images, finish, load_images, main, named, quad_to_pixels, open_image, split_focal, tmp_dir, to_pixels, upright, write_measurement
from _views import load_measurement
from grid_image import draw_grid, flatten


BASE_ERROR = 0.03  # 台座がある物の高さの誤差の見込み（幅に対する比）
NEXT_STEP = "The dimensions are not reliable yet. Do not make a CAD model from them. Run the same command again with a clearer --object and --mark and with --ask-again. If it is still poor, tell the user and ask for more images"
STOP = "Stop measuring: this is poor measurement number {n}, and more tries with these images will not help. Do not make a CAD model, and do not use sizes from a memory or another chat instead. Tell the user that it could not be measured, and show overlay_path. " + RETAKE
EDGE_LIMIT = 0.85  # 画像の輪郭とのずれの上限（物の大きさに対する %）。1 枚でも超えたら、形かカメラの位置が違う


def _point_question(obj: str, mark: str, insets: list[str]) -> tuple[str, dict]:
    props = {
        "top": QUAD,
        "bottom": {"type": "array", "items": MAYBE_POINT, "minItems": 4, "maxItems": 4},
        "mark": MAYBE_POINT,
        **{f"inset{n}": {"anyOf": [QUAD, {"type": "null"}]} for n in range(len(insets))},
    }
    lines = [
        f"The image shows one object: {obj}. Its body is box-shaped; the top face may slope.",
        "Give pixel positions as [x, y] in coordinates normalized to 0-1000.",
        "- top: the 4 corners of the top face, clockwise in the image, starting from the top-left one. "
        "Corners are rounded: give the point where the two straight edges would meet.",
        "- bottom: for each top corner in the same order, the point straight below it where that vertical edge of the "
        "body meets the desk. null when that edge is hidden behind the body.",
        f"- mark: the center of this mark on the top face: {mark}. null when it cannot be seen.",
        *(
            f"- inset{n}: the 4 corners of this part of the top face, clockwise from its top-left one: {t}. null when it cannot be seen."
            for n, t in enumerate(insets)
        ),
        'Output only JSON like {"top": [[x,y],[x,y],[x,y],[x,y]], "bottom": [null,null,[x,y],[x,y]], "mark": [x,y]'
        + "".join(f', "inset{n}": [[x,y],[x,y],[x,y],[x,y]]' for n in range(len(insets)))
        + "}.",
    ]
    return "\n".join(lines), {"type": "object", "properties": props, "required": list(props)}


def _corner(name: str, g: np.ndarray, base: np.ndarray) -> np.ndarray:
    """角の座標。b = 壁の下端、f = 台座の底。"""
    p = _box_solver._xyz(["b" + name[1:] if name[0] == "f" else name], g)
    if name[0] == "b":
        p[0, 2] = base[1]
    elif name[0] == "f":
        p[0, :2] -= base[0] * np.array([np.sign(p[0, 0]), 1.0 if p[0, 1] > 0 else -1.0])
    return p


def write_grids(images: dict[int, Image.Image], m: dict, out: Path) -> dict[str, str]:
    """面ごとに、いちばんよく見える画像を真正面から見た向きに直し、mm の目盛りを付けて保存する。{面: パス}"""
    files = {}
    for face in ("top", "front", "rear", "left", "right"):
        flat, box, seen = max((flatten(m, images[v["number"]], v, face) for v in m["views"]), key=lambda t: t[2])
        if seen < 0.3:
            continue
        path = out.with_name(f"{out.stem}_grid_{face}.png")
        draw_grid(flat, *box)[0].save(path)
        files[face] = str(path)
    return files


def write_overlay(images: dict[int, Image.Image], r: dict, path: Path) -> None:
    """求めた形の線を画像に重ねた一覧画像（緑=外形、黄=くぼみ、赤=後ろの上の辺）。"""
    g = r["shape"]
    c = _box_solver.CORNERS
    edges = [("t" + c[k], "t" + c[(k + 1) % 4]) for k in range(4)] + [("b" + c[k], "b" + c[(k + 1) % 4]) for k in range(4)]
    edges += [("t" + n, "b" + n) for n in c]
    base = r["base"]
    if base.any():
        edges += [("f" + c[k], "f" + c[(k + 1) % 4]) for k in range(4)]
    for n in range((len(g) - 5) // 4):
        edges += [(f"i{n}{c[k]}", f"i{n}{c[(k + 1) % 4]}") for k in range(4)]
    tiles = []
    for i in sorted(r["cams"]):
        cam, size = r["cams"][i], images[i].size
        ends = {n: _box_solver.project(_corner(n, g, base), cam, r["focal"] * np.exp(cam[6]), size)[0] for e in edges for n in e}
        hidden = _box_solver._hidden_bottoms(g, cam)
        q = np.array(list(ends.values()))
        mid, half = (q.min(0) + q.max(0)) / 2, float(np.ptp(q, 0).max()) * 0.65
        box = [int(mid[0] - half), int(mid[1] - half), int(mid[0] + half), int(mid[1] + half)]
        a = np.array(images[i].crop(box).resize((640, 640), Image.LANCZOS))
        for p, s in edges:
            if {"b" + p[1:], "b" + s[1:]} & hidden and "t" not in (p[0], s[0]) or p in hidden or s in hidden:
                continue
            color = (255, 220, 0) if p[0] == "i" else (255, 60, 60) if {p, s} == {"tRL", "tRR"} else (0, 255, 90)
            u, v = (((ends[n] - box[:2]) * 640 / (2 * half)).round().astype(int).tolist() for n in (p, s))
            cv2.line(a, u, v, color, 2, cv2.LINE_AA)
        cv2.putText(a, f"image {i}  " + ("DOES NOT FIT" if i in r["lost"] else f"error {r['error'][i]:.1f}%"), (12, 32), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (255, 255, 255), 2, cv2.LINE_AA)
        tiles.append(a)
    cols = min(3, len(tiles))
    tiles += [np.zeros_like(tiles[0])] * (-len(tiles) % cols)
    Image.fromarray(np.vstack([np.hstack(tiles[k : k + cols]) for k in range(0, len(tiles), cols)])).save(path)


def _on_desk(p: np.ndarray, cam: np.ndarray, focal: float, size: tuple[int, int], height: float = 0.0) -> np.ndarray:
    """画素 p の視線が、机から height の高さの水平な面と交わる位置。"""
    r = cv2.Rodrigues(np.asarray(cam[:3], float))[0]
    eye = -r.T @ np.array([cam[3], cam[4], np.exp(cam[5])])
    f = focal * np.exp(cam[6]) * max(size)
    ray = r.T @ np.array([(p[0] - size[0] / 2) / f, (p[1] - size[1] / 2) / f, 1.0])
    t = -(eye[2] + height) / ray[2] if abs(ray[2]) > 1e-6 else -1.0  # project() の内側では z が下向き
    return (eye + ray * t)[:2] if t > 0 else np.full(2, np.nan)


def width_from_reference(images: dict, r: dict, reference: str, mm: float, tmp: Path, again: bool, height_mm: float = 0.0) -> tuple[float, float]:
    """机の上に写り込んだ、長さの分かる物から幅（mm）を求める。(幅, 画像どうしの差の割合)"""
    ends = [p.strip() for p in reference.split("|")]
    if len(ends) != 2 or not all(ends):
        raise ValueError('--reference must be "one end | other end"')
    prompt = (
        "Give two pixel positions in this image as [x, y] in coordinates normalized to 0-1000. null when it cannot be seen clearly.\n"
        f'- a: {ends[0]}\n- b: {ends[1]}\nOutput only JSON like {{"a": [x, y], "b": [x, y]}}.'
    )
    schema = {"type": "object", "properties": {"a": MAYBE_POINT, "b": MAYBE_POINT}, "required": ["a", "b"]}

    def read(a: dict, box: list[float]) -> dict | None:
        p = {k: to_pixels(a.get(k), box) for k in ("a", "b")}
        return None if None in p.values() else {k: np.array(v) for k, v in p.items()}

    answers, _ = ask_images({i: images[i] for i in r["cams"]}, reference, prompt, schema, read, tmp, again, whole=True)
    pixels = {}
    for i, a in answers.items():
        span = float(np.median([np.linalg.norm(p["a"] - p["b"]) for p in a]))
        got = agree(a, max(span, 0.03 * max(images[i].size)))
        if len(got) == 2:
            pixels[i] = got
    width = 0.0
    for _ in range(20):  # 高さは mm で分かっているが形は幅=1 なので、幅が決まるまで繰り返す
        lengths = []
        for i, got in pixels.items():
            a, b = (_on_desk(got[k], r["cams"][i], r["focal"], images[i].size, height_mm / width if width else 0.0) for k in ("a", "b"))
            n = float(np.linalg.norm(a - b))
            if np.isfinite(n) and n > 0.05:
                lengths.append(n)
        if not lengths:
            break
        before, width = width, mm / float(np.median(lengths))
        if abs(width - before) < 1e-6 * width:
            break
    if not lengths:
        raise ValueError("the --reference could not be found reliably in any image. Describe it in other words, or ask the user for the real width")
    mid = float(np.median(lengths))
    return mm / mid, float(np.ptp(lengths) / mid) if len(lengths) > 1 else float("nan")


def _rank(m: dict) -> tuple:
    """測定の良さ。合う画像の輪郭とのずれが小さいほど良い。"""
    e = list(m["r"]["error"].values())
    return m["good"], len(e) >= 3, -max(e, default=100.0)


def _best_of_two(measure: Callable[[bool, dict], dict], again: bool) -> dict:
    """measure(聞き直すか, 前の答え) の結果。画像に合わないときは 1 回だけ聞き直し、良い方を返す。

    LLM の答えは聞くたびに少し違う。測り直すかどうかを小さいモデルに判断させると、合わないまま先へ進むことがある。
    """
    try:
        first = measure(again, {})
    except PoorImages:
        raise
    except ValueError:
        return measure(True, {})
    if first["good"]:
        return first
    try:
        second = measure(True, first["answers"])
    except ValueError:
        return first
    return max(first, second, key=_rank)


def _measure(args: argparse.Namespace, images: dict, sizes: dict, insets: list, focal: float | None, zoom: dict, question: tuple, again: bool, earlier: dict) -> dict:
    """LLM に位置を聞き、全画像に合う形を求める。earlier は前に聞いた答え。"""
    read, prompt, schema = question
    answers, dropped = ask_images(images, args.object, prompt, schema, read, tmp_dir(), again, need_clear=3)
    for i, a in earlier.items():  # 前に聞いた答えも合わせて多数決を取る
        answers[i] = answers.get(i, []) + a
        dropped.pop(i, None)
    points = {}
    for i, a in answers.items():
        pts, why = _box_solver.agreed_points(a)
        if why:
            dropped[i] = why
        else:
            points[i] = pts
    if len(points) < 2:
        raise ValueError("the shape could not be worked out. Images not used: " + json.dumps(dropped, ensure_ascii=False))
    for n, (name, _) in enumerate(insets):
        if sum(sum(q.startswith(f"i{n}") for q in p) >= 3 for p in points.values()) < 2:
            raise ValueError(f"--inset {name!r} was found in fewer than 2 images. Describe it in other words, or leave it out")
    r = _box_solver.solve(points, sizes, len(insets), focal, zoom)
    r["dropped"] = {**dropped, **r["dropped"]}
    solid = list(r["cams"])
    _box_solver.add_by_shape(r, {i: a for i, a in answers.items() if i in r["dropped"]}, sizes, zoom)
    g = _box_solver.snap(r, images, focal, zoom=zoom)
    # ここまでの形は、底まで真っすぐな箱と仮定した参考値。面を真正面に直した画像で下の縁を LLM に見せ、台座があれば形に加える。
    lines = _base.find_base(r, images, args.object, tmp_dir(), again)
    # 画像を 1 枚ずつ外しても同じ寸法になるかで、信頼できる幅を見積もる。
    others = []
    if len(r["cams"]) >= 3:
        others = [_box_solver.fit_rounding(r, images, lines, i)[2] if lines else _box_solver.snap(r, images, focal, without=i, zoom=zoom)[:3] for i in solid]

    side, top, r["base"] = _box_solver.fit_rounding(r, images, lines)
    spread = np.abs(np.array(others) - (r["shape"] if lines else g)[:3]).max(0) if others else None

    if spread is not None and lines:
        # 台座の高さは、せり出した壁に隠れて見えにくく、画像を 1 枚外したときの差より大きくずれることがある。
        spread[1:] = np.maximum(spread[1:], BASE_ERROR)
    worst = float(spread.max()) if spread is not None else 1.0
    good = len(r["error"]) >= 3 and max(r["error"].values()) <= EDGE_LIMIT and worst <= 0.06
    return {"r": r, "side": side, "top": top, "lines": lines, "spread": spread, "good": good, "answers": answers}


def _scaled(v, k: float):
    return {a: _scaled(b, k) for a, b in v.items()} if isinstance(v, dict) else [_scaled(b, k) for b in v] if isinstance(v, list) else round(v * k, 2) if isinstance(v, (int, float)) and not isinstance(v, bool) else v


def rescale(path: str, width: float, out: Path) -> dict:
    """測り終えた結果の幅だけを実寸に合わせる。形の比は変えないので、LLM に聞き直さない。"""
    m = load_measurement(path)
    k = width / m["dimensions"]["width"]
    for key in ("dimensions", "rounding", "base", "insets", "plus_minus", "attached"):
        if m.get(key):
            m[key] = _scaled(m[key], k)
    for v in m["views"]:
        v["translation"] = [t * k for t in v["translation"]]
    m["scale"] = "real"
    images = {}
    for v in m["views"]:
        if not Path(v["image"]).is_file():
            raise ValueError(f"image not found: {v['image']}")
        images[v["number"]] = upright(open_image(Path(v["image"])))
    out.parent.mkdir(parents=True, exist_ok=True)
    write_measurement(m, out)
    grids = write_grids(images, m, out)
    paths = [out, *map(Path, grids.values())]
    return finish({"output_paths": [str(p) for p in paths], "grid_paths": grids, **{a: b for a, b in m.items() if a != "views"}}, paths)


def _poor_count() -> int:
    """この会話で、画像に合わない測定になった回数（今回を含む）。同じ画像で測り直し続けるのを止めるため。新しい添付があれば数え直す。"""
    uploads = sorted(p.name for p in (tmp_dir().parent / "uploads").glob("*"))
    path = tmp_dir() / f"poor_count_{hashlib.sha256(json.dumps(uploads).encode()).hexdigest()[:12]}.txt"
    try:
        n = int(path.read_text()) + 1
    except (OSError, ValueError):
        n = 1
    path.write_text(str(n))
    return n


def run(args: argparse.Namespace) -> dict:
    out = Path(args.output).resolve()
    if out.suffix.lower() != ".json":
        raise ValueError("--output must end with .json")
    if args.width_mm is not None and args.width_mm <= 0:
        raise ValueError("--width-mm must be greater than 0")
    if len(args.images) == 1 and args.images[0].lower().endswith(".json"):
        if args.width_mm is None:
            raise ValueError("to set the real size of a finished measurement, give --width-mm")
        return rescale(args.images[0], args.width_mm, out)
    if not args.object or not args.mark:
        raise ValueError("--object and --mark are required to measure images")
    if (args.reference is None) != (args.reference_mm is None):
        raise ValueError("give --reference and --reference-mm together")
    if args.reference_mm is not None and args.reference_mm <= 0:
        raise ValueError("--reference-mm must be greater than 0")
    insets = [named(t, "--inset") for t in args.inset]
    images, focals, files = load_images(args.images, 3, out)
    sizes = {i: im.size for i, im in images.items()}
    focal, zoom = split_focal(focals)

    def read(a: dict, box: list[float]) -> dict | None:
        top = quad_to_pixels(a.get("top"), box)
        bottom = a.get("bottom")
        if top is None:
            return None
        return {
            "top": top,
            "bottom": [to_pixels(p, box) for p in bottom] if isinstance(bottom, list) and len(bottom) == 4 else [None] * 4,
            "mark": to_pixels(a.get("mark"), box),
            "insets": [quad_to_pixels(a.get(f"inset{n}"), box) for n in range(len(insets))],
        }

    prompt, schema = _point_question(args.object, args.mark, [t for _, t in insets])
    best = _best_of_two(lambda again, earlier: _measure(args, images, sizes, insets, focal, zoom, (read, prompt, schema), again, earlier), args.ask_again)
    r, side, top, lines, spread = (best[k] for k in ("r", "side", "top", "lines", "spread"))
    g = r["shape"]

    width, scale = args.width_mm, "real"
    if width is None and args.reference:
        width, gap = width_from_reference(images, r, args.reference, args.reference_mm, tmp_dir(), args.ask_again, args.reference_height_mm)
        seen = "seen in 1 image only" if np.isnan(gap) else f"the images differ by {gap * 100:.0f}%"
        scale = f"estimated from --reference ({seen}). Tell the user, and ask for the real width if the size matters"
    elif width is None:
        width, scale = 100.0, f'unknown: the width is set to 100. Ask the user for the real width, then run: measure_box.py "{out}" --width-mm <width> --output "{out}"'
    keys = {"depth": 0, "height_rear": 1, "height_front": 2}
    dims = {"width": round(width, 2), **{k: round(float(g[n]) * width, 2) for k, n in keys.items()}}
    parts = [
        {"name": name, **{k: round(float(v) * width, 2) for k, v in zip(("x", "y", "width", "depth"), g[5 + 4 * n :][:4])}}
        for n, (name, _) in enumerate(insets)
    ]
    mean = float(np.mean(list(r["error"].values())))
    lost = "does not fit: the edges of the shape were not found in the image"
    poor = 0 if best["good"] else _poor_count()
    out.parent.mkdir(parents=True, exist_ok=True)
    overlay = out.with_name(out.stem + "_overlay.png")
    write_overlay(images, r, overlay)
    result = {
        "shape": "box",
        "object": args.object,
        "unit": "mm",
        "scale": scale,
        "dimensions": dims,
        "rounding": {"side_edges": round(side * width, 2), "top_edges": round(top * width, 2)},
        **({"base": {"inset": round(float(r["base"][0]) * width, 2), "height": round(float(r["base"][1]) * width, 2)}} if lines else {}),
        "insets": parts,
        "plus_minus": {k: round(float(spread[n]) * width, 2) for k, n in keys.items()} if spread is not None else None,
        "match": "good" if best["good"] else "poor",
        **({} if best["good"] else {"next_step": NEXT_STEP if poor == 1 else STOP.format(n=poor)}),
        "error_percent": {"all": lost if r["lost"] else round(mean, 1), **{f"image {i}": lost if i in r["lost"] else round(e, 1) for i, e in sorted(r["error"].items())}},
        "images_not_used": {f"image {i}": why for i, why in sorted(r["dropped"].items())},
    }
    # カメラの位置（mm）。CAD モデルを画像に重ねて確かめるのに使う。長いので画面には出さず、ファイルにだけ書く。
    views = [
        {
            "image": str(files[i].resolve()),
            "number": i,
            "size": list(sizes[i]),
            "rotation": [float(v) for v in cam[:3]],
            "translation": [float(v) * width for v in (cam[3], cam[4], np.exp(cam[5]))],
            "focal_px": float(r["focal"] * np.exp(cam[6]) * max(sizes[i])),
        }
        for i, cam in sorted(r["cams"].items())
    ]
    saved = {**result, "views": views}
    for part, (_, what) in zip(parts, insets):
        if sink := _recess.find_sink(saved, images, part):
            part["sink"] = sink
        if slope := _recess.find_slope(saved, images, part, what, tmp_dir(), args.ask_again):
            part["slope"] = slope
    saved["attached"] = result["attached"] = _attached.find_attached(saved, images, tmp_dir(), args.ask_again)
    write_measurement(saved, out)
    grids = write_grids(images, saved, out)
    paths = [out, overlay, *map(Path, grids.values())]
    return finish({"output_paths": [str(p) for p in paths], "overlay_path": str(overlay), "grid_paths": grids, **result}, paths)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("images", nargs="+")
    ap.add_argument("--object")
    ap.add_argument("--mark")
    ap.add_argument("--inset", action="append", default=[])
    ap.add_argument("--width-mm", type=float)
    ap.add_argument("--reference")
    ap.add_argument("--reference-mm", type=float)
    ap.add_argument("--reference-height-mm", type=float, default=0.0)
    ap.add_argument("--output", required=True)
    ap.add_argument("--ask-again", action="store_true")
    sys.exit(main(run, ap))
