"""3 点ゲージ・砥石の計算（frontend/src/components/cad/panelInspection.ts）の回帰テストを Node で動かす。

テストの本体は frontend/tests/panelInspection.test.ts（node:test）。Node 22.6 以降（.ts の型を除いてそのまま動かす）が
無い環境では skip する。Node は環境変数 NODE_DIR（python_env.bat）か PATH から探す。
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TEST_FILE = ROOT / "frontend" / "tests" / "panelInspection.test.ts"


def _node() -> str | None:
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


def test_panel_inspection_node_suite():
    node = _node()
    if not node:
        pytest.skip("node is not available (set NODE_DIR or add node to PATH)")
    if _version(node) < (22, 6):
        pytest.skip("node 22.6 or later is needed to run .ts files")
    proc = subprocess.run(
        [node, "--test", str(TEST_FILE)], capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=str(ROOT), timeout=600
    )
    assert proc.returncode == 0, proc.stdout[-4000:] + proc.stderr[-2000:]
