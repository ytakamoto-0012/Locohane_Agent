"""動画から、測定に使うコマを選んで画像にする（extract_frames.py と、動画を渡された測定スクリプトが使う）。

カメラ（または物）の動いた量で区切り、区切りごとにいちばんぶれの少ないコマを選ぶ。
時間で等分すると、止めて撮っていた所の同じ向きのコマばかりになるため。
"""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

VIDEO = {".mp4", ".mov", ".m4v", ".avi", ".mkv", ".webm", ".wmv", ".mpg", ".mpeg", ".3gp", ".mts"}
COUNT = 8  # 取り出すコマの数の既定値
_CANDIDATES = 150  # 調べるコマの数の目安
_SMALL = 480  # 動きとぶれを調べるときの長辺


def is_video(path: str | Path) -> bool:
    return Path(path).suffix.lower() in VIDEO


def _open(path: Path) -> cv2.VideoCapture:
    if not path.is_file():
        raise ValueError(f"video not found: {path}")
    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        raise ValueError(f"the video cannot be opened: {path}. Ask the user to convert it to MP4 (H.264)")
    return cap


def _moved(before: np.ndarray, after: np.ndarray) -> float:
    """2 コマの間に動いた量（画像の長辺に対する比）。よく動いた側の点で見る（背景が止まっていて物だけ回る動画でも測れる）。"""
    p = cv2.goodFeaturesToTrack(before, 200, 0.01, 8)
    if p is None:
        return 0.0
    q, ok, _ = cv2.calcOpticalFlowPyrLK(before, after, p, None, winSize=(25, 25), maxLevel=4)
    good = ok.ravel() == 1
    if good.sum() < 10:  # 追えないほど大きく動いた、または場面が切り替わった
        return 0.1
    return float(np.percentile(np.linalg.norm((q - p).reshape(-1, 2)[good], axis=1), 80)) / max(before.shape)


def _scan(path: Path, start: float, end: float | None) -> tuple[list[tuple[int, float, float, float]], float]:
    """調べたコマの (番号, 秒, 鮮明さ, それまでに動いた量の合計) と、1 秒のコマ数。"""
    cap = _open(path)
    try:
        fps = cap.get(cv2.CAP_PROP_FPS)
        fps = fps if 1 <= fps <= 1000 else 30.0
        total = cap.get(cv2.CAP_PROP_FRAME_COUNT)
        last = min(total if total > 0 else np.inf, end * fps if end is not None else np.inf)
        first = int(start * fps)
        step = max(1, int((last - first) / _CANDIDATES)) if np.isfinite(last) else max(1, round(fps / 5))
        rows, before, way, n = [], None, 0.0, -1
        while n + 1 <= last and cap.grab():
            n += 1
            if n < first or (n - first) % step:
                continue
            ok, frame = cap.retrieve()
            if not ok:
                continue
            k = _SMALL / max(frame.shape[:2])
            gray = cv2.cvtColor(cv2.resize(frame, None, fx=k, fy=k, interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
            if before is not None:
                way += _moved(before, gray)
            rows.append((n, n / fps, float(cv2.Laplacian(gray, cv2.CV_64F).var()), way))
            before = gray
    finally:
        cap.release()
    return rows, fps


def choose(rows: list[tuple[int, float, float, float]], count: int) -> list[tuple[int, float]]:
    """動いた量で count 個に区切り、区切りごとにいちばん鮮明なコマを選ぶ。"""
    if len(rows) <= count:
        return [(n, t) for n, t, _, _ in rows]
    way = np.array([r[3] for r in rows])
    # ほとんど動かない所でも順番が決まるよう、時間もわずかに混ぜる。
    way = way / max(way[-1], 1e-9) + 0.05 * np.linspace(0, 1, len(rows))
    part = np.minimum((way / way[-1] * count).astype(int), count - 1)
    chosen = []
    for k in range(count):
        inside = np.flatnonzero(part == k)
        if len(inside):
            # 隣の区切りと同じ向きにならないよう、区切りの端は少し不利にする。
            middle = 1 - 0.3 * np.abs(way[inside] / way[-1] * count - k - 0.5) * 2
            best = inside[int(np.argmax([rows[i][2] * w for i, w in zip(inside, middle)]))]
            chosen.append((rows[best][0], rows[best][1]))
    return chosen


def extract(path: str | Path, folder: Path, count: int, start: float = 0.0, end: float | None = None) -> tuple[list[Path], list[float], float]:
    """コマを folder に保存する。(画像, 秒, 動いた量の合計)。"""
    path = Path(path)
    rows, _ = _scan(path, start, end)
    if not rows:
        raise ValueError(f"no frames could be read from the video: {path}")
    wanted = dict(choose(rows, count))
    folder.mkdir(parents=True, exist_ok=True)
    files, seconds, n = [], [], -1
    cap = _open(path)
    try:
        while len(files) < len(wanted) and cap.grab():
            n += 1
            if n not in wanted:
                continue
            ok, frame = cap.retrieve()
            if not ok:
                raise ValueError(f"frame {n} could not be read from the video: {path}")
            out = folder / f"{path.stem}_{len(files) + 1:02d}.jpg"
            Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)).save(out, quality=95)
            files.append(out)
            seconds.append(round(wanted[n], 1))
    finally:
        cap.release()
    return files, seconds, rows[-1][3]


def contact_sheet(files: list[Path], out: Path) -> None:
    columns = min(4, len(files))
    tiles = []
    for i, f in enumerate(files, 1):
        im = Image.open(f)
        im.thumbnail((480, 480))
        ImageDraw.Draw(im).text((8, 4), str(i), (255, 255, 0), ImageFont.load_default(36), stroke_width=3, stroke_fill=(0, 0, 0))
        tiles.append(im)
    w, h = max(t.width for t in tiles), max(t.height for t in tiles)
    sheet = Image.new("RGB", (w * columns, h * -(-len(tiles) // columns)))
    for i, t in enumerate(tiles):
        sheet.paste(t, (i % columns * w, i // columns * h))
    sheet.save(out)
