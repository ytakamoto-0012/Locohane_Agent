"""3d-model-create スキル（画像から作る部分）: 架空の立体の輪郭からカメラを直し、メッシュと CAD を作り、書き出せることを確かめる（LLM も画像用のモデルも使わない）。"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from dataclasses import replace
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image

_SKILLS = Path(__file__).resolve().parent.parent / "skills"
_DIRS = [str(_SKILLS / _name / "scripts") for _name in ("3d-model-create", "image-measure")]
_before = {n: sys.modules.pop(n) for n in ("_common",) if n in sys.modules}
_path = list(sys.path)
sys.path[:0] = _DIRS

import _as_cad  # noqa: E402
import _choice  # noqa: E402
import _common  # noqa: E402
import _cutout  # noqa: E402
import _fit  # noqa: E402
import _output  # noqa: E402
import _patches  # noqa: E402
import _silhouette  # noqa: E402
import _solid  # noqa: E402
import create_from_images  # noqa: E402
import create_shape_cad  # noqa: E402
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
    assert max(_output.compare(rig, wide, t, color)[0]) > create_from_images.IMAGE_LIMIT  # 形が違えば不合格になる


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
    return create_from_images.parser().parse_args(list(given))


def test_rescale_keeps_shape_color_and_check(made, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("AGENT_USER_NUMBERS", "50")
    _, v, t = made
    src, out = tmp_path / "a.stl", tmp_path / "b.stl"
    _output.write_stl(src, v, t, np.tile([255.0, 0, 0], (len(t), 1)))
    create_from_images.write_check(src, {"result": "pass", "gap_percent": 0.5})
    r = create_from_images.run(_args(str(src), "--long-mm", "50", "--output", str(out)))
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
    assert "warnings" not in create_from_images.run(_args(str(src), "--long-mm", "80", "--output", str(tmp_path / "b.stl")))  # 8 cm
    assert "never wrote" in create_from_images.run(_args(str(src), "--long-mm", "75", "--output", str(tmp_path / "c.stl")))["warnings"][0]


def test_sizes_that_do_not_fit_each_other() -> None:
    k, warnings = create_from_images.scale_for(np.array([2.0, 1.0, 1.0]), {"long_mm": 80.0, "height_mm": 41.0})
    assert not warnings and abs(k - 40.5) < 0.1
    assert create_from_images.scale_for(np.array([2.0, 1.0, 1.0]), {"long_mm": 80.0, "height_mm": 60.0})[1]


def test_boxes_are_asked_three_ways_retried_and_saved(tmp_path: Path, monkeypatch) -> None:
    """物の全体・説明どおりの物・拡大の 3 通りで聞く。壊れた答えは聞き直し、別の形（bbox_2d）の答えも使い、2 度目の実行では聞かない。"""
    answers = [None, {"box": [250, 250, 750, 750]}, {"bbox_2d": [250, 250, 750, 740]}, {"box": [250, 250, 750, 750]}]
    calls = []

    def ask(jobs, tmp):
        calls.append(len(jobs))
        return [answers[len(calls) - 1]]

    monkeypatch.setattr(_common, "ask", ask)
    images = {1: Image.new("RGB", (1000, 800), (90, 60, 30))}
    got = create_from_images.boxes_of(images, "cup", tmp_path, False)
    assert calls == [1, 1, 1, 1] and len(got[1]) == 2
    assert got[1][0] == pytest.approx([250, 200, 750, 596], abs=12)  # 拡大した答え。元の画素に直してある
    assert create_from_images.boxes_of(images, "cup", tmp_path, False) == got and len(calls) == 4
    assert not list(tmp_path.glob("run_*"))


def test_a_description_of_only_a_part_does_not_decide_the_box(tmp_path: Path, monkeypatch) -> None:
    """2 色の物を 1 色で説明すると、説明どおりの物を探した答えは一部だけになる。ほかの 2 つと合わないので、後ろに回す。"""
    answers = iter([{"box": [100, 100, 900, 900]}, {"box": [500, 100, 900, 900]}, {"box": [125, 125, 875, 875]}])
    monkeypatch.setattr(_common, "ask", lambda jobs, tmp: [next(answers)])
    got = create_from_images.boxes_of({1: Image.new("RGB", (1000, 1000))}, "orange plate", tmp_path, False)
    assert got[1][-1] == [500, 100, 900, 900] and got[1][0][0] < 150


def test_an_object_not_found_by_its_description_is_still_used(tmp_path: Path, monkeypatch) -> None:
    def ask(jobs, tmp):
        return [None if j["prompt"].startswith("Find this object") else {"box": [200, 200, 800, 800]} for j in jobs]

    monkeypatch.setattr(_common, "ask", ask)
    assert list(create_from_images.boxes_of({1: Image.new("RGB", (900, 900))}, "plate with letters", tmp_path, False)) == [1]


def test_missing_models_tell_what_to_do(tmp_path: Path, monkeypatch) -> None:
    import importlib

    monkeypatch.syspath_prepend(_DIRS[0])
    predict = importlib.import_module("_predict")
    monkeypatch.setattr(predict, "MODEL", tmp_path)
    with pytest.raises(ValueError, match="download_vision_models.py"):
        create_from_images.check_models()


def test_a_desk_that_is_too_high_does_not_cut_the_object() -> None:
    rig = _rig()
    good = np.ptp(_solid.mesh(_solid.carve(rig, 60))[0], 0)
    high = replace(rig, t=[t + r @ [0, 0, 0.3] for r, t in zip(rig.r, rig.t)], center=rig.center - [0, 0, 0.3])  # 机を 0.3 高く推定した状態
    np.testing.assert_allclose(np.ptp(_solid.mesh(_solid.carve(high, 60))[0], 0), good, atol=0.1)


def _bottle_rig() -> _fit.Rig:
    """寝かせた、首の細い丸いびん。軸は少し斜め。"""
    x = np.linspace(-1, 1, 200)
    radius = np.where(x < 0.3, 0.3, 0.12)
    turn = np.linspace(0, 2 * np.pi, 90)
    p = np.concatenate([np.c_[np.full(90, a), b * k * np.cos(turn), b * k * np.sin(turn)] for a, b in zip(x, radius) for k in (1, 0.7, 0.4, 0.05)])
    c, s = np.cos(0.05), np.sin(0.05)
    p = p @ np.array([[c, 0, s], [0, 1, 0], [-s, 0, c]]) + [0, 0, 0.4]
    rig = _rig()
    masks = []
    for r, t in zip(rig.r, rig.t):
        q = p @ r.T + t
        m = np.zeros((_SIDE, _SIDE), np.uint8)
        for u, v in (q[:, :2] / q[:, 2:] * _F + _SIDE / 2).astype(int):
            m[v - 1 : v + 2, u - 1 : u + 2] = 1
        masks.append(cv2.drawContours(m, cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)[0], -1, 1, -1))  # 点のすき間を埋める
    return replace(rig, masks=masks)


def test_cad_of_a_round_thing_is_one_turned_solid(tmp_path) -> None:
    import cadquery as cq

    rig = _bottle_rig()
    v, t = _solid.mesh(_solid.carve(rig, 80))
    straight, place = _output.lay_straight(v, rig)
    out = tmp_path / "a.step"
    size, gaps, _, _, how = create_from_images.make_cad(rig, straight * 40, t, place, 40.0, out)
    assert np.mean(gaps) < create_from_images.MEAN_LIMIT and "turned" in how
    solid = cq.importers.importStep(str(out))
    assert len(solid.solids().vals()) == 1 and solid.val().isValid()
    assert not [f for f in solid.faces().vals() if f.geomType() == "BSPLINE"]  # 平面・円筒・円すいだけでできている
    np.testing.assert_allclose(size, np.ptp(straight, 0) * 40, rtol=0.08)
    r = create_from_images.run(_args(str(out), "--long-mm", "50", "--output", str(tmp_path / "b.step")))  # 大きさだけを変える
    assert r["size_mm"]["long"] == 50 and abs(cq.importers.importStep(r["output_path"]).val().BoundingBox().xlen - 50) < 0.5
    with pytest.raises(ValueError, match="same as the given file"):
        create_from_images.run(_args(str(out), "--long-mm", "50", "--output", str(tmp_path / "b.stl")))


def test_cad_of_a_free_shape_is_smooth_faces_without_gaps(made, tmp_path) -> None:
    import cadquery as cq

    rig, v, t = made
    straight, place = _output.lay_straight(v, rig)
    out = tmp_path / "a.step"
    size, gaps, _, parts, how = create_from_images.make_cad(rig, straight * 40, t, place, 40.0, out)
    assert "smooth faces" in how and not create_from_images.off_limits(gaps) and max(parts) < create_from_images.PART_LIMIT
    np.testing.assert_allclose(size, np.ptp(straight, 0) * 40, rtol=0.03)
    solid = cq.importers.importStep(str(out))
    assert len(solid.solids().vals()) == 1 and solid.val().isValid()
    assert solid.val().Volume() == pytest.approx(_solid.volume(straight * 40, t), rel=0.03)


def _box_mesh(size, step: float) -> tuple[np.ndarray, np.ndarray]:
    import trimesh

    a = trimesh.creation.box(size)
    a = trimesh.Trimesh(*trimesh.remesh.subdivide_to_size(a.vertices, a.faces, step))
    a.merge_vertices()
    return np.array(a.vertices), np.array(a.faces)


def test_patches_end_where_the_curvature_changes() -> None:
    """箱は、角を境界にして 6 枚に分かれ、平らな面は途中で割れない。"""
    v, t = _patches.remesh(*_box_mesh((4, 3, 2), 0.3), cells=60)
    m = _patches.Mesh(_patches.calm(v, t), t)
    lab = _patches.segment(m)
    share = np.sort(np.bincount(lab, m.area) / m.area.sum())[::-1]
    np.testing.assert_allclose(share[:6], np.array([12, 12, 8, 8, 6, 6]) / 52, atol=0.03)
    assert len(share) == 6
    assert (abs(m.normal).max(1) > 0.95).mean() > 0.85


def test_a_thing_with_a_hole_becomes_one_closed_solid() -> None:
    import trimesh

    a = trimesh.creation.torus(3, 1, 48, 32)
    solid, count = _patches.solid(np.array(a.vertices), np.array(a.faces))
    assert solid.isValid() and count > 6
    assert solid.Volume() == pytest.approx(a.volume, rel=0.02)


def test_a_box_shaped_object_is_sent_to_measuring(tmp_path, monkeypatch) -> None:
    images = {i: Image.new("RGB", (400, 300)) for i in range(1, 6)}
    boxes = {i: [[50.0, 50.0, 350.0, 250.0]] for i in images}
    for said, want in ((["box", "other", "box"], True), (["other", None, "box"], False)):
        monkeypatch.setattr(_common, "ask", lambda jobs, tmp, said=said: [{"shape": a} if a else None for a in said])
        assert create_from_images.is_box(images, boxes, "card reader", tmp_path) is want
    assert not list(tmp_path.iterdir())


def test_a_box_is_made_from_its_outline_only_after_a_poor_measurement(tmp_path) -> None:
    f = tmp_path / "m.json"
    assert not create_from_images.measured_poorly(None)
    _common.write_measurement({"match": "poor"}, f)
    assert create_from_images.measured_poorly(str(f))
    _common.write_measurement({"match": "good"}, f)
    with pytest.raises(ValueError, match="create_cad.py"):
        create_from_images.measured_poorly(str(f))
    f.write_text('{"match": "poor"}', encoding="utf-8")  # 手で書いたもの
    with pytest.raises(ValueError, match="as measure_box.py wrote it"):
        create_from_images.measured_poorly(str(f))


def test_photos_to_step_is_refused_at_once(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("AGENT_USER_TEXT", "CADで")
    args = _args("1.jpg", "2.jpg", "3.jpg", "4.jpg", "--object", "card reader", "--output", str(tmp_path / "a.step"))
    with pytest.raises(ValueError, match="only meshes.*measure_box.py.*create_cad.py"):
        create_from_images.run(args)
    with pytest.raises(ValueError, match="must end with .step"):
        create_from_images.run(create_shape_cad.parser().parse_args(["1.jpg", "--object", "cup", "--output", str(tmp_path / "a.stl")]), cad=True)


@pytest.mark.parametrize(
    ("said", "want"),
    [
        ("この写真の3Dモデルを作って", None),
        ("この写真の3Dモデルを作って\n1でいいですよ", None),
        ("CADで作るかメッシュで作るか、先に確認して", None),
        ("モデルを作って\nメッシュ（STL、おすすめ）：写真どおりの形と色", "mesh"),
        ("モデルを作って\nCAD (STEP): opens in CAD software and can be edited there. No colors\n190mm", "cad"),
        ("メッシュで\nやっぱりCADにして\n赤くしないで", "cad"),
        ("CADで作って、STLでも保存して", "cad"),
        ("STLをください", "mesh"),
        ("what is the next step?", None),
        ("お任せします", "any"),
        ("モデルを作って\n- メッシュ (STL): 写真の形どおり。閲覧用 (おすすめ): Stl\n- CAD (STEP): CADソフトで編集可能。色なし: \n全長80mm", "mesh"),
        ("モデルを作って\n- CADとメッシュのどちら？: メッシュ", "mesh"),
        ("メッシュで\nこれ、こんどはcad化して。", "cad"),
        ("両方作って、比較モードで表示しよう\n幅25mm", "any"),
    ],
)
def test_what_the_user_chose(said, want) -> None:
    assert _choice.chosen(said) == want


def test_nothing_is_made_before_the_user_has_chosen(tmp_path, monkeypatch) -> None:
    args = _args("a.jpg", "--object", "cup", "--output", str(tmp_path / "a.stl"))
    monkeypatch.setenv("AGENT_USER_TEXT", "3Dモデルを作って")
    with pytest.raises(ValueError, match="ask_user_choice"):
        create_from_images.run(args)
    monkeypatch.setenv("AGENT_USER_TEXT", "3Dモデルを作って\nCAD（STEP）")
    with pytest.raises(ValueError, match="the user chose CAD"):
        create_from_images.run(args)


def test_pinholes_are_filled_but_real_holes_stay() -> None:
    m = np.zeros((300, 300), np.uint8)
    m[50:250, 50:250] = 1
    real = m.copy()
    real[100:140, 100:140] = 0
    holes = real.copy()
    holes[200, 60:240:4] = 0
    np.testing.assert_array_equal(_cutout.fill(holes), real)


def test_a_missing_corner_shows_although_the_mean_is_small(made) -> None:
    rig, v, t = made
    whole = _solid.off_by(rig, v, t)
    dented = v.copy()
    near = (v[:, 0] < -0.6) & (v[:, 1] < 0)  # 端の一部だけをへこませる
    dented[near, 0] = -0.6
    assert whole.max() < create_from_images.PART_TELL < _solid.off_by(rig, dented, t).max()


def test_depth_that_eats_the_outline_is_not_used(made, monkeypatch) -> None:
    rig = replace(made[0])
    monkeypatch.setattr(_solid._depth, "align", lambda *a: ([], [], 0.0))
    tried = []

    def eat(rig, f, depths, trust, doubtful):
        tried.append(doubtful)
        value = f.value.copy()
        value[: value.shape[0] // 4] = -f.step
        return _solid.Field(value, f.low, f.step)

    monkeypatch.setattr(_solid, "hollow", eat)
    v, _ = _solid.build(rig, 80)
    assert len(tried) == 2 and not rig.dents
    np.testing.assert_allclose(np.ptp(v, 0), np.ptp(made[1], 0), atol=1e-6)


def test_cad_with_broken_faces_is_refused(tmp_path: Path, monkeypatch) -> None:
    rig = _bottle_rig()
    v, t = _solid.mesh(_solid.carve(rig, 80))
    straight, place = _output.lay_straight(v, rig)
    good = _as_cad.triangles
    monkeypatch.setattr(_as_cad, "triangles", lambda *a: (lambda p, f: (p, f[:, ::-1]))(*good(*a)))  # 裏返った面
    monkeypatch.setattr(_patches, "solid", lambda v, t: (_as_cad.by_turning(rig, v, t, place, 1.0), 1))
    with pytest.raises(ValueError, match="nothing was made.*offer a mesh"):
        create_from_images.make_cad(rig, straight, t, place, 1.0, tmp_path / "a.step")


def test_a_mark_of_another_color_is_not_a_hole() -> None:
    """切り抜きが模様の所で欠けても、奥行きが縁から続いていればふさぐ。向こう側が見えている穴は残す。"""
    n, side = 100, 400
    y, x = np.mgrid[:n, :n] + 0.5
    depth = 5 + 0.01 * (x - n / 2)  # 斜めの面
    depth[60:75, 60:75] += 1.0  # こちらだけ、奥の机が見えている
    scene = _cutout.Scene(np.stack([x * depth, y * depth, depth], 2), 2.0, None, None, None)
    m = np.zeros((side, side), np.uint8)
    m[60:340, 60:340] = 1
    m[120:180, 120:180] = 0
    m[240:300, 240:300] = 0
    got = _cutout.close_false_holes(m, scene)
    assert got[120:180, 120:180].all() and not got[240:300, 240:300].any() and not got[:60].any()
