"""measure_box.py の結果（カメラの位置）を使い、本体の細かい部品の位置と大きさを mm で出す。

- --part: 面の上の部品。画像を、その面を真正面から見た画像に直してから、囲む四角を LLM に聞く。
- --point: 面の上に無い点。2 枚以上の画像で場所を聞き、視線どうしの交わりから求める。
LLM には画像の中の位置だけを聞く（目盛りの数字を読ませるより、ずっと正確に答える）。mm への変換は計算で行う。
"""

from __future__ import annotations

import argparse
import json
import sys
from itertools import combinations
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageOps

from _common import AGREE_LIMIT, MAYBE_POINT, POINT, agree, ask_images, finish, named, tmp_dir, to_pixels
from _common import main as run_script
from _views import load_measurement, meet, ray, view_of
from grid_image import axes_of, draw_grid, face_name, flatten, region_of

_IMAGES = 3  # 面がよく見える画像を、この枚数まで使う
_SEEN = 0.15  # これより斜めにしか見えない画像は、引き伸ばしたときにぼやけるので使わない


def _load(m: dict) -> dict[int, Image.Image]:
    images = {}
    for v in m["views"]:
        path = Path(v["image"])
        if not path.is_file():
            raise ValueError(f"image not found: {path}")
        images[v["number"]] = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
    return images


def _question(items: dict[str, str], what: str, example: str) -> tuple[str, list[str]]:
    keys = [f"p{n + 1}" for n in range(len(items))]
    return "\n".join([
        what,
        *(f"- {k}: {desc}" for k, desc in zip(keys, items.values())),
        "Give null for anything that cannot be seen in this image.",
        "Output only JSON like {" + ", ".join(f'"{k}": {example}' for k in keys) + "} with all the keys.",
    ]), keys  # fmt: skip


def measure_parts(m: dict, images: dict[int, Image.Image], face: str, parts: dict[str, str], tmp: Path, again: bool):
    """面の上の部品を囲む四角（mm）。(結果, 見つからなかった部品, 目盛りと四角を描いた画像)。"""
    flat = {i: flatten(m, im, view_of(m, i), face) for i, im in images.items()}
    order = [i for i in sorted(flat, key=lambda i: -flat[i][2]) if flat[i][2] >= _SEEN][:_IMAGES]
    if not order:
        raise ValueError(f"the {face} face is not seen well in any image. Ask the user for an image taken from in front of it")
    prompt, keys = _question(
        parts,
        f"This is a {m['object']}. Give the bounding box of each of these as [left, top, right, bottom], in coordinates normalized to 0-1000.",
        "[left, top, right, bottom]",
    )
    box_or_null = {"anyOf": [{**POINT, "minItems": 4, "maxItems": 4}, {"type": "null"}]}
    schema = {"type": "object", "properties": dict.fromkeys(keys, box_or_null), "required": keys}

    def read(a: dict, box: list[float]) -> dict:
        got = {}
        for k in keys:
            v = a.get(k)
            p = [to_pixels(v[:2], box), to_pixels(v[2:], box)] if isinstance(v, list) and len(v) == 4 else [None]
            if None not in p and p[1][0] > p[0][0] and p[1][1] > p[0][1]:
                got[k] = np.array(p).ravel()
        return got

    answers, _ = ask_images({i: flat[i][0] for i in order}, f"{m['object']} {face}", prompt, schema, read, tmp, again, whole=True)
    x0, y0, x1, y1 = flat[order[0]][1]
    w, h = flat[order[0]][0].size
    size = max(w, h)
    mm = abs(x1 - x0) / w
    each = {i: agree(answers[i], size) for i in order if i in answers}
    axes = axes_of(face)
    names = {"x": "width", "y": "depth", "z": "height"}
    found, missing, boxes = {}, [], {}
    for k, name in zip(keys, parts):
        seen = [i for i in order if k in each.get(i, {})]
        if not seen:
            missing.append(name)
            continue
        q = np.array([each[i][k] for i in seen])
        # 画像ごとの答えが分かれたら多数派を使い、同数なら面がいちばんよく見える画像の側にする。
        near = np.abs(q[:, None] - q[None]).max(2) <= AGREE_LIMIT / 100 * size
        best = near[int(near.sum(1).argmax())]
        b = q[best].mean(0)
        boxes[name] = b
        u = sorted((x0 + b[[0, 2]] / w * (x1 - x0)).tolist())
        v = sorted((y0 + b[[1, 3]] / h * (y1 - y0)).tolist())
        found[name] = {
            "face": face,
            axes[0]: round(sum(u) / 2, 2),
            axes[1]: round(sum(v) / 2, 2),
            names[axes[0]]: round(u[1] - u[0], 2),
            names[axes[1]]: round(v[1] - v[0], 2),
            "images_agree": f"{int(best.sum())} of {len(order)}",
            "plus_minus": round(max(0.3, float(np.abs(q[best] - b).max()) * mm), 1),
        }
        if best.sum() < 2:
            found[name]["warning"] = "only 1 image gives this position. Check it in the overlay"
    picture = flat[order[0]][0]
    draw_grid(picture, x0, y0, x1, y1)
    d = ImageDraw.Draw(picture)
    for name, b in boxes.items():
        d.rectangle(b.tolist(), outline=(255, 40, 40), width=4)
        d.text((b[0] + 6, b[1] + 6), name, (255, 40, 40), stroke_width=2, stroke_fill=(255, 255, 255))
    return found, missing, picture


