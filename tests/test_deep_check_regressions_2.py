"""全体のコードチェック（3 回目）で見つけた不具合の回帰テスト（Office の描画・3D ビューア・スキル・評価）。"""

from __future__ import annotations

import importlib
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from evals import skill_lab_sim
from evals.case_schema import parse_case
from src.cad.analysis import crease_normals
from src.cad.stl_reader import group_planar_regions
from src.cad.topology import find_local_axes
from src.tools import cad_viewer
from src.vector_db import render as vdb_render

_ROOT = Path(__file__).resolve().parent.parent
_SKILLS = _ROOT / "skills"


def _load(path: Path, monkeypatch, *paths: Path):
    """スキルのスクリプトを、ほかのスキルの同名のモジュールと混ざらない名前で読む。"""
    for p in (path.parent, *paths):
        monkeypatch.syspath_prepend(str(p))
    monkeypatch.delitem(sys.modules, "_common", raising=False)
    spec = importlib.util.spec_from_file_location(f"_deep2_{path.parent.parent.name}_{path.stem}".replace("-", "_"), path)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    sys.modules.pop("_common", None)  # monkeypatch で消すと、テストの後に戻されて他のテストへ残る
    return module


# --- 利用者が開いている PowerPoint を終了しない ---


class _FakePowerPoint:
    def __init__(self, user_presentations: int, on_open=None) -> None:
        self.Visible = -1 if user_presentations else 0
        self.count = user_presentations
        self.DisplayAlerts = 2
        self.quit = 0
        self.on_open = on_open
        self.Presentations = self

    @property
    def Count(self) -> int:
        return self.count

    def Open(self, *args, **kwargs):
        self.count += 1
        if self.on_open:
            self.on_open(self)

        def close():
            self.count -= 1

        return SimpleNamespace(SaveAs=lambda path, fmt: Path(path).write_bytes(b"%PDF"), Close=close)

    def Quit(self) -> None:
        self.quit += 1


def _open_by_user(app: _FakePowerPoint) -> None:
    app.Visible, app.count = -1, app.count + 1


@pytest.mark.parametrize("skill", ["pptx-render", "docx-render", "excel-render"])
@pytest.mark.parametrize(
    ("user", "on_open", "quit_count", "recorded", "alerts"),
    [(0, None, 1, 1, 1), (1, None, 0, 0, 2), (0, _open_by_user, 0, 1, 1)],
    ids=["started_by_us", "already_open", "opened_while_rendering"],
)
def test_render_keeps_the_users_powerpoint_open(tmp_path, monkeypatch, skill, user, on_open, quit_count, recorded, alerts):
    render = _load(_SKILLS / skill / "scripts" / "_render.py", monkeypatch, _SKILLS / "office_shared")
    app = _FakePowerPoint(user, on_open)
    pids = []
    # 本物の win32com は読み込まない（読み込んだままにすると、偽物に差し替えるほかのテストが実物の Office を起動する）。
    client = SimpleNamespace(DispatchEx=lambda prog_id: app)
    monkeypatch.setitem(sys.modules, "win32com", SimpleNamespace(client=client))
    monkeypatch.setitem(sys.modules, "win32com.client", client)
    monkeypatch.setitem(sys.modules, "pythoncom", SimpleNamespace(CoInitialize=lambda: None, CoUninitialize=lambda: None))
    monkeypatch.setattr(importlib.import_module("excel_common"), "record_excel_pid", lambda path, a: pids.append(1))
    monkeypatch.setenv("AGENT_DEFAULT_WORKDIR", str(tmp_path))
    source = tmp_path / "a.pptx"
    source.write_bytes(b"PK")
    result = render._convert_office_to_pdf(source, "pptx", "t")
    pdf_path = result if isinstance(result, Path) else result[0][0][1]  # excel-render だけシートごとの一覧を返す
    assert pdf_path.is_file()
    assert (app.quit, len(pids), app.DisplayAlerts) == (quit_count, recorded, alerts)


def test_vector_db_keeps_the_users_powerpoint_open(monkeypatch):
    monkeypatch.setattr(vdb_render, "_find_process", lambda name: 4242)
    mine, users = _FakePowerPoint(0), _FakePowerPoint(1)
    for app in (mine, users):
        vdb_render._quit("PowerPoint.Application", app)
    assert (mine.quit, users.quit) == (1, 0)
    # 時間切れ・停止で強制終了する相手にもしない
    assert vdb_render._app_pid("PowerPoint.Application", mine) == 4242
    assert vdb_render._app_pid("PowerPoint.Application", users) is None


