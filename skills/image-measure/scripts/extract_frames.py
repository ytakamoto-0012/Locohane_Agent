"""動画から、測定に使うコマを画像として取り出す。ぶれの少ないコマを、カメラの動きに合わせて散らばるように選ぶ。"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from _common import RETAKE, finish
from _common import main as run_script
from _video import COUNT, contact_sheet, extract
from PIL import Image

# 短い辺がこれより小さい動画は、物が小さく写っていて測れないことが多い（スマホのブラウザから直接撮ると 360x480 になる）。
MIN_SIDE = 700


def run(args: argparse.Namespace) -> dict:
    if not 1 <= args.count <= 40:
        raise ValueError("--count must be from 1 to 40")
    if args.start < 0 or (args.end is not None and args.end <= args.start):
        raise ValueError("--start and --end are seconds, and --end must be after --start")
    folder = Path(args.output_dir).resolve()
    files, seconds, way = extract(args.video, folder, args.count, args.start, args.end)
    sheet = folder / f"{Path(args.video).stem}_all.jpg"
    contact_sheet(files, sheet)
    with Image.open(files[0]) as im:
        size = im.size
    result: dict = {"output_paths": [str(p) for p in files], "overview_path": str(sheet), "seconds": seconds}
    warnings = []
    if min(size) < MIN_SIDE:
        warnings.append(f"the video is small ({size[0]} x {size[1]} pixels), so measuring may not be possible. {RETAKE}")
    if way < 0.1 and args.count > 1:
        warnings.append("the camera hardly moves, so dimensions cannot be measured from these images. Ask for a video that moves around the object")
    if warnings:
        result["warning"] = ". ".join(warnings)
    return finish(result, [*files, sheet])


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("video")
    ap.add_argument("--output-dir", required=True)
    ap.add_argument("--count", type=int, default=COUNT)
    ap.add_argument("--start", type=float, default=0.0)
    ap.add_argument("--end", type=float)
    return run_script(run, ap)


if __name__ == "__main__":
    sys.exit(main())
