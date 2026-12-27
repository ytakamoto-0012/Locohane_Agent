"""3d-model-create スキル（平らな面でできた物）: 架空の立体を写した画像から、輪郭の直線・円弧・穴と寸法が元どおりになることを確かめる。"""

from __future__ import annotations

import sys
from pathlib import Path

import cv2
import numpy as np
import pytest

_SKILLS = Path(__file__).resolve().parent.parent / "skills"
_path = list(sys.path)
sys.path[:0] = [str(_SKILLS / _name / "scripts") for _name in ("3d-model-create", "image-measure")]
_before = sys.modules.pop("_common", None)

import _extrude  # noqa: E402
import _fine  # noqa: E402
import _output  # noqa: E402
import _prisms  # noqa: E402

sys.path[:] = _path
sys.modules.pop("_common", None)
if _before is not None:
    sys.modules["_common"] = _before


def _traced(draw) -> list[np.ndarray]:
    """塗った絵の輪郭を、写真から取った輪郭と同じように取り出す（1 辺 100、1 画素 0.1）。"""
    im = np.zeros((1100, 1100), np.uint8)
    draw(im)
    phi = cv2.GaussianBlur(_fine.signed(im), (0, 0), 0.8)
    return _prisms._loops(phi, np.zeros(2), 0.1, 100.0)


def _solid(loops: list[np.ndarray], high: float = 10.0):
    return _extrude.solid([_prisms.Prism(np.eye(3), 0.0, high, loops)], 100.0)


def test_small_radii_slots_and_holes_come_back_as_exact_faces() -> None:
    import cadquery as cq

    want = cq.Workplane().rect(100, 60).extrude(10).edges("|Z").fillet(2).cut(cq.Workplane().center(40, 0).rect(30, 2).extrude(10)).cut(cq.Workplane().center(-20, 5).circle(6).extrude(10)).val()

    def draw(im: np.ndarray) -> None:
        cv2.fillPoly(im, [np.array([(70, 50), (1030, 50), (1050, 70), (1050, 630), (1030, 650), (70, 650), (50, 630), (50, 70)])], 1)
        for x, y in ((70, 70), (1030, 70), (1030, 630), (70, 630)):
            cv2.circle(im, (x, y), 20, 1, -1)
        cv2.rectangle(im, (800, 340), (1060, 360), 0, -1)
        cv2.circle(im, (350, 400), 60, 0, -1)

    got = _solid(_traced(draw))
    assert got.isValid()
    assert len(got.Faces()) == len(want.Faces())  # 直線は 1 枚の平面、角の丸みと穴は 1 枚の円筒
    assert abs(got.Volume() / want.Volume() - 1) < 0.01
    v, t = _extrude.mesh(got, 100.0, 5000)
    assert _output.closed(t) and len(t) > 3000


def test_a_wavy_outline_is_one_valid_solid() -> None:
    a = np.linspace(0, 2 * np.pi, 900, endpoint=False)
    r = 350 + 40 * np.sin(5 * a) + 25 * np.sin(13 * a + 1)
    outline = np.c_[550 + r * np.cos(a), 550 + r * np.sin(a)]
    loops = _traced(lambda im: cv2.fillPoly(im, [outline.astype(np.int32)], 1))
    got = _solid(loops)
    assert got.isValid() and len(got.Faces()) < 60
    assert abs(got.Volume() / (_extrude._area(loops[0]) * 10) - 1) < 0.005


def test_walls_that_nearly_line_up_become_one_plane() -> None:
    def box(x0, x1, y0, y1):
        c = np.array([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], float)
        return np.vstack([p + (q - p) * np.linspace(0, 1, 200, endpoint=False)[:, None] for p, q in zip(c, np.roll(c, -1, 0))])

    f = np.eye(3)
    got = _extrude.solid([_prisms.Prism(f, 0.0, 10.0, [box(0, 100, 0, 50)]), _prisms.Prism(f, 0.1, 60.0, [box(0.15, 15, 0.1, 49.9)])], 100.0)
    assert got.isValid() and len(got.Faces()) == 8  # L 字。壁に細い段が残らない


