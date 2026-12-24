"""CAD ファイルの変換（サブプロセス）の工程ごとの時間。開くのが遅いときに、どの工程が長いかをログで見られるようにする。

``mark(名前)`` は、前の mark（か start）からの時間をその工程に足す。変換は 1 プロセスで 1 回なので、モジュールに持つ。
"""

from __future__ import annotations

import time

# 標準出力に出す行の頭（src/tools/cad_viewer.py が読んでログに書く）。ファイル名・部品名は入れない。
TIMING_MARKER = "CAD_VIEWER_TIMES"

_seconds: dict[str, float] = {}
_last = time.perf_counter()


def start() -> None:
    global _last
    _seconds.clear()
    _last = time.perf_counter()


def mark(name: str) -> None:
    global _last
    now = time.perf_counter()
    _seconds[name] = _seconds.get(name, 0.0) + now - _last
    _last = now


def summary() -> str:
    """「read_file=1.2 transfer=3.4 …」（秒。0.05 秒未満の工程は省く）。"""
    return " ".join(f"{k}={v:.1f}" for k, v in _seconds.items() if v >= 0.05)
