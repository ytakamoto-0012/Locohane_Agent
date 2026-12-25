"""image-measure・cad-create・image-model-check スキル: 架空の箱を撮った画像を作り、寸法と合否判定が正しく出ることを確かめる（LLM は使わない）。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image

_SKILLS = Path(__file__).resolve().parent.parent / "skills"
_DIRS = [str(_SKILLS / _name / "scripts") for _name in ("image-measure", "cad-create", "image-model-check")]
# 他のスキル（skill-creator など）にも _common.py があるので、読み込む前に外し、読み込んだ後も残さない
# （残すと、同じプロセスで後に動く他のテストが、このスキルの _common を読み込んでしまう）。
_before = {n: sys.modules.pop(n) for n in ("_common",) if n in sys.modules}
sys.path[:0] = _DIRS

import _box_solver  # noqa: E402
import _common  # noqa: E402
import _point_solver  # noqa: E402
import _video as _video_module  # noqa: E402
import _views as views_module  # noqa: E402
import check_model  # noqa: E402
import create_cad  # noqa: E402
import extract_frames  # noqa: E402
import grid_image  # noqa: E402
import measure_details  # noqa: E402
import locate_points  # noqa: E402
import measure_box  # noqa: E402
import measure_plane  # noqa: E402

for _name in _DIRS:
    sys.path.remove(_name)
del sys.modules["_common"]
sys.modules.update(_before)

_SIZE = (1500, 2000)
_SHAPE = np.array([1.2, 0.5, 0.3, 0.0, 0.2, 0.0, 0.7, 0.3, 0.25])  # D, Hr, Hf, 印, くぼみ
_FOCAL = 0.75


def _views() -> dict[int, np.ndarray]:
    """物体の座標（x 右・y 手前・z 上）を正しい向きで写すカメラ。回転ベクトルを直接与える。"""
    out = {}
    for i, (tilt, turn) in enumerate(((0.15, 0.0), (0.9, 0.6), (0.9, -0.7), (1.1, 2.6)), 1):
        r = cv2.Rodrigues(np.array([tilt, 0.0, 0.0]))[0] @ cv2.Rodrigues(np.array([0.0, 0.0, turn]))[0]
        center = r @ np.array([0, 0.6, -0.2])
        out[i] = np.r_[cv2.Rodrigues(r)[0].ravel(), -center[0], -center[1], np.log(4.0 - center[2])]
    return out


def _answer(cam: np.ndarray, noise: float, rng) -> dict:
    """LLM の答えの代わり。見えない底の角は、よくある間違いとして上面の内側の点を答える。"""

    def at(name: str) -> np.ndarray:
        return _box_solver.project(_box_solver._xyz([name], _SHAPE), cam, _FOCAL, _SIZE)[0] + rng.normal(0, noise, 2)

    c = _box_solver.CORNERS
    hidden = _box_solver._hidden_bottoms(_SHAPE, cam)
    middle = np.mean([at("t" + n) for n in c], 0)
    return {
        "top": [at("t" + n).tolist() for n in c],
        "bottom": [(middle if "b" + n in hidden else at("b" + n)).tolist() for n in c],
        "mark": at("m").tolist(),
        "insets": [[at("i0" + n).tolist() for n in c]],
    }


@pytest.fixture(scope="module")
def solved() -> dict:
    rng = np.random.default_rng(0)
    points = {}
    for i, cam in _views().items():
        points[i], why = _box_solver.agreed_points([_answer(cam, 4.0, rng) for _ in range(6)])
        assert why == ""
    return _box_solver.solve(points, dict.fromkeys(points, _SIZE), 1)


def test_box_shape_is_recovered_with_noise_and_invented_hidden_corners(solved):
    assert solved["shape"][:3] == pytest.approx(_SHAPE[:3], abs=0.03)
    assert solved["shape"][5:] == pytest.approx(_SHAPE[5:], abs=0.03)
    assert not solved["dropped"]


def test_hidden_bottom_corners_are_not_used(solved):
    for i, cam in _views().items():
        assert not _box_solver._hidden_bottoms(_SHAPE, cam) & set(solved["points"][i])


def test_a_image_that_contradicts_the_others_is_dropped():
    rng = np.random.default_rng(1)
    points = {i: _box_solver.agreed_points([_answer(c, 2.0, rng) for _ in range(3)])[0] for i, c in _views().items()}
    points[3]["tFR"] = points[3]["tFR"] + 250
    points[3]["tRL"] = points[3]["tRL"] - 250
    r = _box_solver.solve(points, dict.fromkeys(points, _SIZE), 1)
    assert r["shape"][:3] == pytest.approx(_SHAPE[:3], abs=0.03)


def test_missing_mark_is_reported():
    a = _answer(_views()[2], 0.0, np.random.default_rng(0)) | {"mark": None}
    assert _box_solver.label_points(a) == ({}, _box_solver.NO_MARK)


def _image(cam: np.ndarray) -> Image.Image:
    """明るさの違う面で塗った箱の画像。"""
    a = np.full((_SIZE[1], _SIZE[0], 3), 90, np.uint8)
    c = _box_solver.CORNERS
    faces = [("t" + c[k], "t" + c[(k + 1) % 4], "b" + c[(k + 1) % 4], "b" + c[k]) for k in range(4)]
    hidden = _box_solver._hidden_bottoms(_SHAPE, cam)
    uv = {n: _box_solver.project(_box_solver._xyz([n], _SHAPE), cam, _FOCAL, _SIZE)[0] for f in faces for n in f}
    for n, f in enumerate(faces):
        if not {f[2], f[3]} & hidden:
            cv2.fillConvexPoly(a, np.array([uv[p] for p in f]).round().astype(np.int32), (30 + 12 * n,) * 3)
    cv2.fillConvexPoly(a, np.array([uv["t" + n] for n in c]).round().astype(np.int32), (190, 190, 190))
    return Image.fromarray(a)


def test_snapping_to_image_edges_improves_the_shape(solved):
    r = {**solved, "shape": solved["shape"] * [1.03, 0.95, 1.05, 1, 1, 1, 1, 1, 1], "cams": dict(solved["cams"]), "error": dict(solved["error"])}
    g = _box_solver.snap(r, {i: _image(c) for i, c in _views().items()})
    assert g[:3] == pytest.approx(_SHAPE[:3], abs=0.015)
    assert max(r["error"].values()) < 1.0


def _rounded_image(cam: np.ndarray, side: float, top: float) -> Image.Image:
    a = np.full((_SIZE[1], _SIZE[0], 3), 170, np.uint8)
    q = _box_solver.project(_box_solver._rounded(_SHAPE, side, top), cam, _FOCAL, _SIZE)
    cv2.fillConvexPoly(a, _box_solver._hull(q).round().astype(np.int32), (40, 40, 40))
    return Image.fromarray(a)


@pytest.mark.parametrize(("side", "top"), [(0.1, 0.06), (0.02, 0.01)])
def test_rounding_is_measured_from_the_outline(solved, side, top):
    r = {**solved, "cams": {i: np.r_[c, 0.0] for i, c in _views().items()}, "shape": _SHAPE * [1.01, 0.99, 1.02, 1, 1, 1, 1, 1, 1], "focal": _FOCAL, "error": {}}
    got = _box_solver.fit_rounding(r, {i: _rounded_image(c, side, top) for i, c in _views().items()})
    assert got == pytest.approx((side, top), abs=0.03)
    assert r["shape"][:3] == pytest.approx(_SHAPE[:3], abs=0.02)


@pytest.mark.parametrize("height", [0.0, 0.2])
def test_width_from_a_reference_on_the_desk(monkeypatch, tmp_path, height):
    """机から height の高さにある 2 点の距離 0.5（幅=1）が 20 mm なら、幅は 40 mm。"""
    cams = {i: np.r_[c, 0.0] for i, c in _views().items()}

    def fake(images, *_, **__):
        out = {}
        for i in images:
            a, b = _box_solver.project(np.array([[0.8, 0.2, height], [0.8, 0.7, height]]), cams[i], _FOCAL, _SIZE)
            out[i] = [{"a": a, "b": b}] * 3
        return out, {}

    monkeypatch.setattr(measure_box, "ask_images", fake)
    images = {i: Image.new("RGB", _SIZE) for i in cams}
    width, gap = measure_box.width_from_reference(images, {"cams": cams, "focal": _FOCAL}, "a | b", 20, tmp_path, False, height * 40)
    assert width == pytest.approx(40, rel=0.01)
    assert gap == pytest.approx(0, abs=0.01)


def test_points_of_any_shape_are_measured():
    rng = np.random.default_rng(2)
    names = ["tRL", "tRR", "tFR", "tFL", "bFR", "bFL", "bRR", "bRL", "m", "i0RL"]
    points = {
        i: {n: _box_solver.project(_box_solver._xyz([n], _SHAPE), c, _FOCAL, _SIZE)[0] + rng.normal(0, 1.0, 2) for n in names}
        for i, c in _views().items()
    }
    points[2]["m"] = points[2]["m"] + 300  # 1 点だけ大きく間違えた答え
    r = _point_solver.solve(points, dict.fromkeys(points, _SIZE), _FOCAL)
    x = r["xyz"]
    width = np.linalg.norm(x["tRL"] - x["tRR"])
    assert np.linalg.norm(x["bRL"] - x["tRL"]) / width == pytest.approx(0.5, abs=0.03)
    assert np.linalg.norm(x["bFL"] - x["bRL"]) / width == pytest.approx(1.2, abs=0.04)
    assert (2, "m") in r["not_used"]


def test_too_few_shared_points_is_an_error():
    pts = {n: np.array([k * 50.0, k * k * 9.0]) for k, n in enumerate("abcdef")}
    other = {n: np.array([k * 50.0, k * k * 9.0]) for k, n in enumerate("ghijkl")}
    with pytest.raises(ValueError, match="do not share enough points"):
        _point_solver.solve({1: pts, 2: other}, {1: _SIZE, 2: _SIZE})


@pytest.mark.parametrize("turn", [0.0, 1.4])
def test_plane_uses_the_right_side_of_the_reference(turn):
    r = cv2.Rodrigues(np.array([0.8, 0, 0]))[0] @ cv2.Rodrigues(np.array([0, 0, turn]))[0]
    f = _FOCAL * 2000

    def at(p):
        q = r @ np.array([p[0], p[1], 0.0]) + [0, 0, 900]
        return q[:2] / q[2] * f + [750, 1000]

    quad = np.array([at(p) for p in ((-148.5, -105), (148.5, -105), (148.5, 105), (-148.5, 105))])
    quad = np.roll(quad, -int(quad.sum(1).argmin()), 0)
    m, sure = measure_plane.flatten(quad, 297, 210, _SIZE, _FOCAL)
    a, b = cv2.perspectiveTransform(np.float64([[at((160, 0)), at((160, 70))]]), m)[0]
    assert sure
    assert np.linalg.norm(a - b) == pytest.approx(70, abs=0.5)


def test_agree_keeps_only_repeated_answers():
    p = np.array([100.0, 100.0])
    got = _common.agree([{"a": p, "b": p}, {"a": p + 5, "b": p + 300}, {"a": p + 400}], size=500)
    assert set(got) == {"a"}
    assert got["a"] == pytest.approx([102.5, 102.5])


def _measured(**dims) -> dict:
    base = {"width": 100.0, "depth": 120.0, "height_rear": 50.0, "height_front": 30.0}
    views = [
        {"image": "missing.jpg", "number": i, "size": list(_SIZE), "rotation": c[:3].tolist(), "translation": [c[3] * 100, c[4] * 100, float(np.exp(c[5])) * 100], "focal_px": _FOCAL * 2000}
        for i, c in _views().items()
    ]  # fmt: skip
    inset = {"name": "sensor", "x": 0, "y": 70, "width": 30, "depth": 25}
    return {"shape": "box", "scale": "real", "match": "good", "rounding": {"side_edges": 8.0, "top_edges": 5.0}, "dimensions": base | dims, "insets": [inset], "views": views}


def _run_cad_script(module, argv: list[str], monkeypatch, capsys) -> tuple[int, dict | str]:
    for key in ("AGENT_SRC_DIR",):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(sys, "argv", ["x", *argv])
    code = module.main()
    out = capsys.readouterr()
    return code, json.loads(out.out) if code == 0 else out.err


def test_pixels_are_turned_into_positions_on_a_face_and_in_space(tmp_path, monkeypatch, capsys):
    m = _measured()
    path = tmp_path / "m.json"
    path.write_text(json.dumps(m), encoding="utf-8")

    def uv(xyz, image):
        return [str(v) for v in views_module.project(np.array([xyz]), views_module.view_of(m, image))[0]]

    top = (10.0, 60.0, 40.0)  # 上面の真ん中の高さは (50 + 30) / 2
    code, r = _run_cad_script(locate_points, [str(path), "--plane", "top", "--point", "a", "2", *uv(top, 2)], monkeypatch, capsys)
    assert code == 0
    assert [r["points"]["a"][k] for k in "xyz"] == pytest.approx(top, abs=0.05)
    plug = (5.0, -20.0, 15.0)  # 本体の外にある点は 2 枚の画像から
    argv = [str(path), "--point", "p", "2", *uv(plug, 2), "--point", "p", "3", *uv(plug, 3), "--point", "a", "2", *uv(top, 2), "--point", "a", "4", *uv(top, 4)]
    code, r = _run_cad_script(locate_points, argv, monkeypatch, capsys)
    assert code == 0
    assert [r["points"]["p"][k] for k in "xyz"] == pytest.approx(plug, abs=0.05)
    assert r["distances"]["p - a"] == pytest.approx(np.linalg.norm(np.subtract(plug, top)), abs=0.1)


def test_a_point_in_one_image_needs_a_plane(tmp_path, monkeypatch, capsys):
    path = tmp_path / "m.json"
    path.write_text(json.dumps(_measured()), encoding="utf-8")
    code, err = _run_cad_script(locate_points, [str(path), "--point", "a", "2", "700", "900"], monkeypatch, capsys)
    assert code == 1 and "--plane" in err


@pytest.mark.parametrize("face", ["top", "front", "right"])
def test_face_image_is_flat_and_scaled_in_mm(tmp_path, monkeypatch, capsys, face):
    """画像の中の面を真正面に直した画像で、面の角が mm の目盛りどおりの位置に来る。"""
    m = _measured()
    image = tmp_path / "p.png"
    dot = {"top": (20.0, 60.0, 40.0), "front": (20.0, 120.0, 15.0), "right": (50.0, 60.0, 15.0)}[face]
    im = np.full((_SIZE[1], _SIZE[0], 3), 200, np.uint8)
    blank = Image.fromarray(im)
    number = max((v["number"] for v in m["views"]), key=lambda i: grid_image.flatten(m, blank, views_module.view_of(m, i), face)[2])
    center = views_module.project(np.array([dot]), views_module.view_of(m, number))[0]
    cv2.circle(im, tuple(int(round(v)) for v in center), 9, (255, 0, 255), -1)
    Image.fromarray(im).save(image)
    for v in m["views"]:
        v["image"] = str(image)
    path, out = tmp_path / "m.json", tmp_path / "g.png"
    path.write_text(json.dumps(m), encoding="utf-8")
    code, r = _run_cad_script(grid_image, [str(number), "--measurement", str(path), "--face", face, "--output", str(out)], monkeypatch, capsys)
    assert code == 0, r
    a = np.array(Image.open(out)).astype(int)
    ys, xs = np.nonzero((a[..., 0] > 170) & (a[..., 1] < 110) & (a[..., 2] > 170))
    _, box = grid_image.face_corners(m, face, 0.25)
    got = (box[0] + xs.mean() / a.shape[1] * (box[2] - box[0]), box[1] + ys.mean() / a.shape[0] * (box[3] - box[1]))
    want = {"top": (20, 60), "front": (20, 15), "right": (60, 15)}[face]
    assert got == pytest.approx(want, abs=1.0)


def test_grid_on_a_plain_image_uses_image_pixels(tmp_path, monkeypatch, capsys):
    image, out = tmp_path / "p.jpg", tmp_path / "g.png"
    Image.new("RGB", (800, 600), (30, 30, 30)).save(image)
    code, r = _run_cad_script(grid_image, [str(image), "--region", "100", "100", "500", "400", "--output", str(out)], monkeypatch, capsys)
    assert code == 0 and r["region"] == [100, 100, 500, 400] and out.is_file()


def _details(monkeypatch, tmp_path, answer_of):
    """LLM の代わりに answer_of(画像の番号, 画像の大きさ) を返して measure_details を動かす準備をする。"""
    m = {**_measured(), "object": "adapter"}
    for v in m["views"]:
        v["image"] = str(tmp_path / f"p{v['number']}.png")
        Image.new("RGB", _SIZE, (200, 200, 200)).save(v["image"])
    path = tmp_path / "m.json"
    path.write_text(json.dumps(m), encoding="utf-8")

    def ask_images(images, obj, prompt, schema, read, tmp, again, whole=False):
        return {i: [read(answer_of(m, i), [0, 0, *im.size])] * 3 for i, im in images.items()}, {}

    monkeypatch.setattr(measure_details, "ask_images", ask_images)
    monkeypatch.setattr(measure_details, "tmp_dir", lambda: tmp_path)
    return path, tmp_path / "d.json"


def test_part_on_a_face_is_measured_from_its_box(tmp_path, monkeypatch, capsys):
    want = (-10.0, 30.0, 20.0, 50.0)  # 左・上・右・下（mm）

    def answer(m, i):
        _, (x0, y0, x1, y1) = grid_image.face_corners(m, "top", 0.25)
        b = [(want[0] - x0) / (x1 - x0), (want[1] - y0) / (y1 - y0), (want[2] - x0) / (x1 - x0), (want[3] - y0) / (y1 - y0)]
        return {"p1": [round(v * 1000) for v in b], "p2": None}

    path, out = _details(monkeypatch, tmp_path, answer)
    argv = [str(path), "--part", "logo: white text", "--part", "lamp: red lamp", "--output", str(out)]
    code, r = _run_cad_script(measure_details, argv, monkeypatch, capsys)
    assert code == 0, r
    logo = r["parts"]["logo"]
    assert [logo[k] for k in ("x", "y", "width", "depth")] == pytest.approx([5, 40, 30, 20], abs=0.3)
    assert "lamp" in r["not_found"] and Path(r["overlay_path"]).is_file()


@pytest.mark.parametrize("wrong", [set(), {3}, {3, 4}])
def test_free_point_needs_three_images_that_agree(tmp_path, monkeypatch, capsys, wrong):
    """1 枚の食い違いは外して求める。2 枚しか一致しないときは、偶然の一致と区別できないので値を返さない。"""
    plug = (5.0, -20.0, 15.0)

    def answer(m, i):
        view = views_module.view_of(m, i)
        x0, y0, x1, y1 = grid_image.region_of(m, view)
        uv = views_module.project(np.array([plug]), view)[0] + ([250 * (i - 1), -200] if i in wrong else [0, 0])
        return {"p1": [round((uv[0] - x0) / (x1 - x0) * 1000), round((uv[1] - y0) / (y1 - y0) * 1000)]}

    path, out = _details(monkeypatch, tmp_path, answer)
    code, r = _run_cad_script(measure_details, [str(path), "--point", "plug: tip", "--output", str(out)], monkeypatch, capsys)
    assert code == 0, r
    if len(_measured()["views"]) - len(wrong) >= 3:
        assert [r["points"]["plug"][k] for k in "xyz"] == pytest.approx(plug, abs=1.0)
        assert not wrong & set(r["points"]["plug"]["images"])
    else:
        assert "plug" in r["not_found"]


def test_cad_from_measurement_passes_and_a_wrong_model_fails(tmp_path, monkeypatch, capsys):
    good, wrong = tmp_path / "good.json", tmp_path / "wrong.json"
    good.write_text(json.dumps(_measured()), encoding="utf-8")
    wrong.write_text(json.dumps(_measured(height_rear=15.0, height_front=10.0)), encoding="utf-8")
    for p in (good, wrong):
        code, r = _run_cad_script(create_cad, [str(p), "--output", str(p.with_suffix(".step"))], monkeypatch, capsys)
        assert code == 0 and r["valid_solid"]
    code, r = _run_cad_script(check_model, [str(good.with_suffix(".step")), str(good)], monkeypatch, capsys)
    assert code == 0 and r["result"] == "pass" and r["gap_percent"] <= 0.3
    assert Path(r["output_path"]).is_file()
    stl = tmp_path / "good.stl"
    assert _run_cad_script(create_cad, [str(good), "--output", str(stl)], monkeypatch, capsys)[0] == 0
    code, r = _run_cad_script(check_model, [str(stl), str(good)], monkeypatch, capsys)
    assert code == 0 and r["result"] == "pass" and r["gap_percent"] <= 0.3
    code, r = _run_cad_script(check_model, [str(wrong.with_suffix(".step")), str(good)], monkeypatch, capsys)
    assert code == 0 and r["result"] == "fail"


def test_cad_features_on_every_face():
    features = [{"type": "pocket", "face": f, "x": 0 if f in ("top", "bottom", "front", "rear") else 20, "y": 20 if f in ("top", "bottom") else 6, "diameter": 4, "depth": 2} for f in create_cad.FACES]
    shape, warnings = create_cad.build({"body": {"type": "box", "width": 60, "depth": 40, "height": 15}, "features": features})
    removed = 60 * 40 * 15 - shape.val().Volume()
    assert removed == pytest.approx(6 * np.pi * 4 * 2, rel=0.01)
    assert not warnings


def test_too_large_rounding_is_reduced_not_broken():
    shape, warnings = create_cad.build({"body": {"type": "box", "width": 20, "depth": 20, "height": 5}, "side_edge_radius": 15})
    assert shape.val().isValid() and warnings


@pytest.mark.parametrize(
    ("spec", "message"),
    [
        ({"body": {"type": "cone"}}, "body.type"),
        ({"body": {"type": "box", "width": 10, "depth": 0, "height": 5}}, "depth"),
        ({"body": {"type": "box", "width": 10, "depth": 10, "height": 5}, "features": [{"type": "pocket", "x": 99, "width": 2, "height": 2, "depth": 1}]}, "does not touch"),
    ],
)
def test_bad_spec_gives_a_clear_error(spec, message):
    with pytest.raises(ValueError, match=message):
        create_cad.build(spec)


def _video(path: Path, frames) -> Path:
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), 30, (640, 480))
    for f in frames:
        writer.write(f)
    writer.release()
    return path


def _moving_frames(still: int, moving: int):
    """初めは止まっていて、その後に横へ動く動画。5 コマごとに 1 コマだけ、ぶれていない。"""
    wide = cv2.resize(np.random.default_rng(3).integers(0, 255, (60, 160, 3), np.uint8), (1280, 480), interpolation=cv2.INTER_CUBIC)
    for n in range(still + moving):
        x = max(0, n - still) * 600 // moving
        f = wide[:, x : x + 640]
        yield f.copy() if n % 5 == 0 else cv2.blur(f, (21, 1))


def test_frames_are_sharp_and_spread_over_the_movement(tmp_path, monkeypatch, capsys):
    video = _video(tmp_path / "動画 1.mp4", _moving_frames(60, 60))
    argv = [str(video), "--output-dir", str(tmp_path / "f"), "--count", "5"]
    code, r = _run_cad_script(extract_frames, argv, monkeypatch, capsys)
    assert code == 0, r
    assert len(r["output_paths"]) == 5 and all(Path(p).is_file() for p in [*r["output_paths"], r["overview_path"]])
    assert "warning" not in r
    numbers = [round(s * 30) for s in r["seconds"]]
    assert sum(n >= 60 for n in numbers) >= 4  # 止まっていた前半からはほとんど選ばない
    rows, _ = _video_module._scan(video, 0, None)
    chosen = [n for n, _ in _video_module.choose(rows, 5)]
    assert all(n % 5 == 0 for n in chosen)


def test_a_still_video_is_reported(tmp_path, monkeypatch, capsys):
    video = _video(tmp_path / "s.mp4", _moving_frames(40, 1))
    code, r = _run_cad_script(extract_frames, [str(video), "--output-dir", str(tmp_path / "f"), "--end", "1"], monkeypatch, capsys)
    assert code == 0 and "hardly moves" in r["warning"]


def test_measuring_scripts_accept_a_video(tmp_path):
    video = _video(tmp_path / "v.mp4", _moving_frames(10, 60))
    images, focals, files = _common.load_images([str(video)], 3, tmp_path / "m.json")
    assert list(images) == list(files) == list(focals) and len(images) == _video_module.COUNT
    assert all(f.parent == tmp_path / "m_frames" for f in files.values())
    with pytest.raises(ValueError, match="cannot be opened"):
        (tmp_path / "bad.mp4").write_bytes(b"x")
        _common.load_images([str(tmp_path / "bad.mp4")], 3, tmp_path / "m.json")


def _ask(monkeypatch, replies: list, tmp_path, again=False) -> tuple[dict, dict]:
    """1 枚の画像に p を聞く。replies は聞くたびの LLM の答え（None = JSON にならない答え）。"""
    left = iter(replies)
    monkeypatch.setattr(_common, "ask", lambda jobs, tmp: [next(left) for _ in jobs])
    im = {1: Image.new("RGB", (400, 300), (200, 200, 200))}
    return _common.ask_images(im, "o", "q", {}, lambda a, box: _common.to_pixels(a.get("p"), box), tmp_path, again, whole=True)


def test_broken_or_missing_saved_answers_are_asked_again(monkeypatch, tmp_path):
    got, failed = _ask(monkeypatch, [{"p": [500, 500]}, None] + [{"p": [500, 500]}] * 4, tmp_path)
    assert len(got[1]) == 5 and not failed
    saved = sorted(tmp_path.glob("answer_*.json"))
    assert len(saved) == 5
    assert not list(tmp_path.glob("run_*"))  # LLM に渡した画像は残さない
    saved[0].write_text('{"p": [5', encoding="utf-8")  # 途中で止められて壊れたファイル
    got, _ = _ask(monkeypatch, [{"p": [500, 500]}] * 2, tmp_path)
    assert len(got[1]) == 6


@pytest.mark.parametrize(("line", "stops"), [('{"i": 0, "text": "sorry"}', False), ('{"i": 0, "error": "connection refused"}', True), ("", True)])
def test_only_a_dead_connection_stops_the_run(monkeypatch, tmp_path, line, stops):
    monkeypatch.setattr(_common.subprocess, "run", lambda *_, **__: type("P", (), {"stdout": line, "stderr": ""}))
    if stops:
        with pytest.raises(RuntimeError):
            _common.ask([{}], tmp_path)
    else:
        assert _common.ask([{}], tmp_path) == [None]


def _photo(path: Path, size: tuple[int, int], f35: int, shot: tuple[int, int]) -> Path:
    im = Image.new("RGB", size)
    exif = im.getexif()
    exif.get_ifd(0x8769).update({0xA405: f35, 0xA002: shot[0], 0xA003: shot[1]})
    im.save(path, exif=exif)
    return path


def test_focal_length_from_exif_is_ignored_for_cropped_images(tmp_path):
    whole = _photo(tmp_path / "a.jpg", (400, 300), 26, (4000, 3000))
    upright = _photo(tmp_path / "b.jpg", (300, 400), 26, (4000, 3000))
    cropped = _photo(tmp_path / "c.jpg", (400, 390), 26, (4000, 3000))
    _, focal, _ = _common.load_images([str(p) for p in (whole, upright, cropped)], 3, tmp_path / "o.json")
    assert focal[1] == focal[2] == pytest.approx(26 / 43.27 * 1.25)
    assert focal[3] is None


def test_heic_opens_and_a_broken_image_is_named(tmp_path):
    Image.new("RGB", (64, 48)).save(tmp_path / "a.heic")
    assert _common.load_images([str(tmp_path / "a.heic")], 1, tmp_path / "o.json")[0][1].size == (64, 48)
    (tmp_path / "b.jpg").write_bytes(b"x")
    with pytest.raises(ValueError, match="b.jpg"):
        _common.load_images([str(tmp_path / "b.jpg")], 1, tmp_path / "o.json")


def test_images_with_different_lenses_fit_one_shape(monkeypatch):
    """広角・標準・望遠が混ざっていても、EXIF の焦点距離の比を使って同じ形になる。"""
    lens, rng = {1: 0.75, 2: 0.45, 3: 1.5, 4: 0.75}, np.random.default_rng(0)
    points = {}
    for i, cam in _views().items():
        monkeypatch.setattr(sys.modules[__name__], "_FOCAL", lens[i])
        c = np.r_[cam[:5], cam[5] + np.log(lens[i] / 0.75)]
        points[i], _ = _box_solver.agreed_points([_answer(c, 2.0, rng) for _ in range(4)])
    r = _box_solver.solve(points, dict.fromkeys(points, _SIZE), 1, *_common.split_focal(lens))
    assert r["shape"][:3] == pytest.approx(_SHAPE[:3], abs=0.02)
    assert max(r["error"].values()) < 0.6
    assert _common.split_focal({1: 0.75, 2: None}) == (None, {})


def test_all_wrong_points_are_removed_before_the_result(monkeypatch):
    rng = np.random.default_rng(2)
    names = ["tRL", "tRR", "tFR", "tFL", "bFR", "bFL", "bRR", "bRL", "m", "i0RL"]
    points = {i: {n: _box_solver.project(_box_solver._xyz([n], _SHAPE), c, _FOCAL, _SIZE)[0] + rng.normal(0, 1.0, 2) for n in names} for i, c in _views().items()}
    wrong = {(1, "m"), (2, "m"), (3, "i0RL"), (4, "tRR")}
    for i, n in wrong:
        points[i][n] = points[i][n] + 300
    r = _point_solver.solve(points, dict.fromkeys(points, _SIZE), _FOCAL)
    assert set(r["not_used"]) == wrong and max(r["error"].values()) < 1


def test_reference_corners_are_matched_even_if_the_first_corner_changes():
    q = np.array([[500.0, 100.0], [900.0, 500.0], [500.0, 900.0], [100.0, 500.0]])
    samples = [{**{f"ref{n}": p for n, p in enumerate(np.roll(q, k, 0))}, "p1": q[0]} for k in range(4)]
    got = _common.agree(measure_plane.same_start(samples), 800)
    assert np.array([got[f"ref{n}"] for n in range(4)]) == pytest.approx(q)


@pytest.mark.parametrize("change", [{"height_rear": 55.0, "height_front": 33.0}, {"depth": 132.0}, {"height_rear": 30.0, "height_front": 50.0}])
def test_a_model_with_one_wrong_dimension_fails(tmp_path, monkeypatch, capsys, change):
    good, wrong = tmp_path / "good.json", tmp_path / "wrong.json"
    good.write_text(json.dumps(_measured()), encoding="utf-8")
    wrong.write_text(json.dumps(_measured(**change)), encoding="utf-8")
    assert _run_cad_script(create_cad, [str(wrong), "--output", str(tmp_path / "w.step")], monkeypatch, capsys)[0] == 0
    code, r = _run_cad_script(check_model, [str(tmp_path / "w.step"), str(good)], monkeypatch, capsys)
    assert code == 0 and r["result"] == "fail"


def test_measured_details_become_features(tmp_path, monkeypatch, capsys):
    m, d, out = tmp_path / "m.json", tmp_path / "d.json", tmp_path / "o.step"
    m.write_text(json.dumps({**_measured(), "insets": []}), encoding="utf-8")
    parts = {
        "window": {"face": "top", "x": 5.0, "y": 60.0, "width": 20.0, "depth": 10.0},
        "jack": {"face": "right", "y": 60.0, "z": 15.0, "depth": 12.0, "height": 6.0},
        "plug": {"face": "z=5", "x": 0.0, "y": -9.0, "width": 5.0, "depth": 5.0},
    }
    d.write_text(json.dumps({"parts": parts}), encoding="utf-8")
    argv = [str(m), "--details", str(d), "--output", str(out)]
    code, r = _run_cad_script(create_cad, [*argv, "--feature", "window", "pocket", "1.5", "--feature", "jack", "hole", "4"], monkeypatch, capsys)
    assert code == 0, r
    spec = json.loads(Path(r["spec_path"]).read_text(encoding="utf-8"))
    assert [[f[k] for k in ("type", "face", "x", "y", "width", "height", "depth")] for f in spec["features"]] == [
        ["pocket", "top", 5, 60, 20, 10, 1.5],
        ["hole", "right", 60, 15, 12, 6, 4],
    ]
    for name, message in (("plug", "not a face"), ("lamp", "is not in --details")):
        code, err = _run_cad_script(create_cad, [*argv, "--feature", name, "boss", "1"], monkeypatch, capsys)
        assert code == 1 and message in err


def test_model_edges_show_a_pocket_inside_the_outline():
    m = _measured()
    view = m["views"][0]
    body = {"type": "box", "width": 100, "depth": 120, "height": 40}
    count = []
    for features in ([], [{"type": "pocket", "x": 0, "y": 60, "width": 30, "height": 20, "depth": 5}]):
        v, t = create_cad.build({"body": body, "features": features})[0].val().tessellate(0.3)
        count.append(check_model.feature_edges(np.array([p.toTuple() for p in v]), np.array(t), view))
    rim = views_module.project(np.array([[-15.0, 50, 40], [15, 50, 40], [15, 70, 40], [-15, 70, 40]]), view)
    ends = count[1].reshape(-1, 2)
    assert len(count[1]) > len(count[0])
    assert all(np.linalg.norm(ends - p, axis=1).min() < 0.5 for p in rim)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"side_edges_radius": 4}, "side_edges_radius"),
        ({"features": [{"type": "hole", "y": 20, "diameter": 5, "dept": 3}]}, "dept"),
        ({"features": [{"type": "hole", "x": float("nan"), "y": 20, "diameter": 5}]}, "x must be a number"),
        ({"features": {"type": "hole"}}, "must be a list"),
    ],
)
def test_misspelled_keys_are_not_ignored(change, message):
    with pytest.raises(ValueError, match=message):
        create_cad.build({"body": {"type": "box", "width": 60, "depth": 40, "height": 20}} | change)


def test_a_pocket_deeper_than_the_body_is_reported():
    pocket = {"type": "pocket", "x": 0, "y": 20, "width": 15, "height": 10, "depth": 25}
    _, warnings = create_cad.build({"body": {"type": "box", "width": 60, "depth": 40, "height": 20}, "features": [pocket]})
    assert "80%" in warnings[0]