def measure_free(m: dict, images: dict[int, Image.Image], items: dict[str, str], tmp: Path, again: bool):
    """面の上に無い点（mm）。(結果, 求められなかった点と理由)。"""
    region = {i: region_of(m, view_of(m, i)) for i in images}
    prompt, keys = _question(items, f"The image shows a {m['object']}. Give the position of each of these as [x, y] in coordinates normalized to 0-1000.", "[x, y]")
    schema = {"type": "object", "properties": dict.fromkeys(keys, MAYBE_POINT), "required": keys}

    def read(a: dict, box: list[float]) -> dict:
        return {k: np.array(p) for k in keys if (p := to_pixels(a.get(k), box)) is not None}

    parts = {i: im.crop(region[i]) for i, im in images.items()}
    answers, _ = ask_images(parts, m["object"], prompt, schema, read, tmp, again, whole=True)
    each = {i: agree(a, max(parts[i].size)) for i, a in answers.items()}
    limit = 0.05 * m["dimensions"]["width"]
    found, failed = {}, {}
    for k, name in zip(keys, items):
        rays = {i: ray(p[k] + region[i][:2], view_of(m, i)) for i, p in each.items() if k in p}
        if len(rays) < 2:
            failed[name] = f"found in {len(rays)} image(s) only, 2 or more are needed"
            continue
        # 全部の画像で合わなければ、食い違う画像を外す。2 本の視線は違う場所でも偶然交わりやすいので、3 枚までにする。
        for n in range(len(rays), min(len(rays), 3) - 1, -1):
            tried = []
            for use in combinations(rays, n):
                try:
                    p, miss = meet([rays[i] for i in use])
                except ValueError:
                    continue
                tried.append((miss, use, p))
            if tried and (best := min(tried, key=lambda t: t[0]))[0] <= limit:
                miss, use, p = best
                found[name] = {**{a: round(float(v), 2) for a, v in zip("xyz", p)}, "images": list(use), "miss_mm": round(miss, 2)}
                if len(use) == 2:
                    found[name]["warning"] = "from 2 images only. Treat it as a rough value"
                break
        else:
            failed[name] = "the images show different places. Describe a point that is visible from every side, such as the tip of something"
    return found, failed


def run(args: argparse.Namespace) -> dict:
    out = Path(args.output).resolve()
    if out.suffix.lower() != ".json":
        raise ValueError("--output must end with .json")
    m = load_measurement(args.measurement)
    parts, points = dict(named(t, "--part") for t in args.part), dict(named(t, "--point") for t in args.point)
    if not parts and not points:
        raise ValueError("give at least one --part or --point")
    if len(parts) != len(args.part) or len(points) != len(args.point):
        raise ValueError("each --part and --point needs a different name")
    images = _load(m)
    tmp = tmp_dir()
    result: dict = {"unit": "mm", "scale": m["scale"], "parts": {}, "points": {}, "not_found": {}}
    out.parent.mkdir(parents=True, exist_ok=True)
    files = [out]
    if parts:
        result["parts"], missing, picture = measure_parts(m, images, args.face, parts, tmp, args.ask_again)
        result["not_found"].update(dict.fromkeys(missing, "the answers differed, or it cannot be seen. Describe it in other words"))
        overlay = out.with_name(out.stem + "_overlay.png")
        picture.save(overlay)
        files.append(overlay)
        result["overlay_path"] = str(overlay)
    if points:
        result["points"], failed = measure_free(m, images, points, tmp, args.ask_again)
        result["not_found"].update(failed)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return finish({"output_paths": [str(p) for p in files], **result}, files)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("measurement")
    ap.add_argument("--face", type=face_name, default="top")
    ap.add_argument("--part", action="append", default=[])
    ap.add_argument("--point", action="append", default=[])
    ap.add_argument("--output", required=True)
    ap.add_argument("--ask-again", action="store_true")
    return run_script(run, ap)


if __name__ == "__main__":
    sys.exit(main())
