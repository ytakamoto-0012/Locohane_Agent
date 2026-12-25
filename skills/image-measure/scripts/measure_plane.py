"""画像 1 枚から、平らな面の上の寸法を求める。同じ面にある、大きさの分かる四角い物（A4 用紙・カードなど）を基準にする。"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import cv2
import numpy as np

from _common import FOCAL, MAYBE_POINT, QUAD, agree, ask_images, finish, load_images, main, named, quad_to_pixels, tmp_dir, to_pixels


def flatten(quad: np.ndarray, w: float, h: float, size: tuple[int, int], focal: float) -> tuple[np.ndarray, bool]:
    """基準の四角（時計回り）を実寸の面へ写す行列と、縦横の向きがはっきり決まったか。

    画像では長い辺が短く写ることがあるので、2 通りの向きのうちカメラの見え方として無理のない方を選ぶ。
    """
    k = np.array([[focal * max(size), 0, size[0] / 2], [0, focal * max(size), size[1] / 2], [0, 0, 1.0]])
    best = []
    for a, b in ((w, h), (h, w)):
        real = np.float32([[0, 0], [a, 0], [a, b], [0, b]])
        obj = np.hstack([real - [a / 2, b / 2], np.zeros((4, 1))]).astype(np.float32)
        _, _, _, err = cv2.solvePnPGeneric(obj, quad.astype(np.float32), k, None, flags=cv2.SOLVEPNP_IPPE)
        best.append((float(np.min(err)), cv2.getPerspectiveTransform(np.float32(quad), real)))
    best.sort(key=lambda t: t[0])
    return best[0][1], abs(w - h) < 0.02 * w or best[1][0] > 1.5 * best[0][0]


def same_start(samples: list[dict]) -> list[dict]:
    """基準の四角の始まりの角を、1 つ目の答えにそろえる（斜めに写ると、答えごとに始まりの角が変わるため）。"""
    first = np.array([samples[0][f"ref{n}"] for n in range(4)])
    out = []
    for s in samples:
        q = np.array([s[f"ref{n}"] for n in range(4)])
        q = min((np.roll(q, -k, 0) for k in range(4)), key=lambda c: np.linalg.norm(c - first))
        out.append(s | {f"ref{n}": p for n, p in enumerate(q)})
    return out


def run(args: argparse.Namespace) -> dict:
    out = Path(args.output).resolve()
    if out.suffix.lower() != ".json":
        raise ValueError("--output must end with .json")
    m = re.fullmatch(r"\s*([\d.]+)\s*[xX×]\s*([\d.]+)\s*", args.reference_mm)
    if not m or min(w := float(m[1]), h := float(m[2])) <= 0:
        raise ValueError('--reference-mm must be like "297x210"')
    lengths = dict(named(t, "--length") for t in args.length)
    if not lengths or len(lengths) != len(args.length):
        raise ValueError("give at least one --length, each with a different name")
    ends = {}
    for name, desc in lengths.items():
        parts = [p.strip() for p in desc.split("|")]
        if len(parts) != 2 or not all(parts):
            raise ValueError(f'--length must be "name: one end | other end": {name!r}')
        ends[name] = parts
    images, focals, _ = load_images([args.image], 1, out)
    keys = {f"p{2 * n + e + 1}": (name, e) for n, name in enumerate(ends) for e in (0, 1)}
    prompt = "\n".join([
        "Give pixel positions in this image as [x, y] in coordinates normalized to 0-1000.",
        f"- ref: the 4 corners of this rectangle, clockwise in the image, starting from the top-left one: {args.reference}.",
        *(f"- {k}: {ends[name][e]}. null when it cannot be seen." for k, (name, e) in keys.items()),
        'Output only JSON like {"ref": [[x,y],[x,y],[x,y],[x,y]], "p1": [x, y], "p2": [x, y]} with all the keys.',
    ])  # fmt: skip
    schema = {"type": "object", "properties": {"ref": QUAD, **dict.fromkeys(keys, MAYBE_POINT)}, "required": ["ref", *keys]}

    def read(a: dict, box: list[float]) -> dict | None:
        q = quad_to_pixels(a.get("ref"), box)
        if q is None:
            return None
        q = np.array(q)
        if cv2.contourArea(np.float32(q), True) < 0:
            q = q[::-1]
        q = np.roll(q, -int(q.sum(1).argmin()), 0)  # 始まりの角を左上にそろえる
        got = {f"ref{n}": p for n, p in enumerate(q)}
        return got | {k: np.array(p) for k in keys if (p := to_pixels(a.get(k), box)) is not None}

    target = f"{args.reference}, together with everything next to it that is measured: {'; '.join(p for e in ends.values() for p in e)}"
    answers, failed = ask_images(images, target, prompt, schema, read, tmp_dir(), args.ask_again)
    if 1 not in answers:
        raise ValueError(f"the points could not be found: {failed[1]}")
    size = float(np.median([np.ptp(np.array(list(p.values())), 0).max() for p in answers[1]]))
    got = agree(same_start(answers[1]), size)
    if any(f"ref{n}" not in got for n in range(4)):
        raise ValueError("the corners of --reference differed each time the LLM was asked. Describe it in other words, or take the image again")
    quad = np.array([got[f"ref{n}"] for n in range(4)])
    matrix, sure = flatten(quad, w, h, images[1].size, focals[1] or FOCAL)
    result: dict = {"shape": "plane", "unit": "mm", "scale": "real", "lengths": {}, "not_found": []}
    for n, name in enumerate(ends):
        p = [got.get(f"p{2 * n + e + 1}") for e in (0, 1)]
        if p[0] is None or p[1] is None:
            result["not_found"].append(name)
            continue
        a, b = cv2.perspectiveTransform(np.float64([p]), matrix)[0]
        result["lengths"][name] = round(float(np.linalg.norm(a - b)), 1)
    if not sure:
        result["warning"] = "it is not clear which side of the reference is the long one. Take an image from more directly above"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    overlay = out.with_name(out.stem + "_overlay.png")
    a = np.array(images[1])
    t = max(2, max(a.shape) // 700)
    cv2.polylines(a, [quad.round().astype(np.int32)], True, (0, 255, 90), t, cv2.LINE_AA)
    for n in range(len(ends)):
        p = [got.get(f"p{2 * n + e + 1}") for e in (0, 1)]
        if p[0] is not None and p[1] is not None:
            cv2.line(a, *(tuple(int(v) for v in q) for q in p), (255, 60, 60), t, cv2.LINE_AA)
    from PIL import Image

    im = Image.fromarray(a)
    im.thumbnail((1600, 1600))
    im.save(overlay)
    return finish({"output_paths": [str(out), str(overlay)], "overlay_path": str(overlay), **result}, [out, overlay])


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("image")
    ap.add_argument("--reference", required=True)
    ap.add_argument("--reference-mm", required=True)
    ap.add_argument("--length", action="append", default=[])
    ap.add_argument("--output", required=True)
    ap.add_argument("--ask-again", action="store_true")
    sys.exit(main(run, ap))