def test_excel_render_names_the_sheets_without_an_image(tmp_path, monkeypatch):
    render = _load(_SKILLS / "excel-render" / "scripts" / "_render.py", monkeypatch, _SKILLS / "office_shared")
    monkeypatch.setattr(render, "_convert_office_to_pdf", lambda *a: ([("A", tmp_path / "a.pdf")], {"A": 1.0, "Empty": 1.0}))
    monkeypatch.setattr(render, "_render_pdf_to_images", lambda *a: [])
    result = render.render_office_file(tmp_path / "a.xlsx", "excel")
    assert "sheet Empty could not" in result["warnings"][0]


# --- 3D ビューア ---


def test_overlapping_lines_do_not_hang_the_local_axis_search():
    edges: list[dict] = []

    def line(p, q, pieces=1, copies=1):
        p, q = np.array(p, float), np.array(q, float)
        for i in range(pieces):
            for _ in range(copies):
                s, t = p + (q - p) * i / pieces, p + (q - p) * (i + 1) / pieces
                edges.append({"id": len(edges), "geomType": "LINE", "start": s.tolist(), "end": t.tolist()})

    line((0, 0, 0), (100, 0, 0), pieces=25, copies=2)
    line((0, 0, 0), (0, 200, 0))
    line((0, 0, 0), (0, 0, 300))
    started = time.monotonic()
    axes = find_local_axes(edges)
    assert time.monotonic() - started < 20
    assert axes and axes[0]["origin"] == [0, 0, 0]
    assert len(axes[0]["edges"]) == 27


def test_stl_with_only_collapsed_or_duplicated_triangles():
    tri = [[0, 0, 0], [1, 0, 0], [0, 1, 0]]
    for triangles in ([[[0, 0, 0]] * 3], [tri, tri]):
        assert group_planar_regions(np.array(triangles, dtype=np.float32)).boundaries is not None


def test_crease_normals_of_a_vertex_with_many_triangles(monkeypatch):
    rng = np.random.default_rng(0)
    n = 40
    face_n = rng.normal(size=(n, 3))
    face_n /= np.linalg.norm(face_n, axis=1)[:, None]
    corners = np.stack([np.zeros(n, int), np.arange(1, n + 1), np.arange(2, n + 2)], axis=1)
    args = (face_n, rng.random(n) + 0.1, corners, np.zeros((n + 2, 3)))
    expected = crease_normals(*args)
    monkeypatch.setattr("src.cad.analysis._CREASE_CHUNK", 10)
    assert np.allclose(crease_normals(*args), expected)


def _dxf(tmp_path: Path, draw):
    pytest.importorskip("cadquery")
    ezdxf = pytest.importorskip("ezdxf")
    import cadquery as cq

    from src.cad.export_mesh import _load_dxf

    doc = ezdxf.new()
    draw(doc, doc.modelspace())
    path = tmp_path / "a.dxf"
    doc.saveas(path)
    out = {}
    for part in _load_dxf(str(path)):
        shape = cq.Shape.cast(part.shape)
        box = shape.BoundingBox()
        out[part.name] = (len(shape.Edges()), [round(v, 3) for v in (box.xmin, box.ymin, box.xmax, box.ymax)])
    return out


def test_dxf_block_references_are_opened(tmp_path):
    def draw(doc, msp):
        block = doc.blocks.new("B")
        block.add_line((0, 0), (1, 0))
        block.add_circle((0, 0), 1, dxfattribs={"layer": "IN"})
        msp.add_blockref("B", (10, 0), dxfattribs={"layer": "L1", "xscale": 2, "yscale": 2})
        msp.add_blockref("MISSING", (0, 0))

    parts = _dxf(tmp_path, draw)
    assert parts["L1"] == (1, [10, 0, 12, 0])
    assert parts["IN"][1] == [8, -2, 12, 2]


def test_dxf_arcs_drawn_from_the_back_are_not_mirrored(tmp_path):
    parts = _dxf(tmp_path, lambda doc, msp: msp.add_arc((5, 0), 1, 0, 90, dxfattribs={"extrusion": (0, 0, -1)}))
    (edges, box), = parts.values()
    assert edges == 1 and box == [-6, 0, -5, 1]


