"""画像に座標の目盛りを重ねる。自動で測れない部位の位置を、LLM が目盛りを見て読み取るための画像を作る。

--face を付けると、その面を真正面から見た向きに直し、mm の目盛りを重ねる（長さをそのまま読める）。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from _common import finish, open_image, upright
from _common import main as run_script
from _views import FACES, load_measurement, plane, project, view_of

_LONG_SIDE = 1400


def _ticks(a: float, b: float, length: int, room) -> tuple[list[float], float]:
    """(数字を付ける値, 間隔)。間隔は 1・2・5 × 10^n で、6〜12 本を目安に、数字どうしがくっつかない広さにする。

    Args:
        length: a から b までの画素数。
        room: 数字の文字列 → その数字に要る画素数（すき間を含む）。
    """
    low, high = min(a, b), max(a, b)
    raw = (high - low) / 10
    unit = 10 ** np.floor(np.log10(raw))
    steps = [k * unit * 10**n for n in range(3) for k in (1, 2, 5)]
    first = min(range(4), key=lambda i: abs(np.log(steps[i] / raw)))
    for step in steps[first:]:
        values = [n * step for n in range(int(np.ceil(low / step)), int(np.floor(high / step)) + 1)]
        if len(values) < 2 or max(room(f"{v:g}") for v in values) <= step / (high - low) * length:
            break
    return values, float(step)


def _brighten(im: Image.Image) -> Image.Image:
    g = np.asarray(im.convert("L"))
    g = g[g > 0]  # 画像の外（真っ黒）は明るさの判断に入れない
    if g.size and g.mean() < 130:  # 黒い物は暗部を持ち上げないと境目が見えない
        im = im.point([round(255 * (v / 255) ** 0.5) for v in range(256)] * 3)
    return im


def draw_grid(im: Image.Image, x0: float, y0: float, x1: float, y1: float) -> tuple[Image.Image, dict[str, float], int]:
    """画像の左上が (x0, y0)、右下が (x1, y1) の目盛りを付ける。(余白に数字を書いた画像, 横と縦の線の間隔, 余白の幅) を返す。

    小さいモデルでも読めるように、数字は画像に重ねず、白い余白に大きく書き、線は数字のある所だけに引く
    （画像の上の小さい数字と細かい線では、読み取りの誤差が 3 倍ほど大きかった）。
    横の目盛りの数字は、横書きで入りきらなければ縦書きにする（Qwen4 での読み取り誤差は、線の少ない横書きと同じくらい）。
    """
    size = max(28, max(im.size) // 27)
    font = ImageFont.load_default(size)
    across, step_x = _ticks(x0, x1, im.width, lambda t: font.getlength(t) + 0.8 * size)
    finer, step = _ticks(x0, x1, im.width, lambda t: 1.5 * size)
    turned = step < step_x  # 横書きでは入りきらないときは、機械製図のように左へ 90 度倒して書き、線を細かくする
    if turned:
        across, step_x = finer, step
    down, step_y = _ticks(y0, y1, im.height, lambda t: 1.5 * size)
    labels = [across, down]
    m = round(max(font.getlength(f"{v:g}") for part in labels for v in part) + size * 0.8) if any(labels) else size * 2
    away = round(0.6 * size) if turned else 0  # 縦書きの端の数字が、角で左右の数字にくっつかないよう外へ離す
    m += away
    w, h = im.size
    out = Image.new("RGB", (w + 2 * m, h + 2 * m), "white")
    out.paste(im, (m, m))
    d = ImageDraw.Draw(out)
    for axis, (a, b, length) in enumerate(((x0, x1, w), (y0, y1, h))):
        for v in labels[axis]:
            p, tick = m + (v - a) / (b - a) * length, size // 4
            d.line([(p, m - tick), (p, m + h + tick)] if axis == 0 else [(m - tick, p), (m + w + tick, p)], (255, 230, 0), max(2, size // 16))
            for out_by, side in ((-away / 2, m / 2), (away / 2, m * 1.5 + (h if axis == 0 else w))):
                if axis == 0 and turned:
                    side += out_by
                    label = Image.new("L", (round(font.getlength(f"{v:g}")) + 4, round(1.3 * size)), 0)
                    ImageDraw.Draw(label).text((label.width / 2, label.height / 2), f"{v:g}", 255, font, anchor="mm")
                    label = label.rotate(90, expand=True)
                    out.paste("black", (round(p - label.width / 2), round(side - label.height / 2)), label)
                else:
                    d.text((p, side) if axis == 0 else (side, p), f"{v:g}", "black", font, anchor="mm")
    return out, {"horizontal": step_x, "vertical": step_y}, m


def face_corners(m: dict, face: str, margin: float) -> tuple[np.ndarray, tuple[float, float, float, float]]:
    """面を囲む四角の実物の位置（左上から時計回り）と、目盛りの範囲 (左, 上, 右, 下)。"""
    d = m["dimensions"]
    w, y, hr, hf = d["width"], d["depth"], d["height_rear"], d["height_front"]
    k = margin * w
    top = max(hr, hf) + k
    if face == "top":  # 縦の目盛りは面に沿った長さではなく y（後ろの辺からの距離）
        box = (-w / 2 - k, -k, w / 2 + k, y + k)
        z = lambda v: hr + (hf - hr) * v / y  # noqa: E731
        p = [(u, v, z(v)) for u, v in ((box[0], box[1]), (box[2], box[1]), (box[2], box[3]), (box[0], box[3]))]
    elif face == "desk" or face.startswith("z="):  # 本体の外にある物（コネクターなど）も入るよう、広めに
        z = 0.0 if face == "desk" else plane(m, face)[0][2]
        box = (-w / 2 - 3 * k, -3 * k, w / 2 + 3 * k, y + 3 * k)
        p = [(u, v, z) for u, v in ((box[0], box[1]), (box[2], box[1]), (box[2], box[3]), (box[0], box[3]))]
    elif face in ("front", "rear"):
        s = 1 if face == "front" else -1  # 後ろから見ると左右が逆になる
        box = (s * (-w / 2 - k), top, s * (w / 2 + k), -k)
        at = y if face == "front" else 0
        p = [(u, at, v) for u, v in ((box[0], box[1]), (box[2], box[1]), (box[2], box[3]), (box[0], box[3]))]
    else:
        s = 1 if face == "left" else -1
        a, b = -k, y + k
        box = (a, top, b, -k) if s > 0 else (b, top, a, -k)
        at = -w / 2 if face == "left" else w / 2
        p = [(at, u, v) for u, v in ((box[0], box[1]), (box[2], box[1]), (box[2], box[3]), (box[0], box[3]))]
    return np.array(p, float), box


def face_name(text: str) -> str:
    if text in FACES or text.startswith("z="):
        return text
    raise argparse.ArgumentTypeError(f"must be one of {', '.join(FACES)}, or like z=5 (a level plane 5 mm above the desk)")


def axes_of(face: str) -> tuple[str, str]:
    """面の画像の（横, 縦）の軸。"""
    if face in ("front", "rear"):
        return "x", "z"
    return ("y", "z") if face in ("left", "right") else ("x", "y")


def flatten(m: dict, im: Image.Image, view: dict, face: str) -> tuple[Image.Image, tuple[float, float, float, float], float]:
    """画像の中の面を真正面から見た画像に直す。(画像, mm の範囲, どれだけ正面から見えているか 0〜1)。裏側なら 0 以下。"""
    corners, box = face_corners(m, face, 0.25)
    w, h = abs(box[2] - box[0]), abs(box[3] - box[1])
    k = _LONG_SIDE / max(w, h)
    size = (round(w * k), round(h * k))
    source = np.float32(project(corners, view))
    seen = 4 * np.pi * cv2.contourArea(source, True) / cv2.arcLength(source, True) ** 2
    matrix = cv2.getPerspectiveTransform(source, np.float32([[0, 0], [size[0], 0], [size[0], size[1]], [0, size[1]]]))
    return _brighten(Image.fromarray(cv2.warpPerspective(np.array(im), matrix, size, flags=cv2.INTER_AREA))), box, float(seen)


def region_of(m: dict, view: dict) -> tuple[int, int, int, int]:
    """本体と、その周り（ケーブルなど）が入る画像の範囲。"""
    d = m["dimensions"]
    q = project(np.array([(x, y, z) for x in (-d["width"] / 2, d["width"] / 2) for y in (0, d["depth"]) for z in (0, max(d["height_rear"], d["height_front"]))]), view)
    k = 0.3 * float(np.ptp(q, 0).max())
    (x0, y0), (x1, y1), (w, h) = q.min(0) - k, q.max(0) + k, view["size"]
    return max(0, int(x0)), max(0, int(y0)), min(w, int(x1)), min(h, int(y1))


def run(args: argparse.Namespace) -> dict:
    out = Path(args.output).resolve()
    if out.suffix.lower() != ".png":
        raise ValueError("--output must end with .png")
    if args.face and not args.measurement:
        raise ValueError("--face needs --measurement (the JSON made by measure_box.py)")
    if args.measurement:
        if not args.image.isdigit():
            raise ValueError("with --measurement, give the image as its number (1, 2, ...)")
        m = load_measurement(args.measurement)
        view = view_of(m, int(args.image))
        path = Path(view["image"])
    else:
        m, view, path = None, None, Path(args.image)
    if not path.is_file():
        raise ValueError(f"image not found: {path}")
    im = upright(open_image(path))
    out.parent.mkdir(parents=True, exist_ok=True)

    if args.face:
        flat, box, seen = flatten(m, im, view, args.face)
        if seen < 0.02:
            raise ValueError(f"the {args.face} face cannot be seen, or is seen almost edge-on, in image {args.image}. Use another image")
        flat, step, _ = draw_grid(flat, *box)
        flat.save(out)
        across = axes_of(args.face)
        result = {"output_path": str(out), "unit": "mm", "horizontal": across[0], "vertical": across[1], "step": step}
        if m["scale"].startswith("unknown"):
            result["warning"] = "the real size is unknown (the width is set to 100 mm)"
        return finish(result, [out])

    if args.region:
        x0, y0, x1, y1 = args.region
        if x1 - x0 < 10 or y1 - y0 < 10:
            raise ValueError("--region must be: left top right bottom, in pixels of the image")
    elif view:
        x0, y0, x1, y1 = region_of(m, view)
    else:
        x0, y0, x1, y1 = 0, 0, im.width, im.height
    x0, y0, x1, y1 = max(0, int(x0)), max(0, int(y0)), min(im.width, int(x1)), min(im.height, int(y1))
    if x1 - x0 < 10 or y1 - y0 < 10:
        raise ValueError(f"the region is outside the image ({im.width} x {im.height})")
    part = im.crop((x0, y0, x1, y1))
    k = _LONG_SIDE / max(part.size)
    part = _brighten(part.resize((round(part.width * k), round(part.height * k)), Image.LANCZOS))
    part, step, _ = draw_grid(part, x0, y0, x1, y1)
    part.save(out)
    return finish({"output_path": str(out), "unit": "pixels of the image", "region": [x0, y0, x1, y1], "step": step}, [out])


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("image")
    ap.add_argument("--measurement")
    ap.add_argument("--face", type=face_name)
    ap.add_argument("--region", nargs=4, type=float, metavar=("LEFT", "TOP", "RIGHT", "BOTTOM"))
    ap.add_argument("--output", required=True)
    return run_script(run, ap)


if __name__ == "__main__":
    sys.exit(main())
