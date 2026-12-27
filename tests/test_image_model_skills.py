"""image-measure・3d-model-create・image-model-check スキル: 架空の箱を撮った画像を作り、寸法と合否判定が正しく出ることを確かめる（LLM は使わない）。"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image, ImageFilter

_SKILLS = Path(__file__).resolve().parent.parent / "skills"
_DIRS = [str(_SKILLS / _name / "scripts") for _name in ("image-measure", "3d-model-create", "image-model-check")]
# 他のスキル（skill-creator など）にも _common.py があるので、読み込む前に外し、読み込んだ後も残さない
# （残すと、同じプロセスで後に動く他のテストが、このスキルの _common を読み込んでしまう）。
_before = {n: sys.modules.pop(n) for n in ("_common",) if n in sys.modules}
sys.path[:0] = _DIRS

import _attached as attached  # noqa: E402
import _base  # noqa: E402
import _box_solver  # noqa: E402
import _common  # noqa: E402
import _point_solver  # noqa: E402
import _recess  # noqa: E402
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


def _rounded_image(cam: np.ndarray, side: float, top: float, base=(0.0, 0.0)) -> Image.Image:
    a = np.full((_SIZE[1], _SIZE[0], 3), 170, np.uint8)
    q = _box_solver.project(_box_solver._rounded(_SHAPE, side, top, base), cam, _FOCAL, _SIZE)
    cv2.fillConvexPoly(a, _box_solver._hull(q).round().astype(np.int32), (40, 40, 40))
    return Image.fromarray(a)


@pytest.mark.parametrize(("side", "top"), [(0.1, 0.06), (0.02, 0.01)])
def test_rounding_is_measured_from_the_outline(solved, side, top):
    r = {**solved, "cams": {i: np.r_[c, 0.0] for i, c in _views().items()}, "shape": _SHAPE * [1.01, 0.99, 1.02, 1, 1, 1, 1, 1, 1], "focal": _FOCAL, "error": {}}
    got = _box_solver.fit_rounding(r, {i: _rounded_image(c, side, top) for i, c in _views().items()})
    assert got[:2] == pytest.approx((side, top), abs=0.03) and not got[2].any()
    assert r["shape"][:3] == pytest.approx(_SHAPE[:3], abs=0.02)


def _base_scene(base: np.ndarray, answer) -> tuple[dict, dict, object]:
    """台座付きの画像と、LLM の代わりに面ごとの答えを返す ask_images。"""
    images = {i: _rounded_image(c, 0.1, 0.06, base) for i, c in _views().items()}
    r = {"cams": {i: np.r_[c, 0.0] for i, c in _views().items()}, "shape": _SHAPE.copy(), "focal": _FOCAL, "error": {}}

    def ask(shown, *_, **__):
        return {n: answer(n, im.height) for n, im in shown.items()}, {}

    return r, images, ask


def test_a_narrower_base_is_found_and_measured(monkeypatch):
    base = np.array([0.04, 0.07])
    r, images, _ = _base_scene(base, None)

    def ask_true(shown, *_, **__):
        # 見せた面の順番は「よく見える順」なので、同じ計算で並べて正しい位置を答える。
        rows = []
        for i, cam in r["cams"].items():
            for face in _base.FACES:
                c = _base._corners(face, r["shape"])
                flat, score = _base._flat(images[i], c, cam, _FOCAL)
                if score >= _base._SEEN:
                    rows.append((score, i, face, c))
        out = {}
        for n, (_, i, face, c) in enumerate(sorted(rows, key=lambda t: -t[0])[: len(shown)]):
            y = []
            for kind in ("wall", "desk"):
                p = _box_solver.project(_box_solver._side_line(face, kind, r["shape"][:3], base).mean(0)[None], r["cams"][i], _FOCAL, _SIZE)
                corners = np.float32(_box_solver.project(c, r["cams"][i], _FOCAL, _SIZE))
                h = shown[n].height
                m = cv2.getPerspectiveTransform(corners, np.float32([[0, 0], [1, 0], [1, h], [0, h]]))
                y.append(float(cv2.perspectiveTransform(p[None].astype(np.float64), m)[0, 0, 1]))
            out[n] = [("set_back", *y)] * 3
        return out, {}

    monkeypatch.setattr(_base, "ask_images", ask_true)
    lines = _base.find_base(r, images, "box", None, False)
    assert lines
    got = _box_solver.fit_rounding(r, images, lines)
    assert got[2] == pytest.approx(base, abs=0.015)
    assert r["shape"][:3] == pytest.approx(_SHAPE[:3], abs=0.03)


@pytest.mark.parametrize("yes", [0, 1])
def test_one_face_alone_does_not_make_a_base(monkeypatch, yes):
    r, images, ask = _base_scene(np.zeros(2), lambda n, h: [("set_back", h * 0.7, h * 0.8) if n < yes else ("straight", h * 0.8, h * 0.8)] * 3)
    monkeypatch.setattr(_base, "ask_images", ask)
    assert _base.find_base(r, images, "box", None, False) is None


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
    return {"object": "box", "shape": "box", "scale": "real", "match": "good", "rounding": {"side_edges": 8.0, "top_edges": 5.0}, "dimensions": base | dims, "insets": [inset], "views": views}


def _with_images(m: dict, folder: Path) -> dict:
    """測定結果 m のとおりの物が写った画像を作り、m に入れて返す。"""
    body = check_model.body_points(m)
    for v in m["views"]:
        a = np.full((_SIZE[1], _SIZE[0], 3), 170, np.uint8)
        cv2.fillConvexPoly(a, cv2.convexHull(check_model.project(body, v).round().astype(np.int32)), (60, 55, 50))
        v["image"] = str(folder / f"view{v['number']}.png")
        Image.fromarray(a).save(v["image"])
    return m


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
    flat, box, _ = grid_image.flatten(m, Image.fromarray(im), views_module.view_of(m, number), face)
    edge = grid_image.draw_grid(flat, *box)[2]  # 数字を書いた白い余白
    a = a[edge:-edge, edge:-edge]
    ys, xs = np.nonzero((a[..., 0] > 170) & (a[..., 1] < 110) & (a[..., 2] > 170))
    got = (box[0] + xs.mean() / a.shape[1] * (box[2] - box[0]), box[1] + ys.mean() / a.shape[0] * (box[3] - box[1]))
    want = {"top": (20, 60), "front": (20, 15), "right": (60, 15)}[face]
    assert got == pytest.approx(want, abs=1.0)


def test_grid_on_a_plain_image_uses_image_pixels(tmp_path, monkeypatch, capsys):
    image, out = tmp_path / "p.jpg", tmp_path / "g.png"
    Image.new("RGB", (800, 600), (30, 30, 30)).save(image)
    code, r = _run_cad_script(grid_image, [str(image), "--region", "100", "100", "500", "400", "--output", str(out)], monkeypatch, capsys)
    assert code == 0 and r["region"] == [100, 100, 500, 400] and out.is_file()


@pytest.mark.parametrize("box", [(1200, 600, 2400, 1150), (0, 0, 3024, 4032), (10000, 0, 14000, 300), (-20.6, 21, 20.6, -8), (0, 0, 40, 3)])
def test_grid_numbers_do_not_touch_each_other(monkeypatch, box):
    """数字どうしがつながると「120013001400」のように読めなくなる。"""
    drawn = []
    text, paste = grid_image.ImageDraw.ImageDraw.text, Image.Image.paste

    def note(self, xy, t, fill, font, anchor):
        if fill == "black":  # 横書き。縦書きは、いったん別の画像に書いてから貼る
            drawn.append(self.textbbox(xy, t, font, anchor=anchor))
        return text(self, xy, t, fill, font, anchor=anchor)

    def note_paste(self, im, box=None, mask=None):
        if im == "black":
            drawn.append((*box, box[0] + mask.width, box[1] + mask.height))
        return paste(self, im, box, mask)

    monkeypatch.setattr(grid_image.ImageDraw.ImageDraw, "text", note)
    monkeypatch.setattr(Image.Image, "paste", note_paste)
    k = 1400 / max(abs(box[2] - box[0]), abs(box[3] - box[1]))
    size = round(abs(box[2] - box[0]) * k), round(abs(box[3] - box[1]) * k)
    step = grid_image.draw_grid(Image.new("RGB", size), *box)[1]
    assert len(drawn) >= 8
    if box[0] == 1200:  # 4 桁の数字は縦書きにして、間隔を広げずに済ませる
        assert step == {"horizontal": 100, "vertical": 100}
    gap = 8
    for n, a in enumerate(drawn):
        for b in drawn[n + 1 :]:
            assert a[2] + gap <= b[0] or b[2] + gap <= a[0] or a[3] + gap <= b[1] or b[3] + gap <= a[1], (a, b)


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
    good.write_text(json.dumps(_with_images(_measured(), tmp_path)), encoding="utf-8")
    wrong.write_text(json.dumps(_measured(height_rear=15.0, height_front=10.0)), encoding="utf-8")
    for p in (good, wrong):
        code, r = _run_cad_script(create_cad, [str(p), "--output", str(p.with_suffix(".step"))], monkeypatch, capsys)
        assert code == 0 and r["valid_solid"]
    code, r = _run_cad_script(check_model, [str(good.with_suffix(".step")), str(good)], monkeypatch, capsys)
    assert code == 0 and r["result"] == "pass" and r["gap_percent"] <= 0.6
    assert Path(r["output_path"]).is_file()
    stl = tmp_path / "good.stl"
    assert _run_cad_script(create_cad, [str(good), "--output", str(stl)], monkeypatch, capsys)[0] == 0
    code, r = _run_cad_script(check_model, [str(stl), str(good)], monkeypatch, capsys)
    assert code == 0 and r["result"] == "pass" and r["gap_percent"] <= 0.6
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
    assert code == 0 and "640 x 480" in r["warning"] and "record it first" in r["warning"]  # 小さい動画は撮り直し方を伝える
    monkeypatch.setattr(extract_frames, "MIN_SIDE", 480)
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


@pytest.mark.parametrize(("line", "stops"), [('{"i": 0, "text": "sorry"}', False), ('{"i": 0, "error": "APIError: model did not return valid JSON: line 1"}', False), ('{"i": 0, "error": "connection refused"}', True), ("", True)])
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
    good.write_text(json.dumps(_with_images(_measured(), tmp_path)), encoding="utf-8")
    wrong.write_text(json.dumps(_measured(**change)), encoding="utf-8")
    assert _run_cad_script(create_cad, [str(wrong), "--output", str(tmp_path / "w.step")], monkeypatch, capsys)[0] == 0
    code, r = _run_cad_script(check_model, [str(tmp_path / "w.step"), str(good)], monkeypatch, capsys)
    assert code == 0 and r["result"] == "fail"


def test_base_goes_from_measurement_to_cad_and_is_checked(tmp_path, monkeypatch, capsys):
    with_base, plain = tmp_path / "base.json", tmp_path / "plain.json"
    with_base.write_text(json.dumps(_with_images(_measured() | {"base": {"inset": 3.0, "height": 6.0}}, tmp_path)), encoding="utf-8")
    plain.write_text(json.dumps(_measured()), encoding="utf-8")
    for p in (with_base, plain):
        assert _run_cad_script(create_cad, [str(p), "--output", str(p.with_suffix(".step"))], monkeypatch, capsys)[0] == 0
    code, r = _run_cad_script(check_model, [str(with_base.with_suffix(".step")), str(with_base)], monkeypatch, capsys)
    assert code == 0 and r["result"] == "pass", r
    # 段を忘れたモデルは、輪郭のずれが小さくても不合格にする。
    code, r = _run_cad_script(check_model, [str(plain.with_suffix(".step")), str(with_base)], monkeypatch, capsys)
    assert code == 0 and r["result"] == "fail" and "base" in r["reason"]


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


def test_a_model_that_follows_a_wrong_measurement_fails(tmp_path, monkeypatch, capsys):
    """測定が間違っていれば、測定どおりのモデルも、画像そのものとずれるので不合格になる。"""
    true = _with_images(_measured(), tmp_path)
    wrong = _measured(height_rear=60.0, height_front=36.0) | {"views": true["views"]}
    path = tmp_path / "wrong.json"
    path.write_text(json.dumps(wrong), encoding="utf-8")
    assert _run_cad_script(create_cad, [str(path), "--output", str(tmp_path / "w.step")], monkeypatch, capsys)[0] == 0
    code, r = _run_cad_script(check_model, [str(tmp_path / "w.step"), str(path)], monkeypatch, capsys)
    assert code == 0 and r["result"] == "fail"
    assert r["gap_to_measurement_percent"] < 0.3 < r["gap_percent"]


def test_shading_follows_the_light_of_each_image_and_shows_a_missing_dent():
    """光の向きが違っても、同じ形なら差は小さく、モデルに無いへこみの所だけ差が出る。"""
    m = _measured(height_front=50.0)
    spec = {"body": {"type": "box", **m["dimensions"]}, "side_edge_radius": 8, "top_edge_radius": 5}
    dent = {"type": "pocket", "x": 0, "y": 60, "width": 50, "height": 50, "floor_width": 25, "floor_height": 25, "depth": 6}
    plain, dented = ([np.array(q) for q in _mesh(create_cad.build(spec | {"features": f})[0])] for f in ([], [dent]))
    view = m["views"][0]
    uv = check_model.project(plain[0], view)
    half = float(np.ptp(uv, 0).max()) * 0.6
    origin, k = (uv.min(0) + uv.max(0)) / 2 - half, check_model._SIDE / (2 * half)
    for light in ((0.3, 0.2, 0.5), (-0.4, 0.3, 0.6)):
        shown, normal = check_model.render(*dented, view, origin, k)
        photo = np.full((check_model._SIDE, check_model._SIDE, 3), 150, np.uint8)
        photo[shown >= 0] = np.clip(100 + 100 * normal[shown[shown >= 0]] @ light, 0, 255)[:, None]
        same = check_model.shade(photo, shown, normal)[1]
        other = check_model.shade(photo, *check_model.render(*plain, view, origin, k))[1]
        assert np.abs(same).mean() < 0.005
        assert np.abs(other).max() > 0.05 and np.abs(other).mean() > 2 * np.abs(same).mean()


def _mesh(shape) -> tuple:
    v, t = shape.val().tessellate(0.3)
    return [p.toTuple() for p in v], t


def test_a_dent_with_slopes_becomes_a_sloped_pocket():
    slope = {"x": 1.0, "y": 70.0, "width": 50.0, "depth": 45.0}
    m = _measured()
    m["insets"][0] |= {"slope": slope, "sink": 4.0}
    spec = create_cad.from_measurement(m)
    pocket = spec["features"][0]
    assert (pocket["width"], pocket["height"], pocket["floor_width"], pocket["floor_height"], pocket["depth"]) == (50.0, 45.0, 30, 25, 4.0)
    with_slope = create_cad.build(spec)[0].val().Volume()
    straight = create_cad.build(create_cad.from_measurement(_measured() | {"insets": [m["insets"][0] | {"slope": None}]}))[0].val().Volume()
    assert with_slope < straight  # 斜面の分だけ多く削れる


@pytest.mark.parametrize("heights", [{}, {"height_front": 50.0}])
def test_a_model_without_the_slopes_seen_in_the_images_fails(heights):
    m = _measured(**heights)
    m["insets"][0] |= {"slope": {"x": 1.0, "y": 70.0, "width": 50.0, "depth": 45.0}, "sink": 4.0}
    flat = m | {"insets": [m["insets"][0] | {"slope": None}]}
    good, bad = ([np.array(q) for q in _mesh(create_cad.build(create_cad.from_measurement(q))[0])] for q in (m, flat))
    assert check_model.slope_gaps(*good, m) == []
    assert "slopes down" in check_model.slope_gaps(*bad, m)[0]
    assert check_model.slope_gaps(*bad, flat) == []  # 画像に斜面が無ければ求めない


@pytest.mark.parametrize(("seen", "found"), [((2, 3, 4), True), ((2,), False)])
def test_slopes_need_more_than_half_of_the_images(monkeypatch, seen, found):
    m = _measured()
    images = {v["number"]: Image.new("RGB", _SIZE, (90, 90, 90)) for v in m["views"]}

    def ask(shown, _what, _prompt, _schema, read, *_, **__):
        out = {}
        for i, im in shown.items():
            bands = "dark" if i in seen else "none"
            a = {"left": bands, "right": bands, "top": "none", "bottom": bands, "part": [300, 300, 700, 700], "all": [200, 300, 800, 800]}
            out[i] = [read(a, [0, 0, *im.size])] * 3
        return out, {}

    monkeypatch.setattr(_recess, "ask_images", ask)
    s = _recess.find_slope(m, images, m["insets"][0], "sensor", None, False)
    assert (s is not None) == found
    if found:
        assert s["width"] > 30 and s["depth"] > 25


@pytest.mark.parametrize("deep", [0.0, 6.0])
def test_depth_of_a_dent_is_found_from_several_images(deep):
    m = _measured(height_front=50.0)
    part = m["insets"][0]
    rng = np.random.default_rng(3)
    texture = cv2.GaussianBlur(rng.uniform(0, 255, (300, 360)).astype(np.float32), (0, 0), 6)
    texture = np.clip((texture - texture.mean()) * 6 + 120, 0, 255).astype(np.uint8)
    x0, x1, y0, y1 = -25, 25, 45, 95
    square = np.array([(x0, y0, 50 - deep), (x1, y0, 50 - deep), (x1, y1, 50 - deep), (x0, y1, 50 - deep)], float)
    images = {}
    for v in m["views"]:
        matrix = cv2.getPerspectiveTransform(np.float32([[0, 0], [360, 0], [360, 300], [0, 300]]), np.float32(views_module.project(square, v)))
        images[v["number"]] = Image.fromarray(cv2.warpPerspective(texture, matrix, _SIZE, borderValue=120)).convert("RGB")
    got = _recess.find_sink(m, images, part)
    assert got == pytest.approx(deep, abs=0.8) if deep else got is None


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


def test_a_poor_measurement_is_asked_again_once_and_the_better_one_is_used():
    def result(good, error, name):
        return {"good": good, "r": {"error": dict.fromkeys(range(4), error)}, "answers": {1: [name]}}

    calls = []

    def measure(results):
        left = iter(results)

        def run(again, earlier):
            calls.append((again, earlier))
            r = next(left)
            if isinstance(r, Exception):
                raise r
            return r

        return run

    good, poor, worse = result(True, 0.3, "good"), result(False, 1.2, "poor"), result(False, 2.0, "worse")
    assert measure_box._best_of_two(measure([good]), False) is good and calls == [(False, {})]
    calls.clear()
    assert measure_box._best_of_two(measure([poor, good]), False) is good
    assert calls == [(False, {}), (True, {1: ["poor"]})]  # 前の答えも合わせて使う
    assert measure_box._best_of_two(measure([poor, worse]), False) is poor
    assert measure_box._best_of_two(measure([poor, ValueError("x")]), False) is poor
    assert measure_box._best_of_two(measure([ValueError("x"), good]), False) is good
    with pytest.raises(ValueError, match="second"):
        measure_box._best_of_two(measure([ValueError("x"), ValueError("second")]), False)


def test_cad_needs_to_know_where_the_sizes_come_from(tmp_path, monkeypatch, capsys):
    """画像を見て推測しただけの寸法では作らせず、先に測るよう伝える。"""
    spec = {"body": {"type": "box", "width": 33, "depth": 32, "height_rear": 10, "height_front": 7}}
    path = tmp_path / "s.json"
    argv = [str(path), "--output", str(tmp_path / "s.step")]
    for extra in ({}, {"source": "estimated from images"}):
        path.write_text(json.dumps(spec | extra), encoding="utf-8")
        code, err = _run_cad_script(create_cad, argv, monkeypatch, capsys)
        assert code != 0 and "measure_box.py" in err and not (tmp_path / "s.step").exists()
    path.write_text(json.dumps(spec | {"source": "user"}), encoding="utf-8")
    assert _run_cad_script(create_cad, argv, monkeypatch, capsys)[0] == 0


def test_cad_checks_that_the_user_really_gave_the_sizes(tmp_path, monkeypatch, capsys):
    """目分量の寸法に "source": "user" と書いても通さない（2026-12-26: 実物の半分の高さのモデルになった）。"""
    photos = tmp_path / "_tmp_t" / "uploads" / "1"
    photos.mkdir(parents=True)
    monkeypatch.setenv("AGENT_DEFAULT_WORKDIR", str(tmp_path))
    monkeypatch.setenv("AGENT_EXEC_TMP_NAME", "t")
    monkeypatch.setenv("AGENT_USER_NUMBERS", "3")
    path = tmp_path / "s.json"
    argv = [str(path), "--output", str(tmp_path / "s.step")]

    def make(**extra):
        path.write_text(json.dumps({"body": {"type": "box", "width": 40, "depth": 38, "height": 12}, **extra}), encoding="utf-8")
        return _run_cad_script(create_cad, argv, monkeypatch, capsys)

    code, r = make(source="user")  # 画像が無ければ、AI が決めた寸法だと伝えるだけ
    assert code == 0 and "width 40" in r["warnings"][0] and "not_checked" not in r
    (photos / "a.jpg").write_bytes(b"x")
    code, err = make(source="user")
    assert code != 0 and "width 40" in err and "measure_box.py" in err
    code, err = make(source="drawing", drawing=str(tmp_path / "none.png"))
    assert code != 0 and "A photo is not a drawing" in err
    assert make(source="drawing", drawing=str(photos / "a.jpg"))[0] == 0
    code, err = make(source="measurement")
    assert code != 0 and "measured_from" in err
    monkeypatch.setenv("AGENT_USER_NUMBERS", "4 38 12")  # 4cm × 38mm × 12mm
    code, r = make(source="user")
    assert code == 0 and "warnings" not in r and "check_model.py" in r["not_checked"]


def test_cad_keeps_the_measured_sizes_of_an_edited_spec(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("AGENT_USER_NUMBERS", "")
    path = tmp_path / "m.json"
    path.write_text(json.dumps(_measured()), encoding="utf-8")
    code, r = _run_cad_script(create_cad, [str(path), "--model-only", "--output", str(tmp_path / "m.step")], monkeypatch, capsys)
    assert code == 0 and "not_checked" in r and "image_check" not in r
    spec_path = Path(r["spec_path"])
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    argv = [str(spec_path), "--output", str(tmp_path / "m2.step")]
    spec_path.write_text(json.dumps(spec | {"top_edge_radius": 0.5}), encoding="utf-8")
    assert _run_cad_script(create_cad, argv, monkeypatch, capsys)[0] == 0
    spec["body"]["height_rear"] *= 1.3
    spec_path.write_text(json.dumps(spec), encoding="utf-8")
    code, err = _run_cad_script(create_cad, argv, monkeypatch, capsys)
    assert code != 0 and "neither measured nor told" in err


def test_no_cad_model_is_made_from_a_poor_measurement(tmp_path, monkeypatch, capsys):
    path = tmp_path / "m.json"
    path.write_text(json.dumps(_measured() | {"match": "poor", "next_step": "Stop measuring"}), encoding="utf-8")
    for option in ([], ["--model-only"]):
        code, err = _run_cad_script(create_cad, [str(path), *option, "--output", str(tmp_path / "m.step")], monkeypatch, capsys)
        assert code == 1 and "no model was made" in err and "Stop measuring" in err
    assert not (tmp_path / "m.step").exists()


def test_the_model_is_checked_with_the_images_right_after_it_is_made(tmp_path, monkeypatch, capsys):
    path, out = tmp_path / "m.json", tmp_path / "m.step"
    path.write_text(json.dumps(_with_images(_measured(), tmp_path) | {"attached": None}), encoding="utf-8")
    code, r = _run_cad_script(create_cad, [str(path), "--output", str(out)], monkeypatch, capsys)
    assert code == 0 and r["image_check"]["result"] == "pass" and "not_checked" not in r
    assert r["output_paths"] == [str(out), r["image_check"]["output_path"]]
    saved = json.loads((tmp_path / "m_check.json").read_text(encoding="utf-8"))
    assert saved["model_sha256"] == hashlib.sha256(out.read_bytes()).hexdigest()
    # 画像が無くなっていても、モデルは返し、比べていないことを伝える
    for v in tmp_path.glob("view*.png"):
        v.unlink()
    code, r = _run_cad_script(create_cad, [str(path), "--output", str(out)], monkeypatch, capsys)
    assert code == 0 and r["image_check"]["result"] == "not done" and "not found" in r["image_check"]["reason"]


def test_only_a_measurement_of_this_chat_made_by_the_script_is_used(tmp_path, monkeypatch, capsys):
    uploads = tmp_path / "_tmp_here" / "uploads" / "1"
    uploads.mkdir(parents=True)
    m = _with_images(_measured(), uploads) | {"attached": None}
    path, out = tmp_path / "m.json", tmp_path / "m.step"
    monkeypatch.setenv("AGENT_DEFAULT_WORKDIR", str(tmp_path))
    monkeypatch.setenv("AGENT_EXEC_TMP_NAME", "here")
    monkeypatch.setenv("AGENT_USER_NUMBERS", "100")

    def make(file: Path) -> tuple:
        return _run_cad_script(create_cad, [str(file), "--output", str(out)], monkeypatch, capsys)

    _common.write_measurement(m, path)
    code, r = make(path)
    assert code == 0 and r["image_check"]["result"] == "pass"
    # 寸法を書き換えた JSON・寸法だけを手で書いた JSON は通さない
    changed = json.loads(path.read_text(encoding="utf-8"))
    changed["dimensions"]["depth"] += 1
    (tmp_path / "c.json").write_text(json.dumps(changed), encoding="utf-8")
    code, err = make(tmp_path / "c.json")
    assert code == 1 and "was not written by measure_box.py" in err
    code, err = _run_cad_script(check_model, [str(out), str(tmp_path / "c.json")], monkeypatch, capsys)
    assert code == 1 and "was not written by measure_box.py" in err
    (tmp_path / "f.json").write_text(json.dumps({"dimensions": m["dimensions"], "match": "good"}), encoding="utf-8")
    spec = create_cad.from_measurement(m) | {"measured_from": str(tmp_path / "f.json")}
    (tmp_path / "s.json").write_text(json.dumps(spec), encoding="utf-8")
    code, err = make(tmp_path / "s.json")
    assert code == 1 and "was not written by measure_box.py" in err
    # ほかの会話の画像を測ったもの
    monkeypatch.setenv("AGENT_EXEC_TMP_NAME", "other")
    other = tmp_path / "_tmp_other" / "uploads" / "1"
    other.mkdir(parents=True)
    Image.new("RGB", (9, 9)).save(other / "a.png")
    code, err = make(path)
    assert code == 1 and "another chat" in err


def test_images_that_are_too_poor_stop_the_measurement_before_the_questions(tmp_path, monkeypatch):
    rng = np.random.default_rng(0)
    sharp = Image.fromarray(np.kron(rng.integers(0, 255, (40, 40), np.uint8), np.ones((20, 20), np.uint8))).convert("RGB")
    small, soft = sharp.resize((150, 150)), sharp.filter(ImageFilter.GaussianBlur(20))
    whole = [0, 0, 800, 800]
    assert _common.too_poor(sharp, whole) is None
    assert "150 pixels" in _common.too_poor(small, [0, 0, 150, 150]) and "blurred" in _common.too_poor(soft, whole)
    asked = []
    monkeypatch.setattr(_common, "find_boxes", lambda images, obj, tmp: {i: [0, 0, *im.size] for i, im in images.items()})
    monkeypatch.setattr(_common, "ask", lambda jobs, tmp: asked.extend(jobs) or [{"p": 1}] * len(jobs))

    def run(images: list) -> tuple:
        return _common.ask_images(dict(enumerate(images, 1)), "box", "?", {}, lambda a, box: a, tmp_path, True, rounds=1, need_clear=3)

    with pytest.raises(_common.PoorImages, match="new images"):
        run([sharp, sharp, small, soft])
    assert not asked
    got, failed = run([sharp, sharp, sharp, small])
    assert sorted(got) == [1, 2, 3] and "pixels" in failed[4]


def test_repeated_poor_measurements_say_stop(tmp_path, monkeypatch):
    monkeypatch.setattr(measure_box, "tmp_dir", lambda: tmp_path / "image_measure")
    (tmp_path / "image_measure").mkdir()
    assert [measure_box._poor_count() for _ in range(3)] == [1, 2, 3]
    (tmp_path / "uploads" / "2").mkdir(parents=True)  # 撮り直した画像が添付された
    assert measure_box._poor_count() == 1
    monkeypatch.setattr(measure_box, "_measure", lambda *a: None)
    calls = []

    def measure(again, earlier):
        calls.append(again)
        raise _common.PoorImages("x")

    with pytest.raises(_common.PoorImages):
        measure_box._best_of_two(measure, False)
    assert calls == [False]


_PLUG = {"name": "plug with cable", "face": "rear", "x": 5.0, "z": 20.0, "length": 40.0, "width": 24.0, "thickness": 13.0, "estimated": ["thickness"]}


def _plug_points(m: dict, face: str, plug: dict) -> tuple[dict, dict]:
    """プラグの根元・終わり（中心）と、上面の四隅の画素。"""
    ends, corners = {}, {}
    n, side = np.array(attached._OUT[face], float), plug["x"]
    root = attached._at(m["dimensions"], face, side, plug["z"])
    plate = attached._plate(m["dimensions"], face, np.array([side, plug["z"] + plug["thickness"] / 2, plug["length"], plug["width"], 0]))
    for v in m["views"]:
        q = views_module.project(np.array([root, root + n * plug["length"]]), v)
        ends[v["number"]] = [{"root": q[0], "end": q[1]}] * 2
        corners[v["number"]] = views_module.project(plate, v)
    return ends, corners


@pytest.mark.parametrize("face", ["front", "rear", "left", "right"])
def test_the_face_of_a_plug_comes_from_the_camera_positions(face):
    m = _measured()
    plug = _PLUG | {"x": 5.0 if face in ("front", "rear") else 50.0}
    ends, corners = _plug_points(m, face, plug)
    assert attached.find_face(m, ends) == face
    seen = [(views_module.view_of(m, i), np.roll(c, i, 0)[:: 1 if i % 2 else -1]) for i, c in corners.items()]  # 角の順番は画像ごとに違う
    x, top, length, width, gap = attached.fit_plug(m["dimensions"], face, seen)
    assert [x, top, length + gap, width] == pytest.approx([plug["x"], 26.5, 40, 24], abs=1.0)


def test_a_plug_seen_in_one_image_or_in_different_places_is_not_used():
    m = _measured()
    ends, _ = _plug_points(m, "rear", _PLUG)
    first = min(ends)
    assert attached.find_face(m, {first: ends[first]}) is None
    rng = np.random.default_rng(0)
    assert attached.find_face(m, {i: [{"root": rng.uniform(0, 2000, 2), "end": rng.uniform(0, 2000, 2)}] * 2 for i in ends}) is None


def test_cable_goes_on_the_measured_face_and_a_wrong_one_fails(tmp_path, monkeypatch, capsys):
    m = _with_images(_measured(), tmp_path) | {"attached": _PLUG}
    path = tmp_path / "m.json"
    path.write_text(json.dumps(m), encoding="utf-8")

    def make(name: str, *argv: str) -> tuple[Path, dict]:
        out = tmp_path / f"{name}.step"
        code, r = _run_cad_script(create_cad, [*argv, "--output", str(out)], monkeypatch, capsys)
        assert code == 0, r
        return out, r

    def check(model: Path) -> dict:
        code, r = _run_cad_script(check_model, [str(model), str(path)], monkeypatch, capsys)
        assert code == 0, r
        return r

    plain, r = make("plain", str(path))
    assert "rear" in r["not_in_model"] and "y = 0" in r["placement"]
    r = check(plain)
    assert r["result"] == "pass" and any("not in the model" in t for t in r["not_compared"])

    cable, r = make("cable", str(path), "--with-cable")
    assert r["valid_solid"] and r["size_mm"][1] > 250
    r = check(cable)
    assert r["result"] == "pass", r
    assert any("plug" in t for t in r["compared"]) and any("cable" in t for t in r["not_compared"])
    added, _ = make("added", str(path), "--with-cable", "--add-to", str(plain))
    assert check(added)["result"] == "pass"

    spec = json.loads((tmp_path / "cable_spec.json").read_text(encoding="utf-8"))
    for name, change, reason in (
        ("front", {"face": "front"}, "front face, but in the images"),
        ("high", {"y": 38.0}, "centered at"),
        ("thin", {"plug_width": 11.0, "plug_height": 11.0}, "wide"),
    ):
        wrong = json.loads(json.dumps(spec))
        wrong["features"][-1] |= change
        file = tmp_path / f"{name}.json"
        file.write_text(json.dumps(wrong), encoding="utf-8")
        r = check(make(name, str(file))[0])
        assert r["result"] == "fail" and reason in r["reason"], (name, r)


def test_a_part_that_is_not_in_the_images_fails(tmp_path, monkeypatch, capsys):
    path = tmp_path / "m.json"
    path.write_text(json.dumps(_with_images(_measured(), tmp_path) | {"attached": None}), encoding="utf-8")
    code, err = _run_cad_script(create_cad, [str(path), "--with-cable", "--output", str(tmp_path / "a.step")], monkeypatch, capsys)
    assert code == 1 and "ask the user" in err
    spec = create_cad.from_measurement(json.loads(path.read_text(encoding="utf-8")))
    spec["measured_from"] = str(path)
    spec["features"].append({"type": "boss", "face": "left", "x": 60, "y": 15, "diameter": 12, "depth": 20})
    file = tmp_path / "s.json"
    file.write_text(json.dumps(spec), encoding="utf-8")
    code, err = _run_cad_script(create_cad, [str(file), "--output", str(tmp_path / "b.step")], monkeypatch, capsys)
    assert code == 0, err
    code, r = _run_cad_script(check_model, [str(tmp_path / "b.step"), str(path)], monkeypatch, capsys)
    assert code == 0 and r["result"] == "fail" and "left face" in r["reason"]


def test_a_finished_measurement_is_only_scaled_when_the_width_becomes_known(tmp_path, monkeypatch):
    m = _with_images(_measured(), tmp_path) | {"attached": _PLUG, "scale": "unknown", "base": {"inset": 3.0, "height": 6.0}}
    path, out = tmp_path / "m.json", tmp_path / "real.json"
    path.write_text(json.dumps(m), encoding="utf-8")
    monkeypatch.setattr(_common, "ask", lambda *a: pytest.fail("the LLM must not be asked"))
    monkeypatch.delenv("AGENT_SRC_DIR", raising=False)
    measure_box.run(argparse.Namespace(images=[str(path)], width_mm=25.0, output=str(out), object=None, mark=None))
    new = json.loads(out.read_text(encoding="utf-8"))
    assert new["scale"] == "real" and new["dimensions"] == {"width": 25.0, "depth": 30.0, "height_rear": 12.5, "height_front": 7.5}
    assert new["attached"]["length"] == 10 and new["attached"]["face"] == "rear" and new["base"]["inset"] == 0.75
    corner = np.array([[50.0, 120.0, 0.0]])
    assert views_module.project(corner / 4, new["views"][0]) == pytest.approx(views_module.project(corner, m["views"][0]), abs=0.01)
