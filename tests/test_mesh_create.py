"""mesh-create スキル: 架空の立体の輪郭からカメラを直し、メッシュを作り、書き出せることを確かめる（LLM も画像用のモデルも使わない）。"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image

_SKILLS = Path(__file__).resolve().parent.parent / "skills"
_DIRS = [str(_SKILLS / _name / "scripts") for _name in ("mesh-create", "image-measure")]
_before = {n: sys.modules.pop(n) for n in ("_common",) if n in sys.modules}
_path = list(sys.path)
sys.path[:0] = _DIRS

import _common  # noqa: E402
import _fit  # noqa: E402
import _output  # noqa: E402
import _silhouette  # noqa: E402
import _solid  # noqa: E402
import create_mesh  # noqa: E402
from _predict import View  # noqa: E402

sys.path[:] = _path
del sys.modules["_common"]
sys.modules.update(_before)

_SIDE, _F = 400, 700.0


@pytest.fixture(autouse=True)
def _own_common(monkeypatch):
    """スクリプトは実行中に _common を読み込むので、テストの間だけこのスキルのものを見せる。"""
    monkeypatch.setitem(sys.modules, "_common", _common)


def _inside(p: np.ndarray) -> np.ndarray:
    """L 字の立体（左右も前後も対称でないので、鏡像になれば分かる）。底は z = 0。"""
    x, y, z = p.T
    low = (abs(x) < 1.0) & (abs(y) < 0.5) & (z > 0) & (z < 0.4)
    return low | ((x > 0.4) & (x < 1.0) & (y > -0.5) & (y < 0.0) & (z > 0) & (z < 1.0))


def _rig() -> _fit.Rig:
    g = np.stack(np.meshgrid(*(np.arange(-1.1, 1.1, 0.02),) * 2, np.arange(0.01, 1.05, 0.02), indexing="ij"), -1).reshape(-1, 3)
    solid = g[_inside(g)]
    views, rs, ts, masks, depths = [], [], [], [], []
    for i, turn in enumerate(np.radians([0, 50, 110, 270, 160, 215, 320]), 1):
        high = np.radians((55, 3, 35)[i % 3])
        eye = 6 * np.array([np.cos(turn) * np.cos(high), np.sin(turn) * np.cos(high), np.sin(high)]) + [0, 0, 0.3]
        z = np.array([0, 0, 0.3]) - eye
        z /= np.linalg.norm(z)
        x = np.cross(z, [0, 0, 1.0])
        x /= np.linalg.norm(x)
        r = np.stack([x, np.cross(z, x), z])
        t = -r @ eye
        q = solid @ r.T + t
        m = np.zeros((_SIDE, _SIDE), np.uint8)
        for u, v in (q[:, :2] / q[:, 2:] * _F + _SIDE / 2).astype(int):
            m[v - 1 : v + 2, u - 1 : u + 2] = 1
        image = np.zeros((_SIDE, _SIDE, 3), np.uint8)
        image[..., 0] = 200
        views.append(View(i, image, _F, np.eye(3), np.zeros(4), np.eye(3), (_SIDE, _SIDE)))
        rs.append(r)
        ts.append(t)
        masks.append(m)
        depths.append(np.full((100, 100), 6.0, np.float32))
    return _fit.Rig(views, rs, ts, masks, depths, np.array([0, 0, 0.4]), 1.5, np.zeros(7), {}, True)


@pytest.fixture(scope="module")
def made():
    rig = _rig()
    return rig, *_solid.mesh(_solid.carve(rig, 80))


def test_mesh_from_outlines_is_closed_and_has_the_right_shape(made) -> None:
    rig, v, t = made
    assert _output.closed(t)
    np.testing.assert_allclose(np.ptp(v, 0), [2.0, 1.0, 1.0], atol=0.17)  # 格子が粗いテストなので、少し大きめになる
    assert abs(v[:, 2].min()) < 0.03
    top = v[v[:, 2] > 0.8]
    assert top[:, 0].mean() > 0.4 and top[:, 1].mean() < -0.1  # 高い所は x が正・y が負の側（鏡像でない）
    a, b, c = (v[t[:, i]] for i in range(3))
    assert (np.cross(a, b) * c).sum() > 0  # 面が外を向いている


def test_refine_moves_a_wrong_camera_back() -> None:
    rig = _rig()
    lines = [_silhouette.Outline(m, (0, 0), 1.0, m.shape, _F) for m in rig.masks]
    good = np.array([np.r_[cv2.Rodrigues(r)[0][:, 0], t + r @ rig.center] for r, t in zip(rig.r, rig.t)])
    bad = good.copy()
    bad[2, 3:] *= 1.15
    bad[2, 3] += 0.1
    before = -_silhouette.Misfit(bad, lines, rig.radius).value().mean(1)
    first, _ = _silhouette.settle(bad, lines, rig.radius)
    after, off = _silhouette.refine(first, lines, rig.radius)
    assert off.max() < 0.005 < before.max()
    assert abs(after[2, 5] / after[0, 5] - 1) < 0.05


def test_paint_and_compare(made) -> None:
    rig, v, t = made
    color, blind = _output.paint(rig, v, t)
    assert color[:, 0].mean() > 150 and color[:, 1:].max() < 1
    assert 0.1 < blind < 0.5  # 底は見えない
    gaps, pictures = _output.compare(rig, v, t, color)
    assert max(gaps) < 1.5 and len(pictures) == 7
    wide = v * [1.3, 1, 1]
    assert max(_output.compare(rig, wide, t, color)[0]) > create_mesh.IMAGE_LIMIT  # 形が違えば不合格になる


def test_simplify_keeps_the_solid_closed(made) -> None:
    _, v, t = made
    v2, t2 = _output.simplify(v, t, len(t) // 4)
    assert len(t2) < 0.3 * len(t) and _output.closed(t2)
    np.testing.assert_allclose(np.ptp(v2, 0), np.ptp(v, 0), atol=0.03)


def test_lay_straight_puts_the_long_side_on_x(made) -> None:
    rig, v, _ = made
    a = np.radians(35)
    turned = v @ np.array([[np.cos(a), np.sin(a), 0], [-np.sin(a), np.cos(a), 0], [0, 0, 1]]) + [3, 4, 5]
    out, _ = _output.lay_straight(turned, rig)
    np.testing.assert_allclose(np.ptp(out, 0), [2.0, 1.0, 1.0], atol=0.17)
    np.testing.assert_allclose([out[:, 2].min(), out[:, 0].min() + out[:, 0].max()], 0, atol=0.02)


def _args(*given: str) -> argparse.Namespace:
    return create_mesh.parser().parse_args(list(given))


def test_rescale_keeps_shape_color_and_check(made, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("AGENT_USER_NUMBERS", "50")
    _, v, t = made
    src, out = tmp_path / "a.stl", tmp_path / "b.stl"
    _output.write_stl(src, v, t, np.tile([255.0, 0, 0], (len(t), 1)))
    create_mesh.write_check(src, {"result": "pass", "gap_percent": 0.5})
    r = create_mesh.run(_args(str(src), "--long-mm", "50", "--output", str(out)))
    assert r["size_mm"]["long"] == 50 and r["image_check"]["result"] == "pass" and "warnings" not in r
    tri, color = _output.read_stl(out)
    assert abs(np.ptp(tri.reshape(-1, 3), 0)[0] - 50) < 0.01 and (color == 0x8000 | 31 << 10).all()
    saved = json.loads((tmp_path / "b_check.json").read_text(encoding="utf-8"))
    assert saved["model_sha256"] == hashlib.sha256(out.read_bytes()).hexdigest()


def test_size_the_user_never_wrote_is_reported(made, tmp_path: Path, monkeypatch) -> None:
    _, v, t = made
    src = tmp_path / "a.stl"
    _output.write_stl(src, v, t, np.zeros((len(t), 3)))
    monkeypatch.setenv("AGENT_USER_NUMBERS", "8")
    assert "warnings" not in create_mesh.run(_args(str(src), "--long-mm", "80", "--output", str(tmp_path / "b.stl")))  # 8 cm
    assert "never wrote" in create_mesh.run(_args(str(src), "--long-mm", "75", "--output", str(tmp_path / "c.stl")))["warnings"][0]


def test_sizes_that_do_not_fit_each_other() -> None:
    k, warnings = create_mesh.scale_for(np.array([2.0, 1.0, 1.0]), {"long_mm": 80.0, "height_mm": 41.0})
    assert not warnings and abs(k - 40.5) < 0.1
    assert create_mesh.scale_for(np.array([2.0, 1.0, 1.0]), {"long_mm": 80.0, "height_mm": 60.0})[1]


def test_boxes_are_asked_twice_retried_and_saved(tmp_path: Path, monkeypatch) -> None:
    """全体と拡大で 2 回聞く。壊れた答えは聞き直し、別の形（bbox_2d）の答えも使い、2 度目の実行では聞かない。"""
    calls = []

    def ask(jobs, tmp):
        calls.append(len(jobs))
        if len(calls) == 1:
            return [None]
        return [{"box": [250, 250, 750, 750]} if len(calls) == 2 else {"bbox_2d": [100, 100, 900, 900]}]

    monkeypatch.setattr(_common, "ask", ask)
    images = {1: Image.new("RGB", (1000, 800), (90, 60, 30))}
    got = create_mesh.boxes_of(images, "cup", tmp_path, False)
    assert calls == [1, 1, 1] and got[1][1] == [250, 200, 750, 600]
    assert got[1][0] == pytest.approx([100, 80, 900, 720], abs=2)
    assert create_mesh.boxes_of(images, "cup", tmp_path, False) == got and len(calls) == 3
    assert not list(tmp_path.glob("run_*"))


def test_missing_models_tell_what_to_do(tmp_path: Path, monkeypatch) -> None:
    import importlib

    monkeypatch.syspath_prepend(_DIRS[0])
    predict = importlib.import_module("_predict")
    monkeypatch.setattr(predict, "MODEL", tmp_path)
    with pytest.raises(ValueError, match="download_vision_models.py"):
        create_mesh.check_models()
