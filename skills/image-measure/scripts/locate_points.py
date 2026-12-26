"""画像の上で読み取った座標（画素）を、実物の位置（mm）に直し、点どうしの距離を出す。

1 枚の画像にしか無い点は、視線と面の交点として求める（--plane）。2 枚以上にある点は、視線どうしの交わりから高さも含めて求める。
"""

from __future__ import annotations

import argparse
import sys
from itertools import combinations

import numpy as np

from _common import main as run_script
from _views import hit, load_measurement, meet, plane, ray, view_of


def run(args: argparse.Namespace) -> dict:
    m = load_measurement(args.measurement)
    seen: dict[str, dict[int, tuple[float, float]]] = {}
    for name, number, x, y in args.point:
        try:
            i, uv = int(number), (float(x), float(y))
        except ValueError:
            raise ValueError(f"--point must be: name image_number x y, got {[name, number, x, y]}") from None
        w, h = view_of(m, i)["size"]
        if not (0 <= uv[0] <= w and 0 <= uv[1] <= h):
            raise ValueError(f"--point {name}: ({x}, {y}) is outside image {i} ({w} x {h})")
        seen.setdefault(name, {})[i] = uv
    surface = plane(m, args.plane) if args.plane else None
    points, xyz = {}, {}
    limit = 0.05 * m["dimensions"]["width"]
    for name, at in seen.items():
        if len(at) == 1:
            if surface is None:
                raise ValueError(f"--point {name} is given in 1 image only. Give the same point in another image, or give --plane")
            ((i, uv),) = at.items()
            p, how = hit(uv, view_of(m, i), surface), {"from": f"plane {args.plane}"}
        else:
            p, miss = meet([ray(uv, view_of(m, i)) for i, uv in at.items()])
            how = {"from": f"{len(at)} images", "miss_mm": round(miss, 2)}
            if miss > limit:
                how["warning"] = "the images do not agree. Read the coordinates again: it may not be the same point"
        xyz[name] = p
        points[name] = {**{k: round(float(v), 2) for k, v in zip("xyz", p)}, **how}
    result = {"unit": "mm", "scale": m["scale"], "points": points}
    if len(xyz) > 1:
        result["distances"] = {f"{a} - {b}": round(float(np.linalg.norm(xyz[a] - xyz[b])), 2) for a, b in combinations(xyz, 2)}
    return result


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("measurement")
    ap.add_argument("--point", nargs=4, action="append", required=True, metavar=("NAME", "IMAGE", "X", "Y"))
    ap.add_argument("--plane")
    return run_script(run, ap)


if __name__ == "__main__":
    sys.exit(main())