def test_dxf_spline_with_only_fit_points(tmp_path):
    parts = _dxf(tmp_path, lambda doc, msp: msp.add_spline([(0, 0), (1, 2), (3, 1)]))
    (edges, box), = parts.values()
    assert edges == 1 and box[0] <= 0 and box[2] >= 3


def test_viewer_alignment_is_judged_by_the_current_state():
    def state(method):
        model = cad_viewer._CompareState(number=0, transform=None, initial_transform=None, alignment={"method": method})
        return cad_viewer._AlignState(data={}, thread_id="t", workdir=Path("."), tolerance=0.1, models=[model])

    assert cad_viewer._is_aligned("bestfit", None) and not cad_viewer._is_aligned("none", None)
    assert cad_viewer._is_aligned("none", state("bestfit"))  # 合わせた位置で保存したデータを開いた
    assert not cad_viewer._is_aligned("bestfit", state("none"))  # 開いた後にリセットした


# --- スキル ---


@pytest.mark.parametrize("module", ["office_shared/docx_common", "office_shared/excel_common", "office_shared/pptx_common", "pdf-tools/scripts/_common"])
@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16"])
def test_skill_text_files_with_a_bom(tmp_path, monkeypatch, module, encoding):
    common = _load(_SKILLS / f"{module}.py", monkeypatch, _SKILLS / "office_shared")
    path = tmp_path / "a.json"
    path.write_bytes('{"題": "見出し"}'.encode(encoding))
    assert json.loads(common.read_text_with_fallback(path)) == {"題": "見出し"}


def test_vba_line_numbers_do_not_break_block_matching(monkeypatch):
    ops = _load(_SKILLS / "excel-vba-edit" / "scripts" / "_vba_ops.py", monkeypatch, _SKILLS / "office_shared")
    assert ops._split_statements("10 For i = 1 To 3") == ["For i = 1 To 3"]
    assert ops._split_statements("20 x = 1: Next i") == ["x = 1", "Next i"]


def test_skill_creator_frontmatter_end_with_trailing_space(monkeypatch):
    common = _load(_SKILLS / "skill-creator" / "scripts" / "_common.py", monkeypatch)
    assert common.parse_frontmatter("---\nname: a\n--- \nbody\n")["name"] == "a"


def test_aggregate_results_rejects_a_list_of_non_objects(tmp_path):
    path = tmp_path / "r.json"
    path.write_text("[1, 2]", encoding="utf-8-sig")
    env = {k: v for k, v in os.environ.items() if k != "AGENT_SRC_DIR"} | {"PYTHONIOENCODING": "utf-8"}
    script = _SKILLS / "skill-creator" / "scripts" / "aggregate_results.py"
    proc = subprocess.run(
        [sys.executable, str(script), "--name", "x", "--input", f"a={path}"], capture_output=True, text=True, encoding="utf-8", env=env, timeout=60
    )
    assert proc.returncode != 0
    assert "Not a results.json" in proc.stdout + proc.stderr and "Traceback" not in proc.stderr


# --- 評価 ---

_CASE = "id: a\ntarget: t\nturns: [hi]\n"


def test_eval_expectation_written_as_a_single_string():
    case = parse_case(_CASE + "expect:\n  response_contains: 合計\n  response_not_contains: [100]\n", Path("a.yaml"))
    assert case.expect.response_contains == ["合計"] and case.expect.response_not_contains == ["100"]


@pytest.mark.parametrize("bad", ["expect:\n  tool_call_args_contains: [x]\n", "expect: [\n"])
def test_broken_eval_case_is_a_value_error(bad):
    with pytest.raises(ValueError, match="a.yaml"):
        parse_case(_CASE + bad, Path("a.yaml"))


def test_skill_lab_sim_does_not_delete_an_unrelated_folder(tmp_path, monkeypatch):
    root = tmp_path / "work"
    root.mkdir()
    (root / "report.txt").write_text("keep", encoding="utf-8")
    monkeypatch.setattr(skill_lab_sim, "setup", lambda *a, **k: pytest.fail("must stop before setup"))
    monkeypatch.setattr(sys, "argv", ["skill_lab_sim", "--root", str(root)])
    with pytest.raises(SystemExit):
        skill_lab_sim.main()
    assert (root / "report.txt").read_text(encoding="utf-8") == "keep"
