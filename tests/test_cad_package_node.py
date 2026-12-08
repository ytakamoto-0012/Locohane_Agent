"""ブラウザへ送るパッケージ（src/cad/viewer_package.py）を、フロントエンドの parseCadPackage（cadData.ts）で読み戻すテスト。

テストの本体は frontend/tests/cadPackage.test.ts（node:test）。縮めない版 1 と縮めた版 2（[cad_viewer] package_compression）の
両方を書き、Python の read_package と同じ内容に読めることを確かめる。Node 22.6 以降が無い環境では skip する。
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

from src.cad import viewer_package
from src.cad.viewer_package import read_package, write_package

ROOT = Path(__file__).resolve().parents[1]
TEST_FILE = ROOT / "frontend" / "tests" / "cadPackage.test.ts"


def _node() -> str | None:
    """Node（環境変数 NODE_DIR か PATH。tests/test_cad_panel_inspection.py と同じ探し方）。"""
    node_dir = os.environ.get("NODE_DIR")
    if node_dir:
        for name in ("node.exe", "node"):
            p = Path(node_dir) / name
            if p.is_file():
                return str(p)
    return shutil.which("node")


def _version(node: str) -> tuple[int, int]:
    out = subprocess.run([node, "--version"], capture_output=True, text=True, timeout=30).stdout
    m = re.match(r"v(\d+)\.(\d+)", out.strip())
    return (int(m.group(1)), int(m.group(2))) if m else (0, 0)


def _b64(arr: np.ndarray) -> str:
    return base64.b64encode(arr.tobytes()).decode("ascii")


def test_cad_package_node_suite(tmp_path, monkeypatch):
    node = _node()
    if not node:
        pytest.skip("node is not available (set NODE_DIR or add node to PATH)")
    if _version(node) < (22, 6):
        pytest.skip("node 22.6 or later is needed to run .ts files")
    monkeypatch.setattr(viewer_package, "JSON_CHUNK_ITEMS", 7)
    monkeypatch.setattr(viewer_package, "COMPRESS_MIN_BYTES", 256)
    data = {
        "format": "locohane-cad-viewer/1",
        "source": {"kind": "file", "format": "STL", "path": "C:/data/a.stl"},
        "mesh": {
            "positions": _b64(np.arange(3000, dtype="<f4")),
            "indices": _b64(np.arange(30, dtype="<u4")),
            "colors": None,
            "faceRanges": [[0, 10]],
        },
        "edges": {"positions": _b64(np.zeros(6, dtype="<f4")), "ranges": [[0, 1]]},
        "vertices": {"positions": ""},
        "faces": [{"id": i, "kind": "face", "name": "面", "center": [i * 0.5, -1.25, 3.0]} for i in range(40)],
        "edgeList": [{"id": 0, "kind": "edge"}],
        "vertexList": [],
        "comparisons": [{"mesh": {"positions": _b64(np.ones(900, dtype="<f4"))}, "faces": [{"id": 0}], "deviation": {"values": _b64(np.zeros(300, dtype="<f4"))}}],
        "stats": {"faces": 40},
    }
    write_package(data, tmp_path / "plain.lcvd")
    write_package(data, tmp_path / "compressed.lcvd", compress=True)
    expected = read_package(tmp_path / "plain.lcvd")
    assert read_package(tmp_path / "compressed.lcvd") == expected
    (tmp_path / "expected.json").write_text(json.dumps(expected, ensure_ascii=False), encoding="utf-8")
    proc = subprocess.run(
        [node, "--test", str(TEST_FILE)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=str(ROOT),
        timeout=600,
        env={**os.environ, "CAD_PACKAGE_DIR": str(tmp_path)},
    )
    assert proc.returncode == 0, proc.stdout[-4000:] + proc.stderr[-2000:]
    # 環境変数を渡せずに skip したテストが無いこと（4 件とも通る）。
    assert re.search(r"pass 4\b", proc.stdout) and not re.search(r"skipped [1-9]", proc.stdout), proc.stdout[-2000:]
