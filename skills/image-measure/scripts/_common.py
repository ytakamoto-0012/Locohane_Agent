"""image-measure の共通部分: 画像の読み込み、LLM への質問、答えの多数決、一時フォルダ、パスメモリー。"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import traceback
from collections.abc import Callable
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps

import _video

try:  # スマートフォンの写真（HEIC）も開けるようにする
    import pillow_heif

    pillow_heif.register_heif_opener()
except ImportError:
    pass

# 同じ画像を切り抜き方を変えて何回か聞き、2 回以上一致した点だけを使う。1 回の答えは数 % ずれるため。
MARGINS = (0.12, 0.25, 0.18, 0.30, 0.15, 0.21)
AGREE_LIMIT = 4.0  # 聞くたびの答えが一致したとみなす差（写っている物の大きさに対する %）
POINT = {"type": "array", "items": {"type": "integer"}, "minItems": 2, "maxItems": 2}
MAYBE_POINT = {"anyOf": [POINT, {"type": "null"}]}
QUAD = {"type": "array", "items": POINT, "minItems": 4, "maxItems": 4}
FOCAL = 0.75  # 焦点距離（画像の長辺に対する比）。EXIF に無いときの値（スマートフォンの標準カメラ）


MIN_SIZE = 300  # 物の写っている大きさ（長辺、px）の下限。同じ写真を縮めて測ると、220 も 320 も合わず、420 以上は合った。境目のものは試す
MAX_BLUR = 0.7  # ぼけの上限（blur() の値）。よく撮れた写真は 0.3〜0.5、低画質の動画は 0.8 以上
RETAKE = (
    "Ask the user for new images: the object as large as possible (at least half of the image), not blurred, bright, 5 to 8 photos from different "
    "directions. For a video: record it first with the camera app of the phone in 4K or 1080p, move slowly, and then attach that file. "
    "Recording from the attach button of the browser often gives a very small, low quality video"
)


class PoorImages(ValueError):
    """画像の質が足りず、聞き直しても測れない。"""


def seal(m: dict) -> str:
    """測定スクリプトが書いた結果であることの印。手で書いた・書き換えた JSON を、測定結果として使わせないため（create_cad.py・check_model.py が同じ計算で確かめる）。"""
    return hashlib.sha256(("image-measure:" + json.dumps({k: v for k, v in m.items() if k != "seal"}, sort_keys=True)).encode()).hexdigest()


def write_measurement(m: dict, out: Path) -> None:
    m = json.loads(json.dumps(m))
    out.write_text(json.dumps(m | {"seal": seal(m)}, ensure_ascii=False, indent=2), encoding="utf-8")


def blur(im: Image.Image) -> float:
    """ぼけの度合い（0=鮮明、1=ぼけ）。もう一度ぼかしても変わらないほど、元からぼけている（Crete の方法）。

    大きさをそろえてから比べるので、手ぶれだけでなく、小さく写った物を引き伸ばした粗さも表れる。
    """
    a = np.asarray(im.convert("L").resize((max(1, round(im.width * 640 / max(im.size))), max(1, round(im.height * 640 / max(im.size)))), Image.LANCZOS), np.float32)
    worst = 0.0
    for axis in (0, 1):
        soft = cv2.blur(a, (1, 9) if axis == 0 else (9, 1))
        d, e = np.abs(np.diff(a, axis=axis)), np.abs(np.diff(soft, axis=axis))
        worst = max(worst, 1 - float(np.maximum(0, d - e).sum()) / max(float(d.sum()), 1e-6))
    return worst


def too_poor(im: Image.Image, box: list[float]) -> str | None:
    """物がはっきり写っていなければ、その理由。"""
    size = max(box[2] - box[0], box[3] - box[1])
    if size < MIN_SIZE:
        return f"the object is only {size:.0f} pixels large (at least {MIN_SIZE} are needed)"
    if (b := blur(im.crop([int(v) for v in box]))) > MAX_BLUR:
        return f"too blurred ({b:.2f}, the limit is {MAX_BLUR})"
    return None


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


def open_image(path: Path) -> Image.Image:
    try:
        im = Image.open(path)
        im.load()
    except (OSError, SyntaxError, Image.DecompressionBombError) as e:
        raise ValueError(f"the image cannot be opened: {path} ({e})") from e
    return im


def upright(im: Image.Image) -> Image.Image:
    return ImageOps.exif_transpose(im).convert("RGB")


def focal_of(im: Image.Image) -> float | None:
    """EXIF から分かる焦点距離（長辺に対する比）。撮った後に切り抜かれた画像では使えないので、縦横比が撮影時と違えば None。"""
    try:
        exif = im.getexif().get_ifd(0x8769)
        f35 = float(exif.get(0xA405) or 0)  # FocalLengthIn35mmFilm
        shot = sorted(float(exif.get(tag) or 0) for tag in (0xA002, 0xA003))  # 撮影時の幅と高さ
    except Exception:  # noqa: BLE001 - 壊れた EXIF は無いものとして扱う
        return None
    if not f35 > 0 or (shot[0] > 0 and abs(shot[1] / shot[0] / (max(im.size) / min(im.size)) - 1) > 0.02):
        return None
    # 16:9 の写真は、4:3 の画面の上下を切り取ったもの。記録された値は切り取る前の対角線（長辺の 1.25 倍）に対するもの。
    across = 1.25 if max(im.size) / min(im.size) > 1.6 else float(np.hypot(*im.size)) / max(im.size)
    return f35 / 43.27 * across


def split_focal(focals: dict[int, float | None]) -> tuple[float | None, dict[int, float]]:
    """(全画像の焦点距離の中央値, 画像ごとの中央値との比の対数)。広角と標準などが混ざった写真を同時に扱うため。

    1 枚でも分からない画像があれば (None, {})。
    """
    if not focals or not all(focals.values()):
        return None, {}
    mid = float(np.median(list(focals.values())))
    return mid, {i: float(np.log(f / mid)) for i, f in focals.items()}


def load_images(given: list[str], at_least: int, out: Path) -> tuple[dict[int, Image.Image], dict[int, float | None], dict[int, Path]]:
    """画像（1 から番号を付ける）、EXIF から分かる焦点距離（長辺に対する比。無ければ None）、画像ファイル。

    動画は、出力ファイル out の隣のフォルダにコマを画像として取り出して使う。
    """
    paths, videos = [], 0
    for p in given:
        if _video.is_video(p):
            videos += 1  # 同じ名前の動画が 2 本あっても、コマを上書きしないように分ける
            paths += _video.extract(p, out.with_name(out.stem + "_frames" + (f"{videos}" if videos > 1 else "")), _video.COUNT if at_least > 1 else 1)[0]
        else:
            paths.append(Path(p))
    if missing := [str(p) for p in paths if not p.is_file()]:
        raise ValueError("image not found: " + ", ".join(missing))
    if len(paths) < at_least:
        raise ValueError(f"give at least {at_least} images taken from different directions, or a video that moves around the object")
    images, focal = {}, {}
    for i, p in enumerate(paths, 1):
        im = open_image(p)
        focal[i] = focal_of(im)
        images[i] = upright(im)
    return images, focal, dict(enumerate(paths, 1))


def ask(jobs: list[dict], tmp: Path) -> list[dict | None]:
    """まとめて聞き、JSON にできた答えを順に返す（できなかったものは None）。1 件も返事が無ければ、接続の問題として止める。"""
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
    errors, replied = [], False
    for line in proc.stdout.splitlines():
        try:
            r = json.loads(line)
            if "error" in r:
                errors.append(r["error"])
                replied |= "valid JSON" in r["error"] or "JSON Schema" in r["error"]  # 返事は来ている（JSON として壊れていただけ）ので、接続の問題ではない
                continue
            text, replied = r["text"], True
            out[r["i"]] = json.loads(text[text.index("{") : text.rindex("}") + 1])
        except (ValueError, KeyError, TypeError):
            continue
    if not replied:
        raise RuntimeError("the LLM gave no usable answer: " + (errors[0] if errors else proc.stderr[-800:] or "no output"))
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
        b = (a or {}).get("box") or (a or {}).get("bbox_2d")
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


def ask_images(images: dict[int, Image.Image], obj: str, prompt: str, schema: dict, read: Callable, tmp: Path, again: bool, whole: bool = False, rounds: int = len(MARGINS), boxes: dict[int, list[float]] | None = None, need_clear: int = 0) -> tuple[dict, dict]:
    """画像ごとに、切り抜き方を変えて同じことを聞く。

    答えは質問・画像・切り抜き方ごとに保存し、同じ質問で作り直すときや途中で止まったときに聞き直さない。

    Args:
        read: (LLM の答え, 切り抜いた範囲) → 画素座標の答え。使えなければ None。
        whole: 物の周りを切り抜かず、画像全体を見せる（物のまわりに写っているものを聞くとき）。
        rounds: 1 枚を聞く回数。
        boxes: 物の写っている範囲（画素）。分かっているときに渡すと、LLM に探させない。
        need_clear: 物がはっきり写っている画像が、これより少なければ PoorImages で止める（0 なら調べない）。

    Returns:
        ({画像: 答えのリスト}, {使えなかった画像: 理由})。
    """

    def cached(kind: str, i: int, text: str) -> Path:
        im = images[i]
        key = hashlib.sha1(f"{kind}|{obj}|{text}|{im.size}|".encode() + im.resize((64, 64)).tobytes()).hexdigest()[:16]
        return tmp / f"answer_{kind}_{key}.json"

    def load(path: Path):
        try:
            return json.loads(path.read_text(encoding="utf-8")) if path.is_file() and not again else None
        except ValueError:  # 壊れていたら聞き直す
            return None

    def save(path: Path, value) -> None:
        part = work / path.name  # 途中で止められても壊れたファイルを残さないよう、書き終えてから置き換える
        part.write_text(json.dumps(value), encoding="utf-8")
        os.replace(part, path)

    # 同じスレッドで同時に実行されても混ざらないよう、LLM に渡すファイルは実行ごとに別のフォルダに置く。
    work = Path(tempfile.mkdtemp(prefix="run_", dir=tmp))
    try:
        return _ask_images(images, obj, prompt, schema, read, work, whole, rounds, boxes, cached, load, save, need_clear)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _ask_images(images, obj, prompt, schema, read, work: Path, whole: bool, rounds: int, boxes: dict | None, cached: Callable, load: Callable, save: Callable, need_clear: int = 0) -> tuple[dict, dict]:
    if whole:
        boxes = {i: [0, 0, *im.size] for i, im in images.items()}
    elif boxes is None:
        boxes = {i: b for i in images if (b := load(cached("box", i, ""))) is not None}
        for _ in range(3):  # 1 度の答えの失敗で画像を捨てないよう、見つからなかった画像は聞き直す
            left = {i: im for i, im in images.items() if i not in boxes}
            if not left:
                break
            for i, b in find_boxes(left, obj, work).items():
                boxes[i] = b
                save(cached("box", i, ""), b)
    failed = {i: "the object was not found" for i in images if i not in boxes}
    if need_clear:  # 測れない画像に何分も聞き続けないよう、先に止める
        poor = {i: why for i, b in boxes.items() if (why := too_poor(images[i], b))}
        if poor and len(boxes) - len(poor) < need_clear:
            raise PoorImages(f"these images are not good enough to measure: {json.dumps({f'image {i}': w for i, w in poor.items()})}. Measuring again with the same images or the same video will not help. {RETAKE}")
        failed |= poor
        boxes = {i: b for i, b in boxes.items() if i not in poor}
    got: dict[int, list] = {}
    # 1 回の実行が長くなりすぎても、終わった分から保存されて次に続きから始められるよう、回ごとに分けて聞く。
    for m, margin in enumerate(MARGINS[:rounds]):
        todo = []
        for i in sorted(boxes):
            name = work / f"crop_{i}_{m}.jpg"
            box = crop(images[i], boxes[i], -margin / 10 if whole else margin, name)
            answer = load(cached(f"q{m}", i, prompt))
            if answer is None:
                todo.append((i, name, box))
            elif (p := read(answer, box)) is not None:
                got.setdefault(i, []).append(p)
        answers = ask([{"image": str(n), "prompt": prompt, "schema": schema} for _, n, _ in todo], work)
        for (i, _, box), a in zip(todo, answers):
            if a is None:
                continue
            save(cached(f"q{m}", i, prompt), a)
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
