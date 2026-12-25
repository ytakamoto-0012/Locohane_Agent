"""image-measure の共通部分: 画像の読み込み、LLM への質問、答えの多数決、一時フォルダ、パスメモリー。"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import traceback
from collections.abc import Callable
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

import _video

# 同じ画像を切り抜き方を変えて何回か聞き、2 回以上一致した点だけを使う。1 回の答えは数 % ずれるため。
MARGINS = (0.12, 0.25, 0.18, 0.30, 0.15, 0.21)
AGREE_LIMIT = 4.0  # 聞くたびの答えが一致したとみなす差（写っている物の大きさに対する %）
POINT = {"type": "array", "items": {"type": "integer"}, "minItems": 2, "maxItems": 2}
MAYBE_POINT = {"anyOf": [POINT, {"type": "null"}]}
QUAD = {"type": "array", "items": POINT, "minItems": 4, "maxItems": 4}
FOCAL = 0.75  # 焦点距離（画像の長辺に対する比）。EXIF に無いときの値（スマートフォンの標準カメラ）


def tmp_dir() -> Path:
    name = os.environ.get("AGENT_EXEC_TMP_NAME") or os.environ.get("AGENT_THREAD_ID") or "_no_session"
    out = Path(os.environ.get("AGENT_DEFAULT_WORKDIR") or "./data/temp") / f"_tmp_{name}" / "image_measure"
    out.mkdir(parents=True, exist_ok=True)
    return out


def register(path: Path) -> dict[str, str]:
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
    idx = path_memory.register(thread_id, str(path), pm_dir, max_entries, description="image-measure")
    return {} if idx is None else {f"@{idx}": str(path)}


def load_images(given: list[str], at_least: int, out: Path) -> tuple[dict[int, Image.Image], dict[int, float | None], dict[int, Path]]:
    """画像（1 から番号を付ける）、EXIF から分かる焦点距離（長辺に対する比。無ければ None）、画像ファイル。

    動画は、出力ファイル out の隣のフォルダにコマを画像として取り出して使う。
    """
    paths = []
    for p in given:
        if _video.is_video(p):
            paths += _video.extract(p, out.with_name(out.stem + "_frames"), _video.COUNT if at_least > 1 else 1)[0]
        else:
            paths.append(Path(p))
    if missing := [str(p) for p in paths if not p.is_file()]:
        raise ValueError("image not found: " + ", ".join(missing))
    if len(paths) < at_least:
        raise ValueError(f"give at least {at_least} images taken from different directions, or a video that moves around the object")
    images, focal = {}, {}
    for i, p in enumerate(paths, 1):
        im = Image.open(p)
        f35 = im.getexif().get_ifd(0x8769).get(0xA405)  # FocalLengthIn35mmFilm
        ratio = max(im.size) / float(np.hypot(*im.size))
        focal[i] = float(f35) / 43.27 / ratio if f35 else None
        images[i] = ImageOps.exif_transpose(im).convert("RGB")
    return images, focal, dict(enumerate(paths, 1))


def ask(jobs: list[dict], tmp: Path) -> list[dict | None]:
    """まとめて聞き、JSON にできた答えを順に返す（できなかったものは None）。"""
    if not jobs:
        return []
    job_file = tmp / "jobs.json"
    job_file.write_text(json.dumps(jobs, ensure_ascii=False), encoding="utf-8")
    python = os.environ.get("LOCOHANE_PYTHON") or sys.executable
    helper = Path(__file__).resolve().parent / "_ask_llm.py"
    proc = subprocess.run(
        [python, "-X", "utf8", str(helper), str(job_file)], capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    out: list[dict | None] = [None] * len(jobs)
    errors = []
    for line in proc.stdout.splitlines():
        try:
            r = json.loads(line)
            if "error" in r:
                errors.append(r["error"])
                continue
            text = r["text"]
            out[r["i"]] = json.loads(text[text.index("{") : text.rindex("}") + 1])
        except (ValueError, KeyError, TypeError):
            continue
    if all(o is None for o in out):
        raise RuntimeError("the LLM gave no usable answer: " + (errors[0] if errors else proc.stderr[-800:] or "not JSON"))
    return out


def num(p) -> list[float] | None:
    if not isinstance(p, (list, tuple)) or len(p) != 2:
        return None
    try:
        x, y = float(p[0]), float(p[1])
    except (TypeError, ValueError):
        return None
    return [x, y] if -50 <= x <= 1050 and -50 <= y <= 1050 else None


def find_boxes(images: dict[int, Image.Image], obj: str, tmp: Path) -> dict[int, list[float]]:
    schema = {
        "type": "object",
        "properties": {"box": {"type": "array", "items": {"type": "integer"}, "minItems": 4, "maxItems": 4}},
        "required": ["box"],
    }
    prompt = (
        f"Find this object in the image: {obj}. Give the bounding box of its body only (no cable) as "
        '[x1, y1, x2, y2] in coordinates normalized to 0-1000. Output only JSON like {"box": [100, 200, 300, 400]}.'
    )
    jobs, ids = [], list(images)
    for i in ids:
        im = images[i].copy()
        im.thumbnail((1280, 1280), Image.LANCZOS)
        im.save(tmp / f"all_{i}.jpg", quality=90)
        jobs.append({"image": str(tmp / f"all_{i}.jpg"), "prompt": prompt, "schema": schema})
    boxes = {}
    for i, a in zip(ids, ask(jobs, tmp)):
        b = (a or {}).get("box")
        p, q = (num(b[:2]), num(b[2:])) if isinstance(b, list) and len(b) == 4 else (None, None)
        if p and q and q[0] - p[0] > 20 and q[1] - p[1] > 20:
            w, h = images[i].size
            boxes[i] = [p[0] * w / 1000, p[1] * h / 1000, q[0] * w / 1000, q[1] * h / 1000]
    return boxes


def crop(im: Image.Image, box: list[float], margin: float, path: Path) -> list[float]:
    m = margin * max(box[2] - box[0], box[3] - box[1])
    b = [max(0, int(box[0] - m)), max(0, int(box[1] - m)), min(im.width, int(box[2] + m)), min(im.height, int(box[3] + m))]
    out = im.crop(b)
    k = 1152 / max(out.size)
    out = out.resize((round(out.width * k), round(out.height * k)), Image.LANCZOS)
    if np.asarray(out.convert("L")).mean() < 130:  # 黒い製品は暗部を持ち上げないと稜線が見えない
        out = out.point([round(255 * (v / 255) ** 0.6) for v in range(256)] * 3)
    out.save(path, quality=92)
    return b


def to_pixels(p, box: list[float]) -> list[float] | None:
    q = num(p)
    return None if q is None else [box[0] + q[0] * (box[2] - box[0]) / 1000, box[1] + q[1] * (box[3] - box[1]) / 1000]


def quad_to_pixels(v, box: list[float]) -> list | None:
    q = [to_pixels(p, box) for p in v] if isinstance(v, list) and len(v) == 4 else [None]
    return None if None in q else q


def ask_images(images: dict[int, Image.Image], obj: str, prompt: str, schema: dict, read: Callable, tmp: Path, again: bool, whole: bool = False) -> tuple[dict, dict]:
    """画像ごとに、切り抜き方を変えて同じことを聞く。

    答えは質問・画像・切り抜き方ごとに保存し、同じ質問で作り直すときや途中で止まったときに聞き直さない。

    Args:
        read: (LLM の答え, 切り抜いた範囲) → 画素座標の答え。使えなければ None。
        whole: 物の周りを切り抜かず、画像全体を見せる（物のまわりに写っているものを聞くとき）。

    Returns:
        ({画像: 答えのリスト}, {使えなかった画像: 理由})。
    """

    def cached(kind: str, i: int, text: str) -> Path:
        im = images[i]
        key = hashlib.sha1(f"{kind}|{obj}|{text}|{im.size}|".encode() + im.resize((64, 64)).tobytes()).hexdigest()[:16]
        return tmp / f"answer_{kind}_{key}.json"

    def load(path: Path):
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() and not again else None

    if whole:
        boxes = {i: [0, 0, *im.size] for i, im in images.items()}
    else:
        boxes = {i: b for i in images if (b := load(cached("box", i, ""))) is not None}
        for i, b in find_boxes({i: im for i, im in images.items() if i not in boxes}, obj, tmp).items():
            boxes[i] = b
            cached("box", i, "").write_text(json.dumps(b), encoding="utf-8")
    failed = {i: "the object was not found" for i in images if i not in boxes}
    got: dict[int, list] = {}
    # 1 回の実行が長くなりすぎても、終わった分から保存されて次に続きから始められるよう、回ごとに分けて聞く。
    for m, margin in enumerate(MARGINS):
        todo = []
        for i in sorted(boxes):
            name = tmp / f"crop_{i}_{m}.jpg"
            box = crop(images[i], boxes[i], -margin / 10 if whole else margin, name)
            answer = load(cached(f"q{m}", i, prompt))
            if answer is None:
                todo.append((i, name, box))
            elif (p := read(answer, box)) is not None:
                got.setdefault(i, []).append(p)
        answers = ask([{"image": str(n), "prompt": prompt, "schema": schema} for _, n, _ in todo], tmp)
        for (i, _, box), a in zip(todo, answers):
            if a is None:
                continue
            cached(f"q{m}", i, prompt).write_text(json.dumps(a), encoding="utf-8")
            if (p := read(a, box)) is not None:
                got.setdefault(i, []).append(p)
    failed.update({i: "the LLM could not give the points" for i in boxes if i not in got})
    return got, failed


def agree(samples: list[dict[str, np.ndarray]], size: float) -> dict[str, np.ndarray]:
    """名前ごとに、2 回以上一致した答えの平均を返す（一致しない点は返さない）。"""
    out: dict[str, np.ndarray] = {}
    for name in sorted({n for p in samples for n in p}):
        q = np.array([p[name] for p in samples if name in p], float)
        near = np.linalg.norm(q[:, None] - q[None], axis=2) <= AGREE_LIMIT / 100 * size
        best = near[int(near.sum(1).argmax())]
        if best.sum() >= max(2, 0.3 * len(samples)):
            out[name] = q[best].mean(0)
    return out


def named(text: str, option: str) -> tuple[str, str]:
    """`名前: 説明` を分ける。"""
    name, sep, desc = text.partition(":")
    if not sep or not name.strip() or not desc.strip():
        raise ValueError(f'{option} must be "name: description": {text!r}')
    return name.strip(), desc.strip()


def finish(result: dict, files: list[Path]) -> dict:
    memory: dict[str, str] = {}
    for p in files:
        memory.update(register(p))
    return {**result, "path_memory": memory} if memory else result


def main(run: Callable[[argparse.Namespace], dict], parser: argparse.ArgumentParser) -> int:
    args = parser.parse_args()
    try:
        print(json.dumps(run(args), ensure_ascii=False))
        return 0
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
    except Exception as e:  # noqa: BLE001 - 原因が分かるように traceback ごと返す
        print(f"Error: {e}\n{traceback.format_exc()}", file=sys.stderr)
    return 1
