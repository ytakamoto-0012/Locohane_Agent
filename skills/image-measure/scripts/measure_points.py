"""複数の画像から、名前を付けた点どうしの距離を求める（物の形は問わない）。"""

from __future__ import annotations

import argparse
import json
import sys
from itertools import combinations
from pathlib import Path

import numpy as np

import _point_solver
from _common import MAYBE_POINT, agree, ask_images, finish, load_images, main, named, tmp_dir, to_pixels


def run(args: argparse.Namespace) -> dict:
    out = Path(args.output).resolve()
    if out.suffix.lower() != ".json":
        raise ValueError("--output must end with .json")
    points = dict(named(t, "--point") for t in args.point)
    if len(points) != len(args.point):
        raise ValueError("each --point needs a different name")
    if len(points) < _point_solver.MIN_SHARED:
        raise ValueError(f"give at least {_point_solver.MIN_SHARED} --point")
    known = None
    if args.known:
        a, b, mm = args.known
        if a not in points or b not in points or a == b:
            raise ValueError("--known needs two different names given with --point")
        try:
            known = (a, b, float(mm))
        except ValueError:
            raise ValueError(f"--known: the length must be a number: {mm!r}") from None
        if known[2] <= 0:
            raise ValueError("--known: the length must be greater than 0")
    images, focals, _ = load_images(args.images, 3, out)
    values = [f for f in focals.values() if f]
    focal = float(np.median(values)) if len(values) == len(images) else None

    names = list(points)
    keys = [f"p{n}" for n in range(1, len(names) + 1)]
    prompt = "\n".join([
        f"The image shows this object: {args.object}. Give the pixel positions of these points of the object as [x, y] "
        "in coordinates normalized to 0-1000. null when the point is hidden or you are not sure.",
        *(f"- {k}: {points[n]}" for k, n in zip(keys, names)),
        'Output only JSON like {"p1": [x, y], "p2": null, ...} with all the keys.',
    ])  # fmt: skip
    schema = {"type": "object", "properties": dict.fromkeys(keys, MAYBE_POINT), "required": keys}

    def read(a: dict, box: list[float]) -> dict | None:
        got = {n: np.array(p) for k, n in zip(keys, names) if (p := to_pixels(a.get(k), box)) is not None}
        return got or None

    answers, dropped = ask_images(images, args.object, prompt, schema, read, tmp_dir(), args.ask_again)
    seen = {}
    for i, a in answers.items():
        size = float(np.median([np.ptp(np.array(list(p.values())), 0).max() for p in a]))
        seen[i] = agree(a, size)
        if len(seen[i]) < _point_solver.MIN_SHARED:
            dropped[i] = f"only {len(seen[i])} points were found reliably"
            del seen[i]
    r = _point_solver.solve(seen, {i: im.size for i, im in images.items()}, focal)
    dropped.update({i: "it does not fit the other images" for i in seen if i not in r["error"]})
    xyz = r["xyz"]
    if known:
        if known[0] not in xyz or known[1] not in xyz:
            raise ValueError("a point of --known was not found in 2 or more images. Give another length you know")
        k = known[2] / float(np.linalg.norm(xyz[known[0]] - xyz[known[1]]))
    else:
        k = 100 / max(float(np.linalg.norm(xyz[a] - xyz[b])) for a, b in combinations(xyz, 2))
    mean = float(np.sqrt(np.mean(np.square(list(r["error"].values())))))
    result = {
        "shape": "points",
        "object": args.object,
        "unit": "mm",
        "scale": "real" if known else "unknown: the longest distance is set to 100. Ask the user for one real length, then run again with --known",
        "distances": {f"{a} - {b}": round(float(np.linalg.norm(xyz[a] - xyz[b])) * k, 2) for a, b in combinations(xyz, 2)},
        "points_not_found": [n for n in names if n not in xyz],
        "match": "good" if len(r["error"]) >= 3 and mean <= 2.0 else "poor",
        "error_percent": {"all": round(mean, 1), **{f"image {i}": round(e, 1) for i, e in sorted(r["error"].items())}},
        "images_not_used": {f"image {i}": why for i, why in sorted(dropped.items())},
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return finish({"output_path": str(out), **result}, [out])


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("images", nargs="+")
    ap.add_argument("--object", required=True)
    ap.add_argument("--point", action="append", default=[])
    ap.add_argument("--known", nargs=3, metavar=("NAME1", "NAME2", "MM"))
    ap.add_argument("--output", required=True)
    ap.add_argument("--ask-again", action="store_true")
    sys.exit(main(run, ap))