def _seen(solid, side: int = 1400) -> list[_fine.Look]:
    """solid を 8 方向から写した画像。カメラは少しずらしてある。"""
    p, t = solid.tessellate(0.05, 0.1)
    v, t = np.array([q.toTuple() for q in p]), np.array(t)
    n, c, rng, out = _output.normals(v, t), (v.max(0) + v.min(0)) / 2, np.random.default_rng(1), []
    for k, (a, e) in enumerate(np.radians([(10, 85), (20, 45), (110, 40), (200, 45), (290, 40), (65, 12), (160, 8), (250, 30)])):
        z = -np.array([np.cos(e) * np.cos(a), np.cos(e) * np.sin(a), np.sin(e)])
        x = np.cross(z, [0, 0, 1.0])
        x /= np.linalg.norm(x)
        r = np.stack([x, np.cross(z, x), z])
        m, f = -r @ (c - z * 230), side * 1.9
        q = v @ r.T + m
        uv = np.round((q[:, :2] / q[:, 2:] * f + side / 2) * 16).astype(np.int32)
        image, mask = np.full((side, side, 3), (120, 90, 60), np.uint8), np.zeros((side, side), np.uint8)
        front = np.flatnonzero(((-r.T @ m - v[t[:, 0]]) * n).sum(1) > 0)
        for i in front[np.argsort(-q[t[front], 2].mean(1))]:
            light = 0.55 + 0.45 * max(0, n[i] @ np.array([0.3, 0.2, 0.93]))
            cv2.fillConvexPoly(image, uv[t[i]], (int(240 * light), int(150 * light), int(50 * light)), cv2.LINE_8, 4)
            cv2.fillConvexPoly(mask, uv[t[i]], 1, cv2.LINE_8, 4)
        ys, xs = np.nonzero(mask)
        off = cv2.Rodrigues(rng.normal(0, 0.004, 3))[0]
        out.append(_fine.Look(k + 1, off @ r, off @ (m + r @ c) - off @ r @ c, f, mask, _fine.signed(mask), float(max(np.ptp(xs), np.ptp(ys))), image))
    return out


def test_a_plate_with_a_hole_from_pictures() -> None:
    import cadquery as cq

    want = cq.Workplane().box(60, 40, 8, centered=(True, True, False)).faces(">Z").workplane().center(-18, 0).hole(10).val().Solids()[0]
    looks = _seen(want)
    prisms, fits = _prisms.build(looks, np.array([0, 0, 4.0]), 37.0, True)
    assert fits.all() and len(prisms) == 1
    p = prisms[0]
    size = np.r_[np.ptp(p.loops[0] if len(p.loops[0]) > len(p.loops[-1]) else p.loops[-1], 0), p.high - p.low]
    long = 60 / size.max()
    got = _extrude.solid([_extrude.moved(p, np.eye(3, 4), long)], 60.0)
    assert len(got.Faces()) == len(want.Faces()) and abs(got.Volume() / want.Volume() - 1) < 0.03
    assert abs((p.high - p.low) * long - 8) < 0.25


def test_a_ball_is_left_to_the_other_ways() -> None:
    import cadquery as cq

    assert _prisms.build(_seen(cq.Workplane().sphere(25).translate((0, 0, 25)).val()), np.array([0, 0, 25.0]), 43.0, True) is None


@pytest.mark.parametrize("rough", [1.0, 4.0])
def test_simple_outline_keeps_the_place(rough) -> None:
    loops = _traced(lambda im: cv2.rectangle(im, (100, 200), (900, 700), 1, -1))
    q = _extrude.simple(loops[0], 100.0, rough)
    assert np.allclose(np.sort(np.ptp(q, 0)), [50.1, 80.1], atol=0.15)
