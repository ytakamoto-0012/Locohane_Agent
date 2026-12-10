"""面の法線（表裏）の反転とそろえ（src/cad/normals.py）と、反転した面の書き出し（src/cad/export_model.py）のテスト。"""

from __future__ import annotations

import base64

import numpy as np
import pytest

from src.cad.mesh_data import apply_view_edits, stl_to_viewer_data
from src.cad.normals import flip_viewer_faces, normal_flips, unify_flips
from src.cad.step_xcaf import write_schema_id


def _box_stl(path, flip_quads=()):
    v = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1]], float) * 10
    quads = [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)]
    tris = []
    for i, (a, b, c, d) in enumerate(quads):
        t = [(a, b, c), (a, c, d)]
        tris += [(x, z, y) for x, y, z in t] if i in flip_quads else t
    p = v[np.array(tris)].astype("<f4")
    rec = np.zeros(len(p), dtype=[("n", "<f4", (3,)), ("v", "<f4", (3, 3)), ("a", "<u2")])
    rec["v"] = p
    path.write_bytes(b" " * 80 + np.array([len(p)], "<u4").tobytes() + rec.tobytes())
    return path


def test_unify_turns_a_reversed_face_of_a_closed_mesh_outward(tmp_path) -> None:
    data = stl_to_viewer_data(_box_stl(tmp_path / "box.stl", flip_quads=(1,)), max_triangles=1000)
    # 上の面（z = 10）だけが内向き（法線 -Z）。
    inward_top = next(i for i, f in enumerate(data["faces"]) if f["center"][2] == 10)
    assert data["faces"][inward_top]["normal"] == [0.0, 0.0, -1.0]
    assert unify_flips(data) == [inward_top]
    flip_viewer_faces(data, unify_flips(data))
    assert unify_flips(data) == [] and normal_flips(data) == {inward_top}
    assert data["faces"][inward_top]["normal"] == [0.0, 0.0, 1.0]
    assert unify_flips(data, [inward_top]) == []
    # 基準の面を内向きにしてから合わせると、基準の面は変えず、ほかのすべての面を反転する。
    flip_viewer_faces(data, [inward_top])
    assert unify_flips(data, [inward_top]) == sorted(set(range(len(data["faces"]))) - {inward_top})


def test_flip_reverses_triangles_normals_and_curvature(tmp_path) -> None:
    data = stl_to_viewer_data(_box_stl(tmp_path / "box.stl"), max_triangles=1000)
    before_idx = np.frombuffer(base64.b64decode(data["mesh"]["indices"]), "<u4").reshape(-1, 3).copy()
    before_n = np.frombuffer(base64.b64decode(data["analysis"]["normals"]), "<i2").reshape(-1, 3).copy()
    normal = list(data["faces"][2]["normal"])
    assert flip_viewer_faces(data, [2, 2, 99]) == [2]
    start, count = data["mesh"]["faceRanges"][2]
    idx = np.frombuffer(base64.b64decode(data["mesh"]["indices"]), "<u4").reshape(-1, 3)
    assert (idx[start : start + count] == before_idx[start : start + count][:, [0, 2, 1]]).all()
    assert (idx[:start] == before_idx[:start]).all()
    verts = np.unique(idx[start : start + count])
    n = np.frombuffer(base64.b64decode(data["analysis"]["normals"]), "<i2").reshape(-1, 3)
    assert (n[verts] == -before_n[verts]).all()
    assert data["faces"][2]["normal"] == [-x + 0.0 for x in normal]
    # 保存（apply_view_edits）しても反転した面の一覧は残る。もう一度反転すると外れる。
    assert apply_view_edits(data, face_colors={}, part_colors={})["edits"]["normal_flips"] == [2]
    flip_viewer_faces(data, [2])
    assert normal_flips(data) == set()


def test_auto_step_schema_defaults_to_ap214() -> None:
    assert write_schema_id("auto", None) == 4
    assert write_schema_id("auto", "AP214") == 4
    assert write_schema_id("auto", "AP242") == 5
    assert write_schema_id("auto", "AP203 ed2") == 3
    assert write_schema_id("AP242", None) == 5


def test_reversed_faces_are_written_to_step_and_iges(tmp_path) -> None:
    cq = pytest.importorskip("cadquery")
    from src.cad.export_mesh import Options, cad_file_to_viewer_data
    from src.cad.export_model import export_model

    box = cq.Workplane().box(10, 10, 10).val()
    tray = cq.Shell.makeShell([f for f in box.Faces() if f.Center().z < 4])
    assy = cq.Assembly(name="open")
    assy.add(tray, name="tray", color=cq.Color(0, 0, 1, 1))
    src = tmp_path / "open.step"
    assy.export(str(src))
    for fmt, suffix, reader in (("step", ".step", "STEP"), ("iges", ".igs", "IGES")):
        data = cad_file_to_viewer_data(src, "STEP", Options())
        n = len(data["faces"])
        flip_viewer_faces(data, list(range(n)))
        flipped_normals = sorted(tuple(f["normal"]) for f in data["faces"])
        edited = apply_view_edits(data, face_colors={}, part_colors={})
        edited["exportOptions"] = {"step_write_schema": "auto", "format": fmt}
        out = tmp_path / f"out{suffix}"
        notes = export_model(edited, out)
        assert f"{n} face(s) are written with their normals reversed." in notes
        if fmt == "step":
            assert "Written as STEP AP214." in notes
        back = cad_file_to_viewer_data(out, reader, Options())
        assert sorted(tuple(f["normal"]) for f in back["faces"]) == flipped_normals
