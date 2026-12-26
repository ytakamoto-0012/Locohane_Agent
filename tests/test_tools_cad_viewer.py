"""show_cad_viewer ツール（src/tools/cad_viewer.py）のテスト。

ビューアの表示（cl.AskElementMessage）はスタブにし、ブラウザが返す選択を差し込んで、
引数の検査・計画の承認・サブプロセスでの形の処理・戻り値の整形を確かめる。
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import struct
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

import src.tools as tools
from src import ask_relay
from src.cad.viewer_package import read_package
from src.tools import cad_viewer
from src.tools._ask_echo import ASK_TIMEOUT_MESSAGE

_THREAD = "cad-viewer-thread"
_CUBE_V = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1]], float) * 10
_CUBE_QUADS = [[0, 3, 2, 1], [4, 5, 6, 7], [0, 1, 5, 4], [2, 3, 7, 6], [1, 2, 6, 5], [3, 0, 4, 7]]
CUBE = _CUBE_V[np.array([t for q in _CUBE_QUADS for t in ([q[0], q[1], q[2]], [q[0], q[2], q[3]])])]


class _FakeUserSession:
    def __init__(self) -> None:
        self.data = {"thread_id": _THREAD}

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value):
        self.data[key] = value


class _Viewer:
    """表示されたビューア（props）を記録し、決めておいた応答を返す。"""

    def __init__(self) -> None:
        self.response: dict | None = {"submitted": True, "selected": []}
        self.shown: list[dict] = []
        self.echoed: list[str] = []
        self.removed = 0
        # 出してから消した一時的なメッセージ（「準備しています」）。
        self.notices: list[str] = []
        # 表示中に呼ぶ処理（「保存」ボタンの代わり）。props を受け取る。
        self.on_show = None
        self.on_show_result = None


_viewer = _Viewer()


class _FakeCustomElement:
    def __init__(self, name=None, props=None, **kwargs) -> None:
        self.name = name
        self.props = props

    async def remove(self) -> None:
        _viewer.removed += 1


class _FakeAskElement:
    def __init__(self, content=None, element=None, timeout=None, **kwargs) -> None:
        self.content = content
        self.element = element

    async def send(self):
        # ビューア用データは props に入らず（data_id だけ）、ブラウザが HTTP でパッケージを取りに来る。
        # ブラウザの代わりにパッケージを読み戻して "data" に入れる（パッケージの往復も確かめる）。
        props = dict(self.element.props)
        assert "data" not in props
        package = cad_viewer.viewer_package(props["data_id"])
        assert package is not None and package.thread_id == _THREAD
        props["data"] = read_package(package.path)
        _viewer.shown.append({"name": self.element.name, **props})
        if _viewer.on_show is not None:
            _viewer.on_show_result = await _viewer.on_show(props)
        return _viewer.response

    async def update(self):
        pass


class _FakeMessage:
    def __init__(self, content=None, **kwargs) -> None:
        self.content = content

    async def send(self):
        _viewer.echoed.append(self.content)
        return self

    async def remove(self):
        # 「準備しています」の一時的なメッセージは、ビューアを出す前に消す。
        _viewer.echoed.remove(self.content)
        _viewer.notices.append(self.content)


@pytest.fixture
def env(monkeypatch, tmp_path):
    global _viewer
    _viewer = _Viewer()
    session = _FakeUserSession()
    ask_relay.pending_asks.pop(_THREAD, None)
    monkeypatch.setattr(tools.cl, "user_session", session)
    monkeypatch.setattr(tools.cl, "CustomElement", _FakeCustomElement)
    monkeypatch.setattr(tools.cl, "AskElementMessage", _FakeAskElement)
    monkeypatch.setattr(tools.cl, "Message", _FakeMessage)
    workdir = tmp_path / "workdir"
    workdir.mkdir()
    monkeypatch.setattr(tools._state, "_DEFAULT_WORKDIR", workdir)
    monkeypatch.setattr(tools._state, "_PATH_MEMORY_DIR", None)
    monkeypatch.setattr(tools._state, "_SCRIPT_PYTHON", sys.executable)
    monkeypatch.setattr(tools._state, "_SCRIPT_TIMEOUT", 120)
    monkeypatch.setattr(tools._state, "_CODE_EXEC_ENABLED", True)
    monkeypatch.setattr(tools._state, "_LLM_CONFIG", None)
    session.set("plan_approved", True)
    return session


def _cube_stl(tmp_path):
    path = tmp_path / "cube.stl"
    with path.open("wb") as f:
        f.write(b" " * 80)
        f.write(struct.pack("<I", len(CUBE)))
        for tri in CUBE:
            f.write(struct.pack("<3f", 0, 0, 0) + struct.pack("<9f", *tri.ravel()) + struct.pack("<H", 0))
    return path


async def _call(**kwargs) -> str:
    return await tools.show_cad_viewer.ainvoke({"question": "面を選んでください", **kwargs})


@pytest.mark.asyncio
async def test_needs_exactly_one_of_file_or_code(env, tmp_path) -> None:
    assert (await _call()).startswith("Error: give exactly one of file_path")
    out = await _call(file_path=str(_cube_stl(tmp_path)), code="result = 1")
    assert out.startswith("Error: give exactly one of file_path")
    assert _viewer.shown == []


@pytest.mark.asyncio
async def test_the_check_against_the_images_is_shown_before_the_viewer(env, tmp_path, monkeypatch) -> None:
    """画像から作ったモデルは、照合の結果（合格・不合格・未実施）と重ねた画像を、AI が伝えなくてもチャットに出す。"""
    sent = []

    class Message(_FakeMessage):
        def __init__(self, content="", **kwargs) -> None:
            super().__init__(content=content, **kwargs)
            self.shown = (content, kwargs.get("elements") or [])

        async def send(self):
            if "画像との照合" in self.shown[0]:
                sent.append(self.shown)
            return await super().send()

    monkeypatch.setattr(tools.cl, "Message", Message)
    monkeypatch.setattr(tools.cl, "Image", lambda **kwargs: kwargs)
    model = _cube_stl(tmp_path)
    await cad_viewer._show_image_check(str(model), "")
    assert sent == []  # 画像の無い会話

    old = time.time() - 60
    os.utime(model, (old, old))
    folder = cad_viewer._resolve_exec_workdir() / "uploads" / "t1"
    folder.mkdir(parents=True)
    (folder / "a.jpg").write_bytes(b"x")
    assert await cad_viewer._show_image_check(str(model), "") == "" and sent == []  # 添付より前からあるモデル
    os.utime(model)
    assert "was not checked" in await cad_viewer._show_image_check(str(model), "")
    assert "未実施" in sent.pop()[0]
    assert "was not checked" in await cad_viewer._show_image_check("", "result = 1")
    sent.clear()

    picture = tmp_path / "cube_check.png"
    picture.write_bytes(b"x")
    check = {
        "result": "pass", "gap_percent": 0.47, "limit_percent": 0.7, "not_compared": ["the cable"], "output_path": str(picture),
        "model_sha256": hashlib.sha256(model.read_bytes()).hexdigest(),
    }
    sidecar = tmp_path / "cube_check.json"
    sidecar.write_text(json.dumps(check), encoding="utf-8")
    assert await cad_viewer._show_image_check(str(model), "") == ""
    text, elements = sent.pop()
    assert "合格" in text and "0.47%" in text and "the cable" in text and len(elements) == 1
    sidecar.write_text(json.dumps(check | {"result": "fail", "reason": "too tall"}), encoding="utf-8")
    assert "FAILED" in await cad_viewer._show_image_check(str(model), "")
    text, elements = sent.pop()
    assert "不合格" in text and "too tall" in text and len(elements) == 1
    # 照合した後に作り直したモデルに、前の合格を使わない
    sidecar.write_text(json.dumps(check), encoding="utf-8")
    model.write_bytes(model.read_bytes() + b" ")
    assert "was not checked" in await cad_viewer._show_image_check(str(model), "")


@pytest.mark.asyncio
async def test_viewer_needs_an_approved_plan(env, tmp_path) -> None:
    """ビューアの AI が書き込み・スキルを使うので、ファイルを見せるだけでもビューアは計画の承認の後だけ開く。"""
    env.set("plan_approved", False)
    for kwargs in ({"code": "import cadquery as cq\nresult = cq.Workplane().box(1, 1, 1)"}, {"file_path": str(_cube_stl(tmp_path))}):
        out = await _call(**kwargs)
        assert out.startswith("Error: the 3D viewer opens only after the plan has been approved")
        assert "approve_plan" in out
    assert _viewer.shown == []


@pytest.mark.asyncio
async def test_code_is_refused_when_code_execution_is_disabled(env, monkeypatch) -> None:
    monkeypatch.setattr(tools._state, "_CODE_EXEC_ENABLED", False)
    env.set("plan_approved", True)
    out = await _call(code="result = 1")
    assert "code_execution_enabled=false" in out


@pytest.mark.asyncio
async def test_unsupported_and_missing_files(env, tmp_path) -> None:
    obj = tmp_path / "a.obj"
    obj.write_text("v 0 0 0\n", encoding="ascii")
    assert "unsupported file type '.obj'" in await _call(file_path=str(obj))
    assert (await _call(file_path=str(tmp_path / "none.step"))).startswith("Error: the file does not exist")


@pytest.mark.asyncio
async def test_stl_selection_is_validated_and_returned_with_geometry(env, tmp_path) -> None:
    _viewer.response = {
        "submitted": True,
        "selected": [
            {"kind": "face", "id": 1},
            {"kind": "edge", "id": 0},
            {"kind": "face", "id": 1},  # 重複
            {"kind": "vertex", "id": 0},  # STL には頂点が無い
            {"kind": "face", "id": 999},  # 範囲外
            {"kind": "face", "id": True},  # 型違い
        ],
    }
    out = json.loads(await _call(file_path=str(_cube_stl(tmp_path))))
    shown = _viewer.shown[0]
    assert shown["name"] == "CadViewer"
    assert shown["select"] == ["face", "edge"]
    assert shown["data"]["stats"]["faces"] == 6
    assert out["status"] == "confirmed"
    # ブラウザへ送ったパッケージは、答えを受け取ったら消え、データ ID も使えなくなる。
    assert cad_viewer._VIEWER_PACKAGES == {}
    assert list(tmp_path.rglob("*.lcvd")) == []
    assert out["selected_count"] == 2
    assert out["selected_by_kind"] == {"face": 1, "edge": 1}
    assert out["model"]["format"] == "STL"
    assert out["model"]["counts"]["faces"] == 6
    assert "planar regions of the STL mesh" in out["id_note"]
    # 三角形の数を理由に「読めない」と断らせず、戻り値に無い値は explore サブエージェントへ委譲させる。
    assert "never tell the user that the STL or its data cannot be read" in out["id_note"]
    assert "agent_type explore" in out["id_note"] and "json_query" in out["id_note"]
    # 選んだ要素の一覧（ID も）は戻り値に入れず、選択結果のファイル（@N）にだけ書く。
    assert "selected" not in out
    assert "PLANE" not in json.dumps(out)
    assert out["selection_file"] in out["how_to_read"]
    sel_files = list(tools._state._DEFAULT_WORKDIR.glob("_tmp_*/cad_selection_*.json"))
    assert len(sel_files) == 1
    # このテストでは @N を登録しない（_PATH_MEMORY_DIR=None）ので、パスそのものが返る。
    assert out["selection_file"] == str(sel_files[0])
    detail = json.loads(sel_files[0].read_text(encoding="utf-8"))
    assert [(s["kind"], s["id"]) for s in detail["selected"]] == [("face", 1), ("edge", 0)]
    assert detail["selected"][0]["geomType"] == "PLANE" and "center" in detail["selected"][0]
    assert detail["viewer_data"] == out["viewer_data"]
    # チャットには種類ごとの件数だけ残す（一つずつの ID は選択結果の JSON にある）。
    assert _viewer.echoed and "#" not in _viewer.echoed[0]
    assert "1" in _viewer.echoed[0]
    # ビューア（数 MB になりうるデータを持つ要素）は答えを受け取ったら消す。
    assert _viewer.removed == 1
    # 形を読んでいる間は「準備しています」と出し、ビューアを出す前に消す。
    assert len(_viewer.notices) == 1


@pytest.mark.asyncio
async def test_same_file_is_shown_again_from_the_cache(env, tmp_path, monkeypatch) -> None:
    _viewer.response = {"submitted": True, "selected": []}
    stl = _cube_stl(tmp_path)
    await _call(file_path=str(stl))
    cache_dir = tools._state._DEFAULT_WORKDIR.parent / "cad_cache"
    assert len(list(cache_dir.glob("*.json"))) == 1

    real_run = cad_viewer._run

    # 2 回目は形を作り直さない（サブプロセスを動かさない）。会話の作業フォルダには別のファイルとして写す。
    async def _no_run(cmd, workdir):
        raise AssertionError("run_cad should not run on a cache hit")

    monkeypatch.setattr(cad_viewer, "_run", _no_run)
    out = json.loads(await _call(file_path=str(stl)))
    assert _viewer.shown[1]["data"]["stats"]["faces"] == 6
    assert Path(out["viewer_data"]).parent != cache_dir
    assert len(list(tools._state._DEFAULT_WORKDIR.glob("_tmp_*/cad_view_*.json"))) == 2

    # ファイルが変われば作り直す。
    st = stl.stat()
    os.utime(stl, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
    ran: list[str] = []

    async def _count_run(cmd, workdir, *args):
        ran.append(cmd[1])
        return await real_run(cmd, workdir, *args)

    monkeypatch.setattr(cad_viewer, "_run", _count_run)
    await _call(file_path=str(stl))
    assert len(ran) == 1


@pytest.mark.asyncio
async def test_cache_is_not_used_when_disabled(env, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(cad_viewer, "_cache_settings", lambda: (tmp_path / "cad_cache", 0))
    _viewer.response = {"submitted": True, "selected": []}
    await _call(file_path=str(_cube_stl(tmp_path)))
    assert not (tmp_path / "cad_cache").exists()


@pytest.mark.asyncio
async def test_select_sets_the_initial_kind_but_keeps_every_kind(env, tmp_path) -> None:
    # AI が select で絞っても、ボタンはモデルが持つ種類をすべて出し、select の先頭で開く。
    _viewer.response = {"submitted": True, "selected": [{"kind": "edge", "id": 0}]}
    out = json.loads(await _call(file_path=str(_cube_stl(tmp_path)), select=["edge"]))
    assert _viewer.shown[0]["select"] == ["face", "edge"] and _viewer.shown[0]["initial_kind"] == "edge"
    assert out["selected_count"] == 1 and out["selected_by_kind"] == {"edge": 1}


@pytest.mark.asyncio
async def test_no_selection_writes_no_file(env, tmp_path) -> None:
    _viewer.response = {"submitted": True, "selected": []}
    out = json.loads(await _call(file_path=str(_cube_stl(tmp_path)), select=["face"]))
    assert _viewer.shown[0]["initial_kind"] == "face"
    assert out["selected_count"] == 0 and out["selected_by_kind"] == {}
    # 何も選ばなければ選択結果のファイルは作らない。
    assert "selection_file" not in out
    assert not list(tools._state._DEFAULT_WORKDIR.glob("_tmp_*/cad_selection_*.json"))


@pytest.mark.asyncio
async def test_return_value_size_does_not_grow_with_the_selection(env, tmp_path) -> None:
    _viewer.response = {"submitted": True, "selected": [{"kind": "face", "id": 0}]}
    one = await _call(file_path=str(_cube_stl(tmp_path)))
    _viewer.response = {
        "submitted": True,
        "selected": [{"kind": "face", "id": i} for i in range(6)] + [{"kind": "edge", "id": i} for i in range(12)],
        "colors": {"faces": {str(i): "#ff0000" for i in range(6)}, "parts": {}},
    }
    many = await _call(file_path=str(_cube_stl(tmp_path)))
    out = json.loads(many)
    assert out["selected_count"] == 18 and out["selected_by_kind"] == {"face": 6, "edge": 12}
    assert out["color_change_count"] == 6 and "color_changes" not in out
    # 要素の数が増えても、戻り値は件数・説明の分しか増えない（要素ごとの項目を持たない）。
    assert len(many) - len(one) < 600
    sel_file = max(tools._state._DEFAULT_WORKDIR.glob("_tmp_*/cad_selection_*.json"), key=lambda p: p.stat().st_mtime_ns)
    detail = json.loads(sel_file.read_text(encoding="utf-8"))
    assert len(detail["selected"]) == 18 and len(detail["color_changes"]) == 6


@pytest.mark.asyncio
async def test_color_changes_are_validated_and_written(env, tmp_path) -> None:
    _viewer.response = {
        "submitted": True,
        "selected": [],
        "colors": {
            "faces": {"2": "#FF0000", "3": "red", "999": "#00ff00", "x": "#00ff00"},
            "parts": {"0": "#00ff00"},  # STL には部品が無い
        },
    }
    out = json.loads(await _call(file_path=str(_cube_stl(tmp_path))))
    assert out["selected_count"] == 0
    assert out["color_change_count"] == 1
    assert "color_changes" not in out
    # 選んだ要素が無くても、色の変更はファイルに書く。
    sel_file = next(tools._state._DEFAULT_WORKDIR.glob("_tmp_*/cad_selection_*.json"))
    assert json.loads(sel_file.read_text(encoding="utf-8"))["color_changes"] == [{"kind": "face", "id": 2, "from": None, "to": "#ff0000"}]
    assert "1" in _viewer.echoed[0]


@pytest.mark.asyncio
async def test_save_button_writes_the_edited_view(env, tmp_path) -> None:
    payload = {"colors": {"faces": {"1": "#00ff00"}, "parts": {}}, "hidden_parts": [5, "x"], "visible": {"edge": False}}

    async def press_save(props):
        first = await cad_viewer.save_viewer_edits({"save_id": props["save_id"], **payload})
        # 同じビューアでもう一度保存すると、同じファイルを上書きする。
        second = await cad_viewer.save_viewer_edits({"save_id": props["save_id"], **payload})
        return first, second

    _viewer.on_show = press_save
    _viewer.response = {"submitted": True, "selected": [{"kind": "face", "id": 1}], **payload}
    out = json.loads(await _call(file_path=str(_cube_stl(tmp_path))))
    first, second = _viewer.on_show_result
    assert first["ok"] and second["ok"] and first["path"] == second["path"]
    # 「保存」は 3D モデル（STL なら色付き STL）を書き出す。
    saved = list(tools._state._DEFAULT_WORKDIR.glob("_tmp_*/cube_edited_*.stl"))
    assert len(saved) == 1 and str(saved[0]) == first["path"]
    assert any(first["token"] in n for n in out["notes"])
    from src.cad.stl_reader import read_stl

    stl = read_stl(saved[0])
    assert len(stl.triangles) == 12 and stl.color_format == "viscam"
    assert int(stl.colored.sum()) == 2 and tuple(stl.colors[stl.colored][0]) == (0, 255, 0)
    # 書き出したモデルはそのまま開き直せて、変えた色が付いている。
    _viewer.on_show = None
    _viewer.response = {"submitted": True, "selected": []}
    await _call(file_path=str(saved[0]))
    assert [f["color"] for f in _viewer.shown[-1]["data"]["faces"] if f.get("color")] == ["#00ff00"]
    # 色・表示を変えて確定したので、変更を反映したビューア用データが自動で保存され、viewer_data になっている。
    auto = list(tools._state._DEFAULT_WORKDIR.glob("_tmp_*/cad_view_edited_*.json"))
    assert len(auto) == 1 and out["viewer_data"] == str(auto[0])
    data = json.loads(auto[0].read_text(encoding="utf-8"))
    assert data["faces"][1]["color"] == "#00ff00"
    assert data["viewState"] == {"hiddenParts": [], "visible": {"edge": False}}  # STL に部品 5 は無い
    # 書き出しの指示に使った JSON は残さない。
    assert not list(tools._state._DEFAULT_WORKDIR.glob("_tmp_*/cad_export_*.json"))
    # ビューアを閉じた後の保存は受け付けない。
    assert not (await cad_viewer.save_viewer_edits({"save_id": _viewer.shown[0]["save_id"]}))["ok"]
    assert not (await cad_viewer.save_viewer_edits({"save_id": "unknown"}))["ok"]


@pytest.mark.asyncio
async def test_instruction_is_returned_with_the_selection(env, tmp_path) -> None:
    _viewer.response = {"submitted": True, "selected": [{"kind": "face", "id": 1}], "message": "  この面に穴を開けて \n"}
    out = json.loads(await _call(file_path=str(_cube_stl(tmp_path))))
    assert list(out)[:2] == ["status", "user_instruction"]
    assert out["user_instruction"] == "この面に穴を開けて"
    assert out["selected_count"] == 1
    # チャットにも指示が残る。
    assert "この面に穴を開けて" in _viewer.echoed[0]

    assert "next_step" not in out

    _viewer.response = {"submitted": True, "selected": [], "message": 123}
    out = json.loads(await _call(file_path=str(_cube_stl(tmp_path))))
    assert "user_instruction" not in out


def _png_data_url() -> str:
    import base64
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (8, 6), (200, 30, 30)).save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


async def _call_with_artifact(**kwargs):
    """ToolCall の形で呼ぶ（content_and_artifact の artifact も受け取る）。"""
    msg = await tools.show_cad_viewer.ainvoke(
        {"type": "tool_call", "id": "call_1", "name": "show_cad_viewer", "args": {"question": "面を選んでください", **kwargs}}
    )
    return msg.content, msg.artifact


@pytest.mark.asyncio
async def test_screenshot_is_saved_and_shown_with_an_instruction(env, tmp_path) -> None:
    _viewer.response = {"submitted": True, "selected": [{"kind": "face", "id": 1}], "message": "この面に穴を開けて", "screenshot": _png_data_url()}
    content, artifact = await _call_with_artifact(file_path=str(_cube_stl(tmp_path)))
    out = json.loads(content)
    # ビューアには撮る画面の大きさを渡す。
    assert _viewer.shown[0]["screenshot_long_side"] == 512
    shots = list(tools._state._DEFAULT_WORKDIR.glob("_tmp_*/cad_screenshot_*.png"))
    assert len(shots) == 1
    assert shots[0].read_bytes().startswith(b"\x89PNG")
    assert out["screenshot"] == str(shots[0])
    assert artifact["image_url"].startswith("data:image/png;base64,")
    assert str(shots[0]) in artifact["ref"]


@pytest.mark.asyncio
async def test_screenshot_is_ignored_without_an_instruction_or_when_invalid(env, tmp_path) -> None:
    stl = _cube_stl(tmp_path)
    # 指示が無ければ、画面が届いても保存・表示しない。
    _viewer.response = {"submitted": True, "selected": [{"kind": "face", "id": 1}], "message": " ", "screenshot": _png_data_url()}
    content, artifact = await _call_with_artifact(file_path=str(stl))
    assert "image_url" not in (artifact or {}) and "screenshot" not in json.loads(content)
    # PNG でないものは受け付けない（選択と指示はそのまま返す）。
    _viewer.response = {"submitted": True, "selected": [], "message": "見て", "screenshot": "data:image/png;base64,QUJD"}
    content, artifact = await _call_with_artifact(file_path=str(stl))
    out = json.loads(content)
    assert artifact is None and "screenshot" not in out and out["user_instruction"] == "見て"
    assert not list(tools._state._DEFAULT_WORKDIR.glob("_tmp_*/cad_screenshot_*.png"))


@pytest.mark.asyncio
async def test_closing_without_instruction_ends_the_turn(env, tmp_path) -> None:
    # 利用者が「閉じる」ボタンで閉じたら（指示の欄は無い）、結果に印を付けて app.py にターンを終えさせる。
    # メインの AI が選択を求めて開いた（select を渡した）・選択があるときも同じ。
    _viewer.response = {"submitted": True, "selected": [{"kind": "face", "id": 1}], "message": "  "}
    content, artifact = await _call_with_artifact(file_path=str(_cube_stl(tmp_path)), select=["face"])
    out = json.loads(content)
    assert artifact == {cad_viewer.END_TURN_ARTIFACT_KEY: True}
    assert list(out)[:2] == ["status", "next_step"] and "this turn ended here" in out["next_step"]
    assert out["how_to_read"].startswith("Only when the task needs the details")


@pytest.mark.asyncio
async def test_handing_over_continues_the_turn(env, tmp_path) -> None:
    # ビューアの AI が閉じた（利用者が依頼の引き継ぎ・任せた指示の結果を返すのを認めた）ときは、メインの AI が続ける。
    stl = _cube_stl(tmp_path)
    _viewer.response = {"submitted": True, "selected": [{"kind": "face", "id": 1}], "message": "穴を開けて"}
    _content, artifact = await _call_with_artifact(file_path=str(stl))
    assert not (artifact or {}).get(cad_viewer.END_TURN_ARTIFACT_KEY)
    # ビューアの AI が指示を書かずに閉じたときも続ける（選んだ内容を短く報告させる）。
    _viewer.response = {"submitted": True, "selected": [{"kind": "face", "id": 1}], "closed_by_ai": True}
    content, artifact = await _call_with_artifact(file_path=str(stl))
    assert artifact is None and "do not dispatch agents" in json.loads(content)["next_step"]
    _viewer.response = {"submitted": True, "selected": [], "ai_task_done": True}
    _content, artifact = await _call_with_artifact(file_path=str(stl), viewer_ai_instruction="上から見せて", viewer_ai_return_result=True)
    assert artifact is None
    # 読み込めなかったときは利用者へ伝えるので終えない。読み込み中に閉じたときは終える。
    _viewer.response = {"submitted": False, "selected": [], "load_error": "TypeError: Failed to fetch"}
    _content, artifact = await _call_with_artifact(file_path=str(stl))
    assert artifact is None
    _viewer.response = {"submitted": False, "selected": [], "load_cancelled": True}
    _content, artifact = await _call_with_artifact(file_path=str(stl))
    assert artifact == {cad_viewer.END_TURN_ARTIFACT_KEY: True}


@pytest.mark.asyncio
async def test_save_shows_a_download_button(env, tmp_path, monkeypatch) -> None:
    sent: list[dict] = []

    class _Msg(_FakeMessage):
        def __init__(self, content=None, **kwargs) -> None:
            super().__init__(content, **kwargs)
            sent.append({"content": content, **kwargs})

    monkeypatch.setattr(tools.cl, "Message", _Msg)
    monkeypatch.setattr(tools.cl, "File", lambda name=None, path=None, **kw: SimpleNamespace(name=name, path=path))

    async def press_save(props):
        await cad_viewer.save_viewer_edits({"save_id": props["save_id"], "colors": {"faces": {"1": "#00ff00"}}})
        await cad_viewer.save_viewer_edits({"save_id": props["save_id"], "colors": {"faces": {"1": "#0000ff"}}})

    _viewer.on_show = press_save
    await _call(file_path=str(_cube_stl(tmp_path)))
    downloads = [m for m in sent if m.get("elements")]
    # 保存するたびに（上書き後の中身で）書き出したモデルのダウンロードボタンを出す。
    assert len(downloads) == 2
    saved = next(tools._state._DEFAULT_WORKDIR.glob("_tmp_*/cube_edited_*.stl"))
    assert all(m["elements"][0].path == str(saved) for m in downloads)


@pytest.mark.asyncio
async def test_no_edits_saves_no_viewer_data(env, tmp_path) -> None:
    _viewer.response = {"submitted": True, "selected": [], "hidden_parts": [], "visible": {"face": True, "edge": True, "vertex": True}}
    out = json.loads(await _call(file_path=str(_cube_stl(tmp_path))))
    assert "cad_view_edited" not in out["viewer_data"]
    assert not list(tools._state._DEFAULT_WORKDIR.glob("_tmp_*/cad_view_edited_*.json"))


@pytest.mark.asyncio
async def test_closing_with_edits_still_saves_the_viewer_data(env, tmp_path) -> None:
    _viewer.response = {"submitted": False, "selected": [], "colors": {"faces": {"0": "#123456"}, "parts": {}}}
    out = await _call(file_path=str(_cube_stl(tmp_path)))
    assert out.startswith("Error: the user closed the 3D viewer")
    auto = next(tools._state._DEFAULT_WORKDIR.glob("_tmp_*/cad_view_edited_*.json"))
    assert str(auto) in out


@pytest.mark.asyncio
async def test_save_exports_a_step_with_part_and_face_colors(env, tmp_path) -> None:
    cq = pytest.importorskip("cadquery")
    assy = cq.Assembly(name="asm")
    assy.add(cq.Workplane().box(10, 10, 10), name="a", color=cq.Color(1, 0, 0, 1))
    assy.add(cq.Workplane().box(10, 10, 10), name="b", loc=cq.Location((20, 0, 0)), color=cq.Color(0, 0, 1, 1))
    assy.add(cq.Workplane().sphere(3), name="c", loc=cq.Location((0, 20, 0)))
    src = tmp_path / "asm.step"
    assy.export(str(src))

    async def press_save(props):
        parts = props["data"]["parts"]
        face_of_b = parts[1]["faces"][0]
        colors = {"faces": {str(face_of_b): "#00ff00"}, "parts": {"0": "#ffff00"}}
        return face_of_b, await cad_viewer.save_viewer_edits({"save_id": props["save_id"], "colors": colors, "hidden_parts": [2]})

    _viewer.on_show = press_save
    await _call(file_path=str(src))
    face_of_b, res = _viewer.on_show_result
    assert res["ok"], res
    assert res["path"].endswith(".step")
    from src.cad.export_mesh import Options, cad_file_to_viewer_data

    data = cad_file_to_viewer_data(res["path"], "STEP", Options())
    # 隠した部品 c は含めず、部品の名前・色と面の色が残る。
    assert [(p["name"], p.get("color")) for p in data["parts"]] == [("a", "#ffff00"), ("b", "#0000ff")]
    assert data["faces"][face_of_b]["color"] == "#00ff00"
    assert sum(1 for f in data["faces"] if f.get("color") == "#00ff00") == 1


@pytest.mark.asyncio
async def test_save_exports_a_step_from_cadquery_code(env) -> None:
    pytest.importorskip("cadquery")
    env.set("plan_approved", True)

    async def press_save(props):
        return await cad_viewer.save_viewer_edits({"save_id": props["save_id"], "colors": {"faces": {"0": "#ff0000"}}})

    _viewer.on_show = press_save
    out = json.loads(await _call(code="import cadquery as cq\nresult = cq.Workplane().box(4, 5, 6)"))
    res = _viewer.on_show_result
    assert res["ok"], res
    assert "cadquery_edited_" in res["path"] and res["path"].endswith(".step")
    # 書き出し用に残した BREP は、コードが作ったファイルとして登録しない。
    assert ".brep" not in json.dumps(out.get("notes", []))
    from src.cad.export_mesh import Options, cad_file_to_viewer_data

    data = cad_file_to_viewer_data(res["path"], "STEP", Options())
    assert data["stats"]["faces"] == 6
    assert data["faces"][0]["color"] == "#ff0000" and sum(1 for f in data["faces"] if f.get("color")) == 1


@pytest.mark.asyncio
async def test_save_exports_a_dxf_with_layer_changes(env, tmp_path) -> None:
    ezdxf = pytest.importorskip("ezdxf")
    pytest.importorskip("cadquery")
    doc = ezdxf.new()
    doc.layers.add("L1", color=1)
    doc.layers.add("L2", color=3)
    doc.modelspace().add_line((0, 0), (10, 0), dxfattribs={"layer": "L1"})
    doc.modelspace().add_circle((0, 0), 5, dxfattribs={"layer": "L2"})
    src = tmp_path / "plan.dxf"
    doc.saveas(src)

    async def press_save(props):
        names = [p["name"] for p in props["data"]["parts"]]
        colors = {"faces": {}, "parts": {str(names.index("L1")): "#123456"}}
        return await cad_viewer.save_viewer_edits({"save_id": props["save_id"], "colors": colors, "hidden_parts": [names.index("L2")]})

    _viewer.on_show = press_save
    await _call(file_path=str(src))
    res = _viewer.on_show_result
    assert res["ok"], res
    out = ezdxf.readfile(res["path"])
    assert out.layers.get("L1").rgb == (0x12, 0x34, 0x56)
    assert out.layers.get("L2").is_off()


@pytest.mark.asyncio
async def test_undo_history_is_saved_and_colors_can_be_cleared(env, tmp_path) -> None:
    """自動保存したデータに「元に戻す」の履歴を入れ、開き直したビューアが色なしの元の状態へ戻せる（色の null）。"""
    start = {"colors": {"faces": {}, "parts": {}}, "hiddenParts": [], "visible": {"face": True, "edge": True, "vertex": True}, "attributes": {}}
    history = {"past": [start], "future": [], "base": {"faces": {"1": None, "999": "#000000"}, "parts": {}, "attributes": {}}}
    _viewer.response = {"submitted": True, "selected": [], "colors": {"faces": {"1": "#00ff00"}, "parts": {}}, "history": history}
    out = json.loads(await _call(file_path=str(_cube_stl(tmp_path))))
    saved = json.loads(Path(out["viewer_data"]).read_text(encoding="utf-8"))
    assert saved["faces"][1]["color"] == "#00ff00"
    # 範囲外の面は捨てる。
    assert saved["viewState"]["history"] == {"past": [start], "future": [], "base": {"faces": {"1": None}, "parts": {}, "attributes": {}}}

    # 開き直したビューアで「元に戻す」して確定 → 面 1 の色を外す（to: null）。
    _viewer.response = {"submitted": True, "selected": [], "colors": {"faces": {"1": None, "2": None}, "parts": {}}}
    out2 = json.loads(await _call(file_path=out["viewer_data"]))
    assert out2["color_change_count"] == 1  # 面 2 は元から色が無いので変更ではない
    sel = json.loads(Path(out2["selection_file"]).read_text(encoding="utf-8"))
    assert sel["color_changes"] == [{"kind": "face", "id": 1, "from": "#00ff00", "to": None}]
    again = json.loads(Path(out2["viewer_data"]).read_text(encoding="utf-8"))
    assert again["faces"][1]["color"] is None
    # 戻れる時点が無ければ（ブラウザが送らなければ）履歴は残さない。形のおかしい履歴も捨てる。
    assert "history" not in again["viewState"]
    _viewer.response = {"submitted": True, "selected": [], "colors": {"faces": {"3": "#ff0000"}}, "history": {"past": "x", "future": [], "base": {}}}
    out3 = json.loads(await _call(file_path=str(_cube_stl(tmp_path))))
    assert "history" not in json.loads(Path(out3["viewer_data"]).read_text(encoding="utf-8"))["viewState"]


@pytest.mark.asyncio
async def test_measurements_are_validated_and_returned(env, tmp_path) -> None:
    from src import i18n

    _viewer.response = {
        "submitted": True,
        "selected": [],
        "measurements": [
            {
                "type": "distance",
                "distance": 10.00000004,
                "delta": [10, 0, 0],
                "points": [[0, 0, 0], [10, 0, 0]],
                "items": [{"kind": "face", "id": 0}, {"kind": "face", "id": 999}],
                "approximate": False,
                "extra": "x" * 1000,  # 種類ごとに決めた項目以外は捨てる
            },
            {"type": "plane_distance", "distance": 10, "direction": [0, 0, 1], "items": [{"kind": "face", "id": 0}, {"kind": "face", "id": 1}]},
            {"type": "arc3", "radius": 5, "diameter": 10, "center": [1, 2], "points": [[0, 0, 0]] * 3, "approximate": "yes"},
            {"type": "radius", "radius": "5"},  # 値が数でない
            {"type": "volume", "value": 1},  # 知らない種類
            "distance",
        ],
    }
    out = json.loads(await _call(file_path=str(_cube_stl(tmp_path))))
    ms = out["measurements"]
    assert [m["type"] for m in ms] == ["distance", "plane_distance", "arc3"]
    assert ms[0] == {
        "type": "distance",
        "distance": 10.0,
        "delta": [10.0, 0.0, 0.0],
        "points": [[0.0, 0.0, 0.0], [10.0, 0.0, 0.0]],
        "items": [{"kind": "face", "id": 0}, None],
        "approximate": False,
    }
    # 形の合わない中心・真偽値でない approximate は付けない。
    assert "center" not in ms[2] and "approximate" not in ms[2] and len(ms[2]["points"]) == 3
    assert "model units" in out["measurement_note"]
    assert i18n.t("cad.measurements", count=3) in _viewer.echoed[0]

    # 断面の切り口の線の上の点は {kind: section}（② 以降のモデルなら model の印を付ける）。
    _viewer.response = {
        "submitted": True,
        "selected": [],
        "measurements": [
            {
                "type": "distance",
                "distance": 3,
                "points": [[0, 0, 0], [3, 0, 0]],
                "items": [{"kind": "section"}, {"kind": "section", "model": 9}],
                "approximate": True,
            }
        ],
    }
    out = json.loads(await _call(file_path=str(_cube_stl(tmp_path))))
    assert out["measurements"][0]["items"] == [{"kind": "section_line"}, {"kind": "section_line"}]

    # 上限を超えた分は受け取らない。
    _viewer.response = {"submitted": True, "selected": [], "measurements": [{"type": "plane_angle", "angle_deg": 30}] * 80}
    out = json.loads(await _call(file_path=str(_cube_stl(tmp_path))))
    assert len(out["measurements"]) == cad_viewer._MEASUREMENTS_MAX
    _viewer.response = {"submitted": True, "selected": []}
    assert "measurements" not in json.loads(await _call(file_path=str(_cube_stl(tmp_path))))


@pytest.mark.asyncio
async def test_echo_lists_counts_not_elements(env, tmp_path) -> None:
    from src import i18n

    _viewer.response = {
        "submitted": True,
        "selected": [{"kind": "face", "id": i} for i in range(5)] + [{"kind": "edge", "id": 0}],
        "message": "選択した要素の色を赤に変更して",
    }
    await _call(file_path=str(_cube_stl(tmp_path)))
    echo = _viewer.echoed[0]
    face = i18n.t("cad.count", kind=i18n.t("cad.kind.face"), count=5)
    edge = i18n.t("cad.count", kind=i18n.t("cad.kind.edge"), count=1)
    assert echo.startswith(i18n.t("cad.selected_summary", items=i18n.t("list.separator").join([face, edge])))
    assert "#" not in echo and "PLANE" not in echo
    assert echo.endswith("選択した要素の色を赤に変更して")


@pytest.mark.asyncio
async def test_browser_load_failure_and_cancel_while_loading(env, tmp_path) -> None:
    # ブラウザがビューア用データを読み込めなかった・読み込み中に閉じた（CadViewerBar.tsx の CadViewerLoader）。
    # 表示の状態が無いので自動保存はせず、読み込めなかったことをそのまま伝える。
    stl = _cube_stl(tmp_path)
    _viewer.response = {"submitted": False, "selected": [], "load_error": "TypeError: Failed to fetch"}
    out = await _call(file_path=str(stl))
    assert out.startswith("Error: the user's browser could not load the 3D data") and "Failed to fetch" in out
    _viewer.response = {"submitted": False, "selected": [], "load_cancelled": True}
    assert await _call(file_path=str(stl)) == cad_viewer._LOAD_CLOSED_MESSAGE
    assert list(tmp_path.rglob("cad_view_edited_*.json")) == []


@pytest.mark.asyncio
async def test_cancel_and_timeout(env, tmp_path, monkeypatch) -> None:
    stl = _cube_stl(tmp_path)
    _viewer.response = {"submitted": False, "selected": []}
    assert await _call(file_path=str(stl)) == cad_viewer._CANCEL_MESSAGE
    # 応答が無い（タイムアウト）。待ち時間が無期限（既定の 0）だと中継側が待ち続けるので 1 秒にする。
    monkeypatch.setattr(tools._state, "_LLM_CONFIG", SimpleNamespace(show_cad_viewer_timeout_seconds=1, bin_path=[]))
    _viewer.response = None
    assert await _call(file_path=str(stl)) == ASK_TIMEOUT_MESSAGE


@pytest.mark.asyncio
async def test_viewer_data_json_can_be_shown_again(env, tmp_path) -> None:
    await _call(file_path=str(_cube_stl(tmp_path)))
    first = _viewer.shown[0]["data"]
    data_files = list((tools._state._DEFAULT_WORKDIR).glob("_tmp_*/cad_view_*.json"))
    assert len(data_files) == 1
    out = json.loads(await _call(file_path=str(data_files[0])))
    assert _viewer.shown[1]["data"] == first
    assert out["viewer_data"]

    bad = tmp_path / "other.json"
    bad.write_text('{"a": 1}', encoding="utf-8")
    assert "is not viewer data made by show_cad_viewer" in await _call(file_path=str(bad))


@pytest.mark.asyncio
async def test_cadquery_code_runs_after_plan_approval(env) -> None:
    pytest.importorskip("cadquery")
    env.set("plan_approved", True)
    _viewer.response = {"submitted": True, "selected": [{"kind": "face", "id": 0}]}
    code = "import cadquery as cq\nresult = cq.Workplane().box(4, 2, 1)\ncq.exporters.export(result, 'made.step')\n"
    out = json.loads(await _call(code=code))
    assert _viewer.shown[0]["select"] == ["face", "edge", "vertex"]
    assert _viewer.shown[0]["data"]["source"]["format"] == "CADQUERY"
    assert "IDs are 0-based in CadQuery order" in out["id_note"]
    # コードが書いたファイルは知らせ、ビューア用データ自体は数えない。
    notes = "\n".join(out["notes"])
    assert "made.step" in notes
    assert "cad_view_" not in notes


@pytest.mark.asyncio
async def test_cadquery_code_error_is_returned(env) -> None:
    pytest.importorskip("cadquery")
    env.set("plan_approved", True)
    out = await _call(code="raise RuntimeError('boom')\n")
    assert out.startswith("Error: making the 3D model failed (exit code 1).")
    assert "RuntimeError: boom" in out
    assert _viewer.shown == []


@pytest.mark.asyncio
async def test_screenshot_can_be_turned_off(env, monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(tools._state, "_LLM_CONFIG", SimpleNamespace(cad_viewer_screenshot_enabled=False, bin_path=[]))
    _viewer.response = {"submitted": True, "selected": [{"kind": "face", "id": 1}], "message": "この面に穴を開けて", "screenshot": _png_data_url()}
    content, artifact = await _call_with_artifact(file_path=str(_cube_stl(tmp_path)))
    assert _viewer.shown[0]["screenshot_long_side"] == 0
    assert artifact is None and "screenshot" not in json.loads(content)
    assert not list(tools._state._DEFAULT_WORKDIR.glob("_tmp_*/cad_screenshot_*.png"))


@pytest.mark.asyncio
async def test_compare_with_rejects_mesh_files_and_missing_files(env, tmp_path) -> None:
    stl = str(_cube_stl(tmp_path))
    assert "STL and DXF cannot be compared" in await _call(file_path=stl, compare_with=stl)
    assert (await _call(file_path=stl, compare_with=str(tmp_path / "none.step"))).startswith("Error: compare_with: the file does not exist")
    assert _viewer.shown == []


@pytest.mark.asyncio
async def test_model_check_features_and_diff_are_returned(env, tmp_path) -> None:
    cq = pytest.importorskip("cadquery")
    old = tmp_path / "old.step"
    new = tmp_path / "new.step"
    plate = cq.Workplane().box(40, 30, 10)
    cq.exporters.export(plate, str(old))
    cq.exporters.export(plate.faces(">Z").workplane().hole(6), str(new))
    _viewer.response = {"submitted": True, "selected": []}
    out = json.loads(await _call(file_path=str(new), compare_with=str(old)))
    model = out["model"]
    assert model["check"]["solids"] == 1 and model["check"]["valid"] is True
    assert model["features"]["holes"] == 1 and model["features"]["groups"][0]["through"] is True
    assert len(model["digest"]) == 16
    assert model["step"]["ap"] in ("AP214", "AP242")
    diff = out["diff"]
    assert diff["volume"]["removed"] == pytest.approx(3.14159265 * 9 * 10, rel=1e-3)
    assert diff["features"]["holes"] == {"before": 0, "after": 1}
    assert diff["overlay"].startswith("shown in the viewer")
    # 重ね表示のメッシュはビューアにだけ渡し、LLM への戻り値には入れない。
    assert "removed" in _viewer.shown[0]["data"]["diff"] and "removed" not in diff


@pytest.mark.asyncio
async def test_attribute_edits_are_validated_and_reported(env, tmp_path) -> None:
    pytest.importorskip("cadquery")
    from src.cad import step_p21

    cq = pytest.importorskip("cadquery")
    src = tmp_path / "plate.step"
    cq.exporters.export(cq.Workplane().box(10, 10, 2), str(src))
    text, enc = step_p21.read_text(src)
    name = step_p21.read_products(text)[0]["name"]
    text, _n = step_p21.add_attributes(text, {name: [{"name": "品番", "value": "PN-1"}]})
    src.write_bytes(text.encode(enc))
    _viewer.response = {
        "submitted": True,
        "selected": [],
        "attributes": {name: [{"name": "品番", "value": "PN-2"}, {"name": "表面処理", "value": "黒染め"}, {"name": "", "value": "x"}], "unknown": [{"name": "a", "value": 1}]},
    }
    out = json.loads(await _call(file_path=str(src)))
    assert out["attribute_change_count"] == 2
    sel = json.loads(open(out["selection_file"], encoding="utf-8").read())
    assert sel["attribute_changes"] == [
        {"product": name, "name": "品番", "from": "PN-1", "to": "PN-2"},
        {"product": name, "name": "表面処理", "from": None, "to": "黒染め"},
    ]
    # 自動で保存したビューア用データには編集後の属性が入る。
    edited = json.loads(open(out["viewer_data"], encoding="utf-8").read())
    assert edited["step"]["products"][0]["attributes"] == [{"name": "品番", "value": "PN-2"}, {"name": "表面処理", "value": "黒染め"}]
    assert "属性の変更 2 件" in _viewer.echoed[-1] or "2 attribute change(s)" in _viewer.echoed[-1]


@pytest.mark.asyncio
async def test_other_sessions_tmp_files_cannot_be_opened(env, tmp_path) -> None:
    """他のセッションの `_tmp_` の中のファイルは、Read と同じく file_path・compare_with に渡せない。"""
    other = tools._state._DEFAULT_WORKDIR / "_tmp_000000000000_other"
    other.mkdir()
    stl = _cube_stl(other)
    out = await _call(file_path=str(stl))
    assert out.startswith("Error:") and "another session" in out
    out = await _call(file_path=str(_cube_stl(tmp_path)), compare_with=str(stl))
    assert out.startswith("Error: compare_with:") and "another session" in out
    assert _viewer.shown == []


@pytest.mark.asyncio
async def test_viewer_data_pointing_at_another_sessions_file_is_refused(env, tmp_path) -> None:
    # ビューア用データの source.path（保存・比較で読み直す元の形）が他のセッションのファイルなら開かない。
    other = tools._state._DEFAULT_WORKDIR / "_tmp_000000000000_other"
    other.mkdir()
    await _call(file_path=str(_cube_stl(tmp_path)))
    data = _viewer.shown[0]["data"]
    data["source"]["path"] = str(_cube_stl(other))
    forged = tmp_path / "forged.json"
    forged.write_text(json.dumps(data), encoding="utf-8")
    out = await _call(file_path=str(forged))
    assert out.startswith("Error: the model file of this viewer data cannot be used") and "another session" in out
    assert len(_viewer.shown) == 1


@pytest.mark.asyncio
async def test_compare_with_chain_to_another_sessions_file_is_refused(env, tmp_path) -> None:
    """compare_with のビューア用データがさらに別のビューア用データを指すとき（比べるときは連鎖をたどる）、
    連鎖の先にある他のセッションのファイルも拒む（1 段目しか確かめていなかった）。"""
    from src.cad.mesh_data import FORMAT as VIEWER_FORMAT

    other = tools._state._DEFAULT_WORKDIR / "_tmp_000000000000_other"
    other.mkdir()
    hidden = other / "secret.brep"
    hidden.write_text("not really a brep", encoding="utf-8")
    inner = tmp_path / "inner.json"
    inner.write_text(json.dumps({"format": VIEWER_FORMAT, "source": {"brep": str(hidden)}}), encoding="utf-8")
    outer = tmp_path / "outer.json"
    outer.write_text(json.dumps({"format": VIEWER_FORMAT, "source": {"path": str(inner)}}), encoding="utf-8")
    out = await cad_viewer._resolve_compare_with(str(outer))
    assert out.startswith("Error: compare_with: the model file of this viewer data cannot be used") and "another session" in out

    # 自分を指す循環でも止まる
    loop = tmp_path / "loop.json"
    loop.write_text(json.dumps({"format": VIEWER_FORMAT, "source": {"path": str(loop)}}), encoding="utf-8")
    out = await cad_viewer._resolve_compare_with(str(loop))
    assert out.startswith("Error: compare_with:") and "refers back to itself" in out


def test_load_previous_stops_on_a_reference_loop(tmp_path) -> None:
    from src.cad.compare import CompareError, load_previous
    from src.cad.mesh_data import FORMAT as VIEWER_FORMAT

    loop = tmp_path / "loop.json"
    loop.write_text(json.dumps({"format": VIEWER_FORMAT, "source": {"path": str(loop)}}), encoding="utf-8")
    with pytest.raises(CompareError, match="more than"):
        load_previous(loop)


@pytest.mark.asyncio
async def test_relative_file_path_is_resolved_in_the_work_folder(env, tmp_path) -> None:
    # 相対パスは Read と同じく、ツールバーで選んだ作業フォルダからのパス（セッションの `_tmp_` ではない）。
    work = tmp_path / "work"
    work.mkdir()
    _cube_stl(work)
    env.set("work_dir", str(work))
    out = json.loads(await _call(file_path="cube.stl"))
    assert out["model"]["source"] == str(work / "cube.stl")


def test_large_selection_is_deduplicated_quickly() -> None:
    import time as _time

    data = {"faces": [{}] * 200_000}
    selected = [{"kind": "face", "id": i % 100_000} for i in range(200_000)] + [{"kind": "face", "id": 200_000}, {"kind": "edge", "id": 0}]
    start = _time.perf_counter()
    picked = cad_viewer._valid_selection(data, ["face", "edge"], selected)
    assert _time.perf_counter() - start < 2
    assert len(picked) == 100_000 and picked[:2] == [("face", 0), ("face", 1)]


def test_attribute_type_must_be_a_plain_name() -> None:
    from src.cad import step_p21

    bad_type = "x');#9=(length_measure"
    data = {"step": {"products": [{"name": "P", "attributes": []}]}}
    rows = [{"name": "L", "value": 1.5, "type": "length_measure"}, {"name": "X", "value": 1, "type": bad_type}]
    out = cad_viewer._valid_attributes(data, {"P": rows})["P"]
    assert out == [{"name": "L", "value": 1.5, "type": "length_measure"}, {"name": "X", "value": 1}]
    # 書き出し側でも、型名に使えない文字を含む型はそのまま書かない。
    assert step_p21._value_text(1.5, bad_type) == ("VALUE_REPRESENTATION_ITEM", "REAL(1.5)")
    assert step_p21._value_text(1.5, "length_measure") == ("VALUE_REPRESENTATION_ITEM", "LENGTH_MEASURE(1.5)")


@pytest.mark.asyncio
async def test_failed_save_leaves_no_partial_file(env, tmp_path, monkeypatch) -> None:
    pytest.importorskip("cadquery")
    real_replace = cad_viewer.os.replace

    def locked(src, dst):
        if ".writing" in str(src):
            raise PermissionError("the file is open in another program")
        return real_replace(src, dst)

    async def press_save(props):
        monkeypatch.setattr(cad_viewer.os, "replace", locked)
        try:
            return await cad_viewer.save_viewer_edits({"save_id": props["save_id"], "colors": {"faces": {"0": "#ff0000"}}})
        finally:
            monkeypatch.setattr(cad_viewer.os, "replace", real_replace)

    _viewer.on_show = press_save
    await _call(file_path=str(_cube_stl(tmp_path)))
    res = _viewer.on_show_result
    assert not res["ok"] and "open in another program" in res["error"]
    assert not list(tools._state._DEFAULT_WORKDIR.rglob(".*.writing*"))


@pytest.mark.asyncio
async def test_confirm_waits_for_a_running_save(env, tmp_path, monkeypatch) -> None:
    """「保存」の書き出し中に確定しても、書き出しの終わりを待って、書き出したことを LLM へ伝える。"""
    import asyncio as _asyncio

    pytest.importorskip("cadquery")
    started = _asyncio.Event()
    real_run = cad_viewer._run

    async def slow_run(cmd, workdir, stdout_sink=None):
        if "--export" in cmd:  # 「保存」の書き出しだけを遅くする（ビューア用データを作るときも _run を通る）
            started.set()
            await _asyncio.sleep(0.3)
        return await real_run(cmd, workdir, stdout_sink)

    monkeypatch.setattr(cad_viewer, "_run", slow_run)
    saves: list = []

    async def press_save_then_confirm(props):
        payload = {"save_id": props["save_id"], "colors": {"faces": {"0": "#ff0000"}}}
        saves.append(_asyncio.ensure_future(cad_viewer.save_viewer_edits(payload)))
        await started.wait()
        # 書き出し中の 2 回目の保存は断る（同じファイルへ同時に書かない）。
        return await cad_viewer.save_viewer_edits({"save_id": props["save_id"]})

    _viewer.on_show = press_save_then_confirm
    out = json.loads(await _call(file_path=str(_cube_stl(tmp_path))))
    assert _viewer.on_show_result == {"ok": False, "error": "The model is still being saved. Wait until it finishes."}
    assert saves[0].done() and saves[0].result()["ok"]
    assert any("exported the 3D model" in n for n in out["notes"])


@pytest.mark.asyncio
async def test_save_returns_the_export_notes(env, tmp_path, monkeypatch) -> None:
    """書き出しの注意書き（PMI が書けなかった・DXF は面の色を書けない等）を黙って消さず、
    保存結果の notes と LLM への答えの両方に入れる。"""
    from src.cad.run_cad import OK_MARKER

    note = "PMI (GD&T) could not be written, so the file has no PMI"

    real_run = cad_viewer._run

    async def fake_run(cmd, workdir, stdout_sink=None):
        if "--export" not in cmd:  # ビューア用データを作るサブプロセスは本物で行う
            return await real_run(cmd, workdir, stdout_sink)
        out_path = Path(cmd[cmd.index("--out") + 1])
        out_path.write_bytes(b"fake export")
        if stdout_sink is not None:
            stdout_sink.append(f'{OK_MARKER} {json.dumps({"notes": [note]})}\n')
        return None

    async def press_save(props):
        # 注意書きの無い書き出しと有る書き出しの両方を、ビューアが生きている間に（on_show の中で）確かめる。
        # LLM へ伝えるのは最後の保存の注意書きなので、注意書きのある保存を後にする。
        monkeypatch.setattr(cad_viewer, "_run", quiet_run)
        quiet = await cad_viewer.save_viewer_edits({"save_id": props["save_id"], "colors": {}})
        monkeypatch.setattr(cad_viewer, "_run", fake_run)
        noted = await cad_viewer.save_viewer_edits({"save_id": props["save_id"], "colors": {"faces": {"0": "#ff0000"}}})
        return noted, quiet

    async def quiet_run(cmd, workdir, stdout_sink=None):
        if "--export" not in cmd:
            return await real_run(cmd, workdir, stdout_sink)
        Path(cmd[cmd.index("--out") + 1]).write_bytes(b"fake export")
        return None

    _viewer.on_show = press_save
    out = json.loads(await _call(file_path=str(_cube_stl(tmp_path))))
    first, second = _viewer.on_show_result
    assert first["ok"] and first["notes"] == [note]
    # LLM への答え（extra）にも注意書きが入る
    assert any(note in n for n in out["notes"])
    # 注意書きが無い書き出しは notes が空
    assert second["ok"] and second["notes"] == []


def test_two_viewers_saving_the_same_file_get_different_paths(tmp_path) -> None:
    """同じモデルを別のビューア（同じ秒）で保存しても上書きし合わない。同じビューアは同じファイルを上書きする。"""
    data = {"source": {"path": str(tmp_path / "part.step")}}
    t1 = cad_viewer._SaveTarget(data=data, out_dir=tmp_path, thread_id="t1")
    t2 = cad_viewer._SaveTarget(data=data, out_dir=tmp_path, thread_id="t2")
    p1 = cad_viewer._model_path(t1, ".step")
    assert cad_viewer._model_path(t2, ".step") != p1
    # 同じビューアの 2 回目の保存は target.saved（1 回目の路径）を使う
    t1.saved = p1
    assert (t1.saved or cad_viewer._model_path(t1, ".step")) == p1


def test_malformed_viewer_data_returns_an_error_not_a_crash() -> None:
    """LLM が書いたり手で編集したりしたビューア用データで例外をもらさない（Error: 文字列で返す）。"""
    data = {"format": "VIEWER_JSON", "viewState": {"hiddenParts": ["a"]}, "faces": [], "parts": [], "mesh": {}}
    assert cad_viewer._initial_hidden(data) == set()  # 数ではない項目は捨てる
    out = cad_viewer._finish_answer(data, (None, [], [], ""), "tok", [], [], {})  # res が壊れている
    assert out.startswith("Error:")
    # 部品に id が無くても例外にしない（並び順で補う）
    no_ids = {"parts": [{"name": "A", "layer": {"off": True}}, {"name": "B"}, "junk", {"id": 7, "layer": {"frozen": True}}]}
    assert cad_viewer._initial_hidden(no_ids) == {0, 7}
    # viewState・visible が辞書でなくても、表示の変化の判定で例外にしない
    for broken in ({"viewState": ["x"], "parts": []}, {"viewState": {"visible": ["face"]}, "parts": []}):
        assert cad_viewer._initial_hidden(broken) == set()
        _edited, changed = cad_viewer._view_edits(broken, {"visible": {"face": False}}, [])
        assert changed


def test_part_recolored_back_keeps_face_overrides() -> None:
    """部品の色を変えた後、その部品の面の色（元と同じ色）を維持する変更は捨てる（部品の色で上塗りされる）。"""
    data = {
        "parts": [{"id": 0, "color": "#ff0000"}],
        "faces": [{"id": 0, "part": 0, "color": "#00ff00"}],
    }
    # 面は元と同じ色の上書きだが、部品を変えている（#ff0000 → #0000ff）ので残す
    colors = {"faces": {"0": "#00ff00"}, "parts": {"0": "#0000ff"}}
    out = cad_viewer._valid_colors(data, colors)
    assert out == [
        {"kind": "face", "id": 0, "from": "#00ff00", "to": "#00ff00"},
        {"kind": "part", "id": 0, "from": "#ff0000", "to": "#0000ff"},
    ]
    # 部品を変えていないときは、面が元と同じ色の上書きは捨てる（frontend の dropUnchangedPartColors と同じ）
    assert cad_viewer._valid_colors(data, {"faces": {"0": "#00ff00"}, "parts": {"0": "#ff0000"}}) == []


def test_reopened_viewer_data_keeps_earlier_color_changes() -> None:
    """開き直したビューア用データを書き出すとき、前の回に変えた色も変更として残す（edits.color_changes）。"""
    from src.cad.mesh_data import apply_view_edits, merge_color_changes

    previous = [{"kind": "face", "id": 0, "from": None, "to": "#ff0000"}]
    data = {"format": "VIEWER_JSON", "faces": [{"id": 0, "color": "#ff0000"}], "parts": [{"id": 0, "color": None}], "mesh": {}, "edits": {"color_changes": previous}}
    # 今回変更が無い保存でも、前の回の変更は残る（書き出しが色を付けるため）
    assert apply_view_edits(data, face_colors={}, part_colors={}, color_changes=[])["edits"]["color_changes"] == previous
    # 同じ面・部品の変更は最初の from と最後の to を残し、元の色に戻ったものは外す
    assert merge_color_changes(previous, [{"kind": "face", "id": 0, "from": "#ff0000", "to": None}]) == []
    merged = merge_color_changes(previous, [{"kind": "face", "id": 0, "from": "#ff0000", "to": "#0000ff"}])
    assert merged == [{"kind": "face", "id": 0, "from": None, "to": "#0000ff"}]


async def _save_step(src, colors):
    """src の STEP をビューアで開き、colors(data) の色を当てて「保存」し、(結果, 書き出した STEP のビューア用データ) を返す。"""
    from src.cad.export_mesh import Options, cad_file_to_viewer_data

    async def press_save(props):
        return await cad_viewer.save_viewer_edits({"save_id": props["save_id"], "colors": colors(props["data"])})

    _viewer.on_show = press_save
    await _call(file_path=str(src))
    res = _viewer.on_show_result
    assert res["ok"], res
    return res, cad_file_to_viewer_data(res["path"], "STEP", Options())


@pytest.mark.asyncio
async def test_part_color_change_also_recolors_faces_with_their_own_color(env, tmp_path) -> None:
    cq = pytest.importorskip("cadquery")
    assy = cq.Assembly(name="asm")
    assy.add(cq.Workplane().box(10, 10, 10), name="a", color=cq.Color(1, 0, 0, 1))
    assy.add(cq.Workplane().box(10, 10, 10), name="b", loc=cq.Location((20, 0, 0)), color=cq.Color(0, 0, 1, 1))
    src = tmp_path / "asm.step"
    assy.export(str(src))
    # 1 回目: 部品 a の面に個別の色を付けて保存する。
    res, first = await _save_step(src, lambda d: {"faces": {str(d["parts"][0]["faces"][0]): "#00ff00"}, "parts": {}})
    face = first["parts"][0]["faces"][0]
    assert first["faces"][face]["color"] == "#00ff00"
    # 2 回目: その STEP で部品 a の色だけを変える。ビューアでは面もすべて新しい色なので、書き出しも合わせる。
    _res, second = await _save_step(res["path"], lambda d: {"faces": {}, "parts": {"0": "#ffff00"}})
    assert {second["faces"][f]["color"] for f in second["parts"][0]["faces"]} == {"#ffff00"}
    # 3 回目: 面の色を外す（to null）と、面の個別の色は消えて部品の色になる。
    _res, third = await _save_step(res["path"], lambda d: {"faces": {str(face): None}, "parts": {}})
    assert third["faces"][face]["color"] == "#ff0000"


@pytest.mark.asyncio
async def test_color_of_one_copy_of_a_shared_part_survives_reopening(env, tmp_path) -> None:
    cq = pytest.importorskip("cadquery")
    box = cq.Workplane().box(5, 5, 5)
    assy = cq.Assembly(name="asm")
    assy.add(box, name="b1", color=cq.Color(0.5, 0.5, 0.5, 1))
    assy.add(box, name="b2", loc=cq.Location((10, 0, 0)), color=cq.Color(0.5, 0.5, 0.5, 1))
    src = tmp_path / "shared.step"
    assy.export(str(src))
    _res, out = await _save_step(src, lambda d: {"faces": {}, "parts": {"1": "#ff0000"}})
    assert [p.get("color") for p in out["parts"]] == ["#808080", "#ff0000"]


@pytest.mark.asyncio
async def test_save_keeps_the_attributes_of_assembly_products(env, tmp_path) -> None:
    cq = pytest.importorskip("cadquery")
    from src.cad import step_p21

    assy = cq.Assembly(name="asm")
    assy.add(cq.Workplane().box(10, 10, 10), name="a", color=cq.Color(1, 0, 0, 1))
    assy.add(cq.Workplane().box(10, 10, 10), name="b", loc=cq.Location((20, 0, 0)))
    src = tmp_path / "asm.step"
    assy.export(str(src))
    text, enc = step_p21.read_text(src)
    text, n = step_p21.add_attributes(text, {"asm": [{"name": "Project", "value": "P-1"}], "b": [{"name": "PN", "value": "B-1"}]})
    assert n == 2
    src.write_bytes(text.encode(enc))
    res, _out = await _save_step(src, lambda d: {"faces": {}, "parts": {"0": "#00ff00"}})
    saved, _enc = step_p21.read_text(Path(res["path"]))
    attrs = {p["name"]: p.get("attributes") for p in step_p21.read_products(saved)}
    assert attrs["asm"] == [{"name": "Project", "value": "P-1"}]
    assert attrs["b"] == [{"name": "PN", "value": "B-1"}]


def test_dxf_export_resets_a_removed_layer_color(tmp_path) -> None:
    """レイヤーの色を「色なし」に戻して保存したら、元の色を残さず既定の色（ACI 7）にする。id の無い部品でも落ちない。"""
    ezdxf = pytest.importorskip("ezdxf")
    from src.cad.export_model import _export_dxf

    doc = ezdxf.new()
    doc.layers.add("RED", color=1)
    doc.modelspace().add_line((0, 0), (10, 0), dxfattribs={"layer": "RED"})
    src = tmp_path / "plan.dxf"
    doc.saveas(src)
    data = {
        "source": {"kind": "file", "format": "DXF", "path": str(src)},
        "parts": [{"name": "RED", "color": None, "layer": {"color": "#ff0000", "aci": 1}}],
        "viewState": {"hiddenParts": [0]},
    }
    out = tmp_path / "out.dxf"
    notes = _export_dxf(data, out)
    layer = ezdxf.readfile(out).layers.get("RED")
    assert abs(layer.color) == 7 and layer.rgb is None
    assert layer.is_off()
    assert any("RED" in n for n in notes)


@pytest.mark.asyncio
async def test_cone_radius_keeps_the_approximate_flag(env, tmp_path) -> None:
    """円錐の半径を表示用の三角形の上の点で測ったとき（measure.ts）の approximate を LLM へ渡す。"""
    _viewer.response = {
        "submitted": True,
        "selected": [],
        "measurements": [{"type": "radius", "radius": 4.9, "diameter": 9.8, "geomType": "CONE", "radius_at": "clicked point", "approximate": True}],
    }
    out = json.loads(await _call(file_path=str(_cube_stl(tmp_path))))
    assert out["measurements"][0]["approximate"] is True


@pytest.mark.asyncio
async def test_broken_viewer_data_does_not_raise_on_confirm(env, tmp_path) -> None:
    """LLM が書いた・手で直したビューア用データ（製品の並びに文字列）でも、確定で例外を出さず結果を返す。"""
    _viewer.response = {"submitted": True, "selected": [], "colors": {"faces": {"0": "#ff0000"}, "parts": {}}}
    first = json.loads(await _call(file_path=str(_cube_stl(tmp_path))))
    broken = Path(first["viewer_data"])
    data = json.loads(broken.read_text(encoding="utf-8"))
    data["step"] = {"products": ["not a dict"]}
    broken.write_text(json.dumps(data), encoding="utf-8")
    _viewer.response = {"submitted": True, "selected": [], "attributes": {"x": []}}
    out = await _call(file_path=str(broken))
    assert isinstance(out, str)


@pytest.mark.asyncio
async def test_viewer_data_with_a_relative_or_at_n_source_path_is_refused(env, tmp_path) -> None:
    """source.path が相対パス・@N なら開かない（保存・比較の子プロセスは中の文字列をそのままセッションの
    `_tmp_` を基準に開くので、確かめたファイルと別のファイルを指しうる）。"""
    from src.cad.mesh_data import FORMAT as VIEWER_FORMAT

    for ref in (r"..\_tmp_000000000000_other\x.dxf", "cube.stl", "@1"):
        forged = tmp_path / "forged.json"
        forged.write_text(json.dumps({"format": VIEWER_FORMAT, "source": {"kind": "file", "format": "STL", "path": ref}}), encoding="utf-8")
        out = await _call(file_path=str(forged))
        assert out.startswith("Error: the model file of this viewer data cannot be used") and "absolute path" in out, ref
    assert _viewer.shown == []


@pytest.mark.asyncio
async def test_compare_with_is_refused_when_the_new_version_is_a_mesh(env, tmp_path) -> None:
    """新しい版が STL のときは比べられないので、diff の無い結果を黙って返さずにエラーにする。"""
    cq = pytest.importorskip("cadquery")
    old = tmp_path / "old.step"
    cq.exporters.export(cq.Workplane().box(10, 10, 10), str(old))
    out = await _call(file_path=str(_cube_stl(tmp_path)), compare_with=str(old))
    assert out.startswith("Error: compare_with needs a STEP/IGES/BREP/BIN model") and "STL" in out
    assert _viewer.shown == []


def test_history_size_counts_japanese_as_one_character_each() -> None:
    """履歴の大きさは frontend（JSON.stringify の文字数）と同じ数え方で確かめる（日本語をエスケープした 6 文字で数えない）。"""
    data = {"faces": [{"id": 0}], "parts": []}
    edit = {"colors": {"faces": {}, "parts": {}}, "hiddenParts": [], "visible": {}}
    raw = {"past": [edit], "future": [], "base": {"faces": {}, "parts": {}}, "note": "属" * (cad_viewer._HISTORY_MAX_CHARS // 2)}
    assert len(json.dumps(raw)) > cad_viewer._HISTORY_MAX_CHARS
    assert cad_viewer._valid_history(data, raw) is not None


@pytest.mark.asyncio
async def test_viewer_offers_holes_of_an_open_stl(env, tmp_path) -> None:
    """開いたメッシュの面の中の穴を「穴」として選ばせ、穴の数と要約を返す（src/cad/topology.py）。"""
    # 90 角の板（升目 3）に 2 つの穴。
    h = 3.0
    tris = []
    for i in range(30):
        for j in range(30):
            cx, cy = (i + 0.5) * h, (j + 0.5) * h
            if any((cx - x) ** 2 + (cy - y) ** 2 < 36 for x, y in ((30, 30), (60, 60))):
                continue
            p = lambda a, b: [a * h, b * h, 0.0]  # noqa: E731
            tris += [[p(i, j), p(i + 1, j), p(i + 1, j + 1)], [p(i, j), p(i + 1, j + 1), p(i, j + 1)]]
    path = tmp_path / "plate.stl"
    with path.open("wb") as f:
        f.write(b" " * 80)
        f.write(struct.pack("<I", len(tris)))
        for tri in tris:
            f.write(struct.pack("<3f", 0, 0, 0) + struct.pack("<9f", *np.ravel(tri)) + struct.pack("<H", 0))
    _viewer.response = {
        "submitted": True,
        "selected": [{"kind": "hole", "id": 0}, {"kind": "hole", "id": 1}, {"kind": "hole", "id": 2}, {"kind": "outer", "id": 0}],
    }
    out = json.loads(await _call(file_path=str(path)))
    shown = _viewer.shown[0]
    assert "hole" in shown["select"] and "outer" in shown["select"]
    assert shown["hole_normal_angle_deg"] == 3.0
    # 穴サイズ誤差・縫合トレランスの初めの値と、3D ビューア専用のタイムアウト（既定 1 時間）も渡す。
    assert shown["hole_size_tolerance"] == 0.3 and shown["sew_tolerance"] == 0.5
    assert shown["connected_face_angle_deg"] == 0.0
    assert shown["timeout_seconds"] == 43200
    assert len(shown["data"]["outerList"]) == 1
    assert len(shown["data"]["holeList"]) == 2
    # 面のまとまり（「連続する面」の選択に使う）。
    assert set(shown["data"]["faceComponents"]) == {0}
    assert out["selected_by_kind"] == {"hole": 2, "outer": 1}
    assert out["model"]["holes"]["count"] == 2 and out["model"]["holes"]["outer_boundaries"] == 1


def _two_plates_stl(path, gap: float) -> None:
    """60×30 の板 2 枚を X 方向に gap だけ離して並べた開いた STL（右の板には ⌀10 ほどの穴）。"""
    h = 3.0
    tris = []
    for x0, hole in ((0.0, None), (60.0 + gap, (75.0 + gap, 15.0))):
        for i in range(20):
            for j in range(10):
                cx, cy = x0 + (i + 0.5) * h, (j + 0.5) * h
                if hole and (cx - hole[0]) ** 2 + (cy - hole[1]) ** 2 < 25:
                    continue
                p = lambda a, b: [x0 + a * h, b * h, 0.0]  # noqa: E731
                tris += [[p(i, j), p(i + 1, j), p(i + 1, j + 1)], [p(i, j), p(i + 1, j + 1), p(i, j + 1)]]
    with path.open("wb") as f:
        f.write(b" " * 80)
        f.write(struct.pack("<I", len(tris)))
        for tri in tris:
            f.write(struct.pack("<3f", 0, 0, 0) + struct.pack("<9f", *np.ravel(tri)) + struct.pack("<H", 0))


@pytest.mark.asyncio
async def test_sew_in_the_viewer_closes_gaps_between_faces(env, tmp_path) -> None:
    """ビューアの「縫合」で、面と面の離れ（許容差 0.1 より広い 0.3）を閉じて穴・外周を求め直し、
    確定するとその結果のビューア用データを自動で保存して返す。"""
    path = tmp_path / "plates.stl"
    _two_plates_stl(path, 0.3)

    async def press_sew(props):
        sewn = await cad_viewer.sew_viewer_data({"save_id": props["save_id"], "tolerance": 0.5})
        bad = await cad_viewer.sew_viewer_data({"save_id": props["save_id"], "tolerance": -1})
        huge = await cad_viewer.sew_viewer_data({"save_id": props["save_id"], "tolerance": 1000})
        return sewn, bad, huge

    _viewer.on_show = press_sew
    _viewer.response = {"submitted": True, "selected": [{"kind": "outer", "id": 0}], "sewn": True}
    out = json.loads(await _call(file_path=str(path)))
    before = _viewer.shown[0]["data"]
    assert len(before["outerList"]) == 2
    sewn, bad, huge = _viewer.on_show_result
    assert sewn["ok"], sewn
    assert len(sewn["outerList"]) == 1 and len(sewn["holeList"]) == 1
    assert sewn["holes"]["sewTolerance"] == 0.5 and sewn["stats"] == {"holes": 1, "outers": 1}
    assert not bad["ok"] and not huge["ok"] and "too large" in huge["error"]
    assert out["model"]["holes"]["outer_boundaries"] == 1 and out["model"]["holes"]["sew_tolerance"] == 0.5
    saved = json.loads(open(out["viewer_data"], encoding="utf-8").read())
    assert len(saved["outerList"]) == 1 and saved["holes"]["sewTolerance"] == 0.5
    # 求め直しの一時ファイルは残さない。閉じた後の縫合は受け付けない。
    assert not list(tools._state._DEFAULT_WORKDIR.glob("_tmp_*/cad_topology_*"))
    assert not (await cad_viewer.sew_viewer_data({"save_id": _viewer.shown[0]["save_id"], "tolerance": 0.5}))["ok"]


def test_point_to_edge_measurement_is_accepted() -> None:
    data = {"faces": [{"id": 0}], "edgeList": [{"id": 0, "kind": "edge"}], "vertexList": []}
    raw = [
        {
            "type": "point_edge_distance",
            "distance": 3.0,
            "foot": [0, 0, 0],
            "delta": [0, 3, 0],
            "points": [[0, 3, 0], [0, 0, 0]],
            "items": [{"kind": "face", "id": 0}, {"kind": "edge", "id": 0}],
            "geomType": "LINE",
            "approximate": False,
            "on_extension": True,
        }
    ]
    (m,) = cad_viewer._valid_measurements(data, raw)
    assert m["distance"] == 3.0 and m["foot"] == [0, 0, 0] and m["on_extension"] is True and m["geomType"] == "LINE"


def test_valid_measurements_point_with_local_axis():
    """クリックした点の座標（point）は値が 3 次元の点で、ローカル座標系なら local.point にその座標系の値を添える。"""
    data = {"faces": [{"id": 0}], "edgeList": [], "vertexList": [{"id": 0}]}
    raw = [
        {"type": "point", "point": [1, 2, 3], "item": {"kind": "vertex", "id": 0}, "approximate": False},
        {"type": "point", "point": [1, 2]},  # 点でない
        {"type": "point"},  # 値が無い
    ]
    (m,) = cad_viewer._valid_measurements(data, raw)
    assert m == {"type": "point", "point": [1.0, 2.0, 3.0], "item": {"kind": "vertex", "id": 0}, "approximate": False}
    # 原点 (1, 0, 0)、X' = ワールドの Y、Y' = ワールドの -X、Z' = Z。
    axis = {"origin": [1, 0, 0], "x": [0, 1, 0], "y": [-1, 0, 0], "z": [0, 0, 1]}
    assert cad_viewer._with_local(m, axis)["local"] == {"point": [2.0, 0.0, 3.0]}


# ---------------------------------------------------------------------------
# compare_models（② ③ ④ の ① への位置合わせ・偏差。src/cad/reference.py・src/cad/align.py）
# ---------------------------------------------------------------------------


def _box_mesh(sx: float, sy: float, sz: float) -> tuple[np.ndarray, np.ndarray]:
    """箱（面ごとに頂点を持つ 6 面・12 三角形）。"""
    c = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1]], float) * [sx, sy, sz]
    pos, tris = [], []
    for q in _CUBE_QUADS:
        base = len(pos)
        pos += [c[i] for i in q]
        tris += [[base, base + 1, base + 2], [base, base + 2, base + 3]]
    return np.array(pos), np.array(tris, dtype=np.int64)


def _moved(T: np.ndarray, pos: np.ndarray) -> np.ndarray:
    Ti = np.linalg.inv(T)
    return pos @ Ti[:3, :3].T + Ti[:3, 3]



def _write_stl(path, triangles: np.ndarray) -> str:
    with path.open("wb") as f:
        f.write(b" " * 80)
        f.write(struct.pack("<I", len(triangles)))
        for tri in triangles:
            f.write(struct.pack("<3f", 0, 0, 0) + struct.pack("<9f", *tri.ravel()) + struct.pack("<H", 0))
    return str(path)


@pytest.mark.asyncio
async def test_compare_models_bestfit_and_realign_from_the_viewer(env, tmp_path) -> None:
    pos, tris = _box_mesh(40, 20, 10)
    nominal = _write_stl(tmp_path / "nominal.stl", pos[tris])
    T_true = np.eye(4)
    T_true[:3, 3] = [1.0, -0.5, 0.25]
    scan = _write_stl(tmp_path / "scan.stl", _moved(T_true, pos)[tris])
    wide = _write_stl(tmp_path / "wide.stl", (pos * [1.01, 1, 1])[tris])

    async def on_show(props):
        data = props["data"]
        assert props["can_align"] is True and props["deviation_tolerance"] == pytest.approx(0.1)
        # ① は基準（偏差を持たない）。② ③ はそれぞれの頂点の ① からの偏差を持つ。ブラウザへは ① の細かい三角形を送らない。
        assert "baseSurface" not in data and "deviation" not in data
        assert len(data["comparisons"]) == 2
        assert all(c["mesh"]["indices"] and c["deviation"]["values"] for c in data["comparisons"])
        # 比較モデルも ① と同じ読み込み: 面の一覧と、ゼブラ・曲率の法線・主曲率を持つ。
        assert all(c["faces"] and c["analysis"]["k1"] for c in data["comparisons"])
        res = await cad_viewer.align_viewer_model({"save_id": props["save_id"], "models": [0], "method": "reset"})
        assert res["ok"] and [r["model"] for r in res["results"]] == [0] and res["results"][0]["alignment"]["method"] == "none"
        package = cad_viewer.viewer_package(res["results"][0]["values_id"])
        values = np.frombuffer(package.path.read_bytes(), dtype="<f4")
        assert np.abs(values).max() > 0.2  # 合わせる前はずれている
        res = await cad_viewer.align_viewer_model({"save_id": props["save_id"], "models": [0], "method": "bestfit", "tolerance": 0.05})
        r = res["results"][0]
        assert res["ok"] and r["stats"]["within_tolerance_ratio"] == 1.0
        # 変換は ② → ①（② は ① を T_true の逆で動かしたもの）。
        assert np.allclose(r["transform"]["translation"], T_true[:3, 3], atol=1e-3)
        bad = await cad_viewer.align_viewer_model({"save_id": props["save_id"], "method": "datum"})
        assert bad["ok"] is False and "datum" in bad["error"]
        none = await cad_viewer.align_viewer_model({"save_id": props["save_id"], "models": [5], "method": "bestfit"})
        assert none["ok"] is False
        # 計算していないときの進み具合の問い合わせ。
        idle = cad_viewer.align_viewer_status({"save_id": props["save_id"]})
        assert idle == {"ok": True, "running": False, "progress": None, "stage": "", "models": {}}
        # 曲率の「① との差」: ② ③ の頂点ごとの、対応する ① の三角形の角（int32 × 3）の後に重み（float32 × 3）。
        ref = await cad_viewer.curvature_reference({"save_id": props["save_id"]})
        assert ref["ok"] and [x["model"] for x in ref["results"]] == [0, 1]
        raw = cad_viewer.viewer_package(ref["results"][0]["values_id"]).path.read_bytes()
        n = len(np.frombuffer(base64.b64decode(data["comparisons"][0]["mesh"]["positions"]), dtype="<f4")) // 3
        assert len(raw) == n * 6 * 4
        corner = np.frombuffer(raw[: n * 12], dtype="<i4").reshape(n, 3)
        weights = np.frombuffer(raw[n * 12 :], dtype="<f4").reshape(n, 3)
        base_pos = np.frombuffer(base64.b64decode(data["mesh"]["positions"]), dtype="<f4").reshape(-1, 3).astype(np.float64)
        assert corner.min() >= 0 and corner.max() < len(base_pos)
        assert np.allclose(weights.sum(axis=1), 1, atol=1e-5) and weights.min() >= 0
        # ② は ① にぴったり重なっている（ベストフィット済み）ので、補った ① の点は ② の頂点を ① へ移した位置に一致する。
        cmp_pos = np.frombuffer(base64.b64decode(data["comparisons"][0]["mesh"]["positions"]), dtype="<f4").reshape(-1, 3)
        moved = cmp_pos.astype(np.float64) + T_true[:3, 3]
        assert np.allclose(np.einsum("qk,qkd->qd", weights, base_pos[corner]), moved, atol=1e-3)
        # 同じ位置なら作り直さない（同じ ID）。
        again = await cad_viewer.curvature_reference({"save_id": props["save_id"], "models": [0]})
        assert again["results"][0]["values_id"] == ref["results"][0]["values_id"]
        return r["values_id"]

    _viewer.on_show = on_show
    _viewer.response = {"submitted": True, "selected": [{"kind": "face", "id": 0}], "deviation_tolerance": 0.05}
    out = json.loads(await _call(file_path=nominal, compare_models=[scan, wide], align="none"))
    cmp = out["comparison"]
    assert cmp["base"].endswith("nominal.stl") and cmp["tolerance"] == 0.05
    second, third = cmp["models"]
    assert second["model"] == "②" and second["path"].endswith("scan.stl")
    assert second["alignment"]["method"] == "bestfit" and second["deviation"]["within_tolerance_ratio"] == 1.0
    assert set(second["selected_faces"]) == {"0"}
    # ③ は x が 1.01 倍: ① の外に最大 0.4 出る（正 = 肉が多い）。
    assert third["model"] == "③" and third["alignment"]["method"] == "none"
    assert third["deviation"]["max"] == pytest.approx(0.4, abs=1e-3) and third["deviation"]["min"] >= -1e-6
    # 閉じたら偏差の値のファイルは片付ける。合わせ直した位置は自動保存したビューア用データに残る。
    assert cad_viewer.viewer_package(_viewer.on_show_result) is None
    saved = json.loads(open(out["viewer_data"], encoding="utf-8").read())
    assert np.allclose(np.array(saved["comparisons"][0]["deviation"]["transform"])[:3, 3], T_true[:3, 3], atol=1e-3)
    # 統計も合わせ直した偏差・ビューアの公差で求め直してある（開き直したビューアは stats をそのまま出す）。
    saved_dev = saved["comparisons"][0]["deviation"]
    assert saved_dev["tolerance"] == 0.05
    assert saved_dev["stats"]["tolerance"] == 0.05 and saved_dev["stats"]["within_tolerance_ratio"] == 1.0


@pytest.mark.asyncio
async def test_compare_models_with_a_cad_base_loads_in_parallel_and_caches_the_base_surface(env, tmp_path, monkeypatch) -> None:
    # ① が CAD ファイルなら、偏差を測る ① の細かい三角形を ① ② と同時に別のプロセス（--base-surface）で作り、
    # --compare へ base_surface_file で渡す。2 回目は比較まで足したデータのキャッシュを使い、どのサブプロセスも動かさない。
    cq = pytest.importorskip("cadquery")
    nominal = str(tmp_path / "nominal.step")
    cq.exporters.export(cq.Workplane().box(40, 20, 10), nominal)
    pos, tris = _box_mesh(40, 20, 10)
    scan = _write_stl(tmp_path / "scan.stl", (pos - [20, 10, 5])[tris])
    runs: list[list[str]] = []
    running = {"now": 0, "max": 0}
    original_run = cad_viewer._run

    async def recording_run(cmd, workdir, stdout_sink=None):
        runs.append([str(c) for c in cmd])
        running["now"] += 1
        running["max"] = max(running["max"], running["now"])
        try:
            return await original_run(cmd, workdir, stdout_sink)
        finally:
            running["now"] -= 1

    monkeypatch.setattr(cad_viewer, "_run", recording_run)
    _viewer.response = {"submitted": True, "selected": []}
    out = json.loads(await _call(file_path=nominal, compare_models=[scan], align="none"))
    second = out["comparison"]["models"][0]
    assert second["deviation"]["within_tolerance_ratio"] == 1.0
    flags = [next(c for c in cmd if c.startswith("--")) for cmd in runs]
    assert sorted(flags) == ["--base-surface", "--compare", "--file", "--file"]
    # ① ② ① の細かい三角形は同時に動く（既定の parallel_loads = 3）。
    assert running["max"] >= 2
    compare_cmd = next(cmd for cmd in runs if "--compare" in cmd)
    options = json.loads(compare_cmd[compare_cmd.index("--options") + 1])
    assert options["base_surface_file"].endswith(".npz") and Path(options["base_surface_source"]) == Path(nominal)
    assert any(p.suffix == ".npz" for p in (tmp_path / "cad_cache").iterdir())

    runs.clear()
    _viewer.response = {"submitted": True, "selected": []}
    again = json.loads(await _call(file_path=nominal, compare_models=[scan], align="none"))
    assert again["comparison"]["models"][0]["deviation"]["within_tolerance_ratio"] == 1.0
    # 2 回目は ① ② を合わせて偏差を足したデータ（比較のキャッシュ）をそのまま使い、どのサブプロセスも動かさない。
    assert runs == []

    # ② のファイルが変われば比較だけ作り直す（① と ① の細かい三角形はキャッシュから）。
    import os

    _write_stl(Path(scan), (pos - [20, 10, 5.01])[tris])
    st = os.stat(scan)
    os.utime(scan, ns=(st.st_atime_ns, st.st_mtime_ns + 10_000_000))
    runs.clear()
    _viewer.response = {"submitted": True, "selected": []}
    third = json.loads(await _call(file_path=nominal, compare_models=[scan], align="none"))
    assert third["comparison"]["models"][0]["deviation"]["within_tolerance_ratio"] == 1.0
    assert sorted(next(c for c in cmd if c.startswith("--")) for cmd in runs) == ["--compare", "--file"]


@pytest.mark.asyncio
async def test_compare_models_load_one_at_a_time_with_parallel_loads_1(env, tmp_path, monkeypatch) -> None:
    pos, tris = _box_mesh(40, 20, 10)
    nominal = _write_stl(tmp_path / "nominal.stl", pos[tris])
    scan = _write_stl(tmp_path / "scan.stl", pos[tris])
    original_setting = cad_viewer._setting
    monkeypatch.setattr(cad_viewer, "_setting", lambda name, default: 1 if name == "cad_viewer_parallel_loads" else original_setting(name, default))
    running = {"now": 0, "max": 0}
    original_run = cad_viewer._run

    async def recording_run(cmd, workdir, stdout_sink=None):
        running["now"] += 1
        running["max"] = max(running["max"], running["now"])
        try:
            return await original_run(cmd, workdir, stdout_sink)
        finally:
            running["now"] -= 1

    monkeypatch.setattr(cad_viewer, "_run", recording_run)
    _viewer.response = {"submitted": True, "selected": []}
    out = json.loads(await _call(file_path=nominal, compare_models=[scan, scan], align="none"))
    assert len(out["comparison"]["models"]) == 2
    assert running["max"] == 1


def test_comparison_entries_are_capped_at_three() -> None:
    # LLM が書いたビューア用データに比較モデルが 4 個以上あっても、②③④ の印（_MARKS）の外を指さない。
    data = {"comparisons": [{"error": str(i)} for i in range(5)] + ["broken"]}
    entries = cad_viewer._comparison_entries(data)
    assert [e["error"] for e in entries] == ["0", "1", "2"]
    summary = cad_viewer._comparison_summary(data, None, [], 0.1)
    assert [m["model"] for m in summary["models"]] == ["②", "③", "④"]


@pytest.mark.asyncio
async def test_compare_models_swap_makes_the_chosen_model_the_base(env, tmp_path) -> None:
    pos, tris = _box_mesh(40, 20, 10)
    nominal = _write_stl(tmp_path / "nominal.stl", pos[tris])
    scan = _write_stl(tmp_path / "scan.stl", (pos * [1.01, 1, 1])[tris])
    wide = _write_stl(tmp_path / "wide.stl", (pos * [1.02, 1, 1])[tris])

    async def on_show(props):
        # 1 回目は ③ を「① にする」、2 回目（入れ替えて開き直したビューア）で確定する。
        if len(_viewer.shown) == 1:
            _viewer.response = {"submitted": False, "selected": [], "swap_models": 1}
        else:
            _viewer.response = {"submitted": True, "selected": [{"kind": "face", "id": 0}]}
        return props["data"]["bbox"]["size"][0]

    _viewer.on_show = on_show
    text = await _call(file_path=nominal, compare_models=[scan, wide], align="none")
    assert len(_viewer.shown) == 2
    first, second = (s["data"] for s in _viewer.shown)
    # 1 回目は nominal（幅 40）が ①、2 回目は wide（幅 40.8）が ① で、nominal が ③ の位置に入る。
    assert first["bbox"]["size"][0] == pytest.approx(40) and second["bbox"]["size"][0] == pytest.approx(40.8)
    assert second["comparisons"][1]["bbox"]["size"][0] == pytest.approx(40) and second["comparisons"][1]["deviation"]["values"]
    assert second["comparisons"][0]["bbox"]["size"][0] == pytest.approx(40.4)
    assert "swapped ① and ③" in text
    # 入れ替えは「閉じた」とチャットに出さない。
    assert len(_viewer.echoed) == 1
    out = json.loads(text.split("\n", 1)[1])
    assert out["comparison"]["base"].endswith("wide.stl")
    assert [m["path"].rsplit("\\", 1)[-1].rsplit("/", 1)[-1] for m in out["comparison"]["models"]] == ["scan.stl", "nominal.stl"]


@pytest.mark.asyncio
async def test_compare_models_errors(env, tmp_path) -> None:
    pos, tris = _box_mesh(10, 10, 10)
    scan = _write_stl(tmp_path / "scan.stl", pos[tris])
    out = await _call(file_path=scan, compare_models=[str(tmp_path / "none.stl")])
    assert out.startswith("Error: compare_models ②: the file does not exist")
    dxf = tmp_path / "a.dxf"
    dxf.write_text("0\nEOF\n")
    assert "a DXF is 2D" in await _call(file_path=scan, compare_models=[scan, str(dxf)])
    assert "at most 3 models" in await _call(file_path=scan, compare_models=[scan] * 4)
    assert "align must be" in await cad_viewer._show_cad_viewer("q", scan, "", None, {}, "", [scan], "nope")
    assert _viewer.shown == []


@pytest.mark.asyncio
async def test_compare_models_swap_with_the_second_model_is_not_a_close(env, tmp_path) -> None:
    # ② の位置は 0（False と取り違えて「閉じた」にしない）。
    pos, tris = _box_mesh(40, 20, 10)
    nominal = _write_stl(tmp_path / "nominal.stl", pos[tris])
    scan = _write_stl(tmp_path / "scan.stl", (pos * [1.01, 1, 1])[tris])

    async def on_show(props):
        if len(_viewer.shown) == 1:
            _viewer.response = {"submitted": False, "selected": [], "swap_models": 0}
        else:
            _viewer.response = {"submitted": True, "selected": []}
        return None

    _viewer.on_show = on_show
    text = await _call(file_path=nominal, compare_models=[scan])
    assert len(_viewer.shown) == 2 and "swapped ① and ②" in text
    assert _viewer.shown[1]["data"]["bbox"]["size"][0] == pytest.approx(40.4)
    assert len(_viewer.echoed) == 1


@pytest.mark.asyncio
async def test_compare_models_reorder_by_the_viewer_ai(env, tmp_path) -> None:
    # ビューアの AI の reorder_models: [2, 0, 1] = 新しい ① に今の ③、② に今の ①、③ に今の ②。
    pos, tris = _box_mesh(40, 20, 10)
    nominal = _write_stl(tmp_path / "nominal.stl", pos[tris])
    scan = _write_stl(tmp_path / "scan.stl", (pos * [1.01, 1, 1])[tris])
    wide = _write_stl(tmp_path / "wide.stl", (pos * [1.02, 1, 1])[tris])

    async def on_show(props):
        if len(_viewer.shown) == 1:
            _viewer.response = {"submitted": False, "selected": [], "swap_models": [2, 0, 1]}
        else:
            _viewer.response = {"submitted": True, "selected": []}
        return None

    _viewer.on_show = on_show
    text = await _call(file_path=nominal, compare_models=[scan, wide], align="none")
    assert len(_viewer.shown) == 2
    second = _viewer.shown[1]["data"]
    assert second["bbox"]["size"][0] == pytest.approx(40.8)
    assert [c["bbox"]["size"][0] for c in second["comparisons"]] == [pytest.approx(40), pytest.approx(40.4)]
    assert "reordered the models" in text
    assert len(_viewer.echoed) == 1


@pytest.mark.asyncio
async def test_reorder_keeps_the_viewer_ai_conversation(env, tmp_path) -> None:
    # 並べ替えて開き直しても、右のパネルの AI とのやり取りは続く（ブラウザの控えの ID と、並べ替えが済んだ旨を渡す）。
    # メインの AI の指示は、開き直したビューアで初めからやり直さない（続きはやり取りの中にある）。
    pos, tris = _box_mesh(40, 20, 10)
    nominal = _write_stl(tmp_path / "nominal.stl", pos[tris])
    scan = _write_stl(tmp_path / "scan.stl", (pos * [1.01, 1, 1])[tris])

    async def on_show(props):
        target = cad_viewer._SAVE_TARGETS[props["save_id"]]
        if len(_viewer.shown) == 1:
            target.ai_summary = (3, "summary")
            _viewer.response = {"submitted": False, "selected": [], "swap_models": [1, 0], "ai_carry": "carry-1"}
        else:
            assert target.ai_summary == (3, "summary")
            _viewer.response = {"submitted": True, "selected": []}
        return None

    _viewer.on_show = on_show
    await _call(file_path=nominal, compare_models=[scan], viewer_ai_instruction="② を基準にして", viewer_ai_return_result=True)
    first, second = _viewer.shown
    assert first["ai_instruction"] == "② を基準にして" and first["ai_return_result"] is True and "ai_carry" not in first
    assert second["ai_carry"] == "carry-1" and "do not reorder again" in second["ai_note"] and "ai_instruction" not in second


def _step_box(path: Path, hole: float = 0.0) -> str:
    cq = pytest.importorskip("cadquery")
    shape = cq.Workplane("XY").box(40, 20, 10)
    if hole:
        shape = shape.faces(">Z").workplane().hole(hole)
    cq.exporters.export(shape, str(path))
    return str(path)


@pytest.mark.asyncio
async def test_open_model_reopens_with_a_new_version_and_can_go_back(env, tmp_path) -> None:
    # ビューアの AI が形を変えたファイルを同じビューアで開き、前の版との差を受け取る。「前のモデル」で色の変更ごと戻れる。
    import math

    before = _step_box(tmp_path / "part.step")
    after = _step_box(tmp_path / "part_v2.step", hole=5)

    async def on_show(props):
        n = len(_viewer.shown)
        sid = props["save_id"]
        target = cad_viewer._SAVE_TARGETS[sid]
        if n == 1:
            assert "can_go_back" not in props
            assert (await cad_viewer.open_previous_model({"save_id": sid}))["ok"] is False
            assert "does not exist" in await cad_viewer._prepare_open_model(target, sid, str(tmp_path / "none.step"), True)
            assert target.prepared is None
            assert await cad_viewer._prepare_open_model(target, sid, after, True) == ""
            _viewer.response = {
                "submitted": False,
                "selected": [],
                "open_model": target.prepared.open_id,
                "colors": {"faces": {"0": "#ff0000"}, "parts": {}},
                "ai_carry": "c1",
            }
            # 開いている間に承認が取り消されても、開き直せる。
            env.set("plan_approved", False)
        elif n == 2:
            assert props["can_go_back"] is True and props["ai_carry"] == "c1"
            note = props["ai_note"]
            info = json.loads(note[note.index("{") :])
            assert "part_v2.step" in note and info["diff"] and info["model"]["check"]
            assert info["diff"]["volume"]["removed"] == pytest.approx(math.pi * 2.5**2 * 10, rel=1e-3)
            res = await cad_viewer.open_previous_model({"save_id": sid})
            assert res["ok"]
            _viewer.response = {"submitted": False, "selected": [], "open_model": res["open_id"], "ai_carry": "c2"}
        else:
            assert "can_go_back" not in props and "went back to the previous model" in props["ai_note"]
            _viewer.response = {"submitted": True, "selected": []}
        return None

    _viewer.on_show = on_show
    text = await _call(file_path=before)
    assert len(_viewer.shown) == 3
    assert _viewer.shown[1]["data"]["source"]["path"] == after
    third = _viewer.shown[2]["data"]
    assert third["source"]["path"] == before and "#ff0000" in json.dumps(third["faces"][0])
    assert "opened another model" in text and "went back" in text
    assert len(_viewer.echoed) == 1  # 開き直しは「閉じた」と出さない
    assert not cad_viewer._SAVE_TARGETS


@pytest.mark.asyncio
async def test_open_model_that_cannot_be_read_keeps_the_viewer(env, tmp_path) -> None:
    # 開けないファイル（壊れた STEP）は、ビューアを閉じる前に分かる。STL は差を取らずに開く。
    before = _step_box(tmp_path / "part.step")
    broken = tmp_path / "broken.step"
    broken.write_text("not a step file", encoding="utf-8")

    async def on_show(props):
        sid = props["save_id"]
        target = cad_viewer._SAVE_TARGETS[sid]
        assert await cad_viewer._prepare_open_model(target, sid, str(broken), True)
        assert target.prepared is None
        assert await cad_viewer._prepare_open_model(target, sid, str(_cube_stl(tmp_path)), True) == ""
        assert "can be compared" in target.prepared.note
        # 同じファイルとは比べない。
        assert await cad_viewer._prepare_open_model(target, sid, before, True) == ""
        assert "already shown" in target.prepared.note
        # ID の合わない答えでは開き直さない。
        _viewer.response = {"submitted": True, "selected": [], "open_model": "other"}
        return None

    _viewer.on_show = on_show
    await _call(file_path=before)
    assert len(_viewer.shown) == 1


def test_swap_order_rejects_bad_orders(tmp_path) -> None:
    scan = tmp_path / "scan.stl"
    scan.write_bytes(b"x")
    data = {"comparisons": [{"inputPath": str(scan)}, {"inputPath": str(scan)}]}
    assert cad_viewer._swap_order(1, data) == [2, 1, 0]
    assert cad_viewer._swap_order(True, data) == [1, 0, 2]
    assert cad_viewer._swap_order([0, 2, 1], data) == [0, 2, 1]
    assert cad_viewer._swap_order([0, 1, 2], data) is None  # 変わらない
    assert cad_viewer._swap_order([0, 0, 1], data) is None
    assert cad_viewer._swap_order([1, 0], data) is None  # 数が合わない
    assert cad_viewer._swap_order(False, data) is None
    missing = {"comparisons": [{"inputPath": str(tmp_path / "none.stl")}]}
    assert cad_viewer._swap_order([1, 0], missing) is None


def test_valid_local_axis_of_a_compared_model() -> None:
    # ②③④ の座標系は ① のデータに無いので、ビューアが ① の座標に動かしたもの（local_axis_def）を使う。
    data = {"localAxes": [{"id": 0, "origin": [0, 0, 0], "x": [1, 0, 0], "y": [0, 1, 0], "z": [0, 0, 1]}], "comparisons": [{}]}
    axis_def = {"id": 1, "model": 1, "sourceId": 0, "origin": [1, 2, 3], "x": [0, 1, 0], "y": [-1, 0, 0], "z": [0, 0, 1], "rightHanded": True}
    axis = cad_viewer._valid_local_axis(data, 1, axis_def)
    assert axis is not None and axis["model"] == "②" and axis["origin"] == [1.0, 2.0, 3.0] and axis["id"] == 0
    summary = cad_viewer._local_axis_summary(axis)
    assert summary["model"] == "②" and "model_note" in summary
    # 比較モデルが無い番号・形の壊れたものは使わない（① の ID だけを見る）。
    assert cad_viewer._valid_local_axis(data, 0, {**axis_def, "model": 2})["origin"] == [0, 0, 0]
    assert cad_viewer._valid_local_axis(data, 5, {**axis_def, "x": [1, 0]}) is None


def test_subprocess_timeout_uses_the_viewer_timeout(monkeypatch) -> None:
    # 開くまでの変換も 3D ビューア専用のタイムアウトで打ち切る（[scripts] timeout より短くはしない。0 以下は無期限）。
    monkeypatch.setattr(tools._state, "_SCRIPT_TIMEOUT", 300)
    monkeypatch.setattr(tools._state, "_LLM_CONFIG", SimpleNamespace(show_cad_viewer_timeout_seconds=43200))
    assert cad_viewer._subprocess_timeout() == 43200
    monkeypatch.setattr(tools._state, "_LLM_CONFIG", SimpleNamespace(show_cad_viewer_timeout_seconds=60))
    assert cad_viewer._subprocess_timeout() == 300
    monkeypatch.setattr(tools._state, "_LLM_CONFIG", SimpleNamespace(show_cad_viewer_timeout_seconds=0))
    assert cad_viewer._subprocess_timeout() is None


@pytest.mark.asyncio
async def test_compare_models_selection_on_the_compared_model(env, tmp_path) -> None:
    # ② の上で選んだ要素は model 付きで受け取り、選択結果ファイルにそのモデルの情報と ① への変換を入れる。
    pos, tris = _box_mesh(40, 20, 10)
    nominal = _write_stl(tmp_path / "nominal.stl", pos[tris])
    scan = _write_stl(tmp_path / "scan.stl", (pos * [1.01, 1, 1])[tris])
    _viewer.response = {
        "submitted": True,
        "selected": [{"kind": "face", "id": 0}, {"kind": "face", "id": 1, "model": 1}, {"kind": "face", "id": 999, "model": 1}, {"kind": "face", "id": 0, "model": 3}],
        "measurements": [{"type": "distance", "distance": 1.0, "points": [[0, 0, 0], [1, 0, 0]], "items": [{"kind": "face", "id": 1, "model": 1}, None]}],
    }
    out = json.loads(await _call(file_path=nominal, compare_models=[scan]))
    assert out["selected_count"] == 2 and out["selected_by_kind"] == {"face": 1}
    assert out["selected_by_model"] == {"①": {"face": 1}, "②": {"face": 1}}
    assert out["measurements"][0]["items"][0] == {"model": "②", "kind": "face", "id": 1}
    sel = json.loads(open(out["selection_file"], encoding="utf-8").read())
    second = [s for s in sel["selected"] if s.get("model") == "②"]
    assert len(second) == 1 and second[0]["id"] == 1 and len(second[0]["to_base_transform"]) == 4
    assert "compare_note" in sel
    # ② の要素だけでもボタンの種類は ① と ② の持つものすべて。
    assert set(_viewer.shown[0]["select"]) >= {"face", "edge"}


class _FakeAiModel:
    """右のパネルの AI（viewer_ai_step）が呼ぶモデルの代わり。bind_tools の引数と受け取ったメッセージを記録する。"""

    def __init__(self, tool_calls, content="") -> None:
        self.tool_calls = tool_calls
        self.content = content
        self.bound: list[tuple[list, dict]] = []
        self.messages: list = []

    def bind_tools(self, tools_, **kwargs):
        self.bound.append((tools_, kwargs))
        return self

    async def ainvoke(self, messages):
        self.messages = messages
        return SimpleNamespace(tool_calls=self.tool_calls, content=self.content)


@pytest.mark.asyncio
async def test_viewer_ai_step_while_the_viewer_is_open(env, tmp_path, monkeypatch) -> None:
    # 右のパネルの AI: ビューアを出している間だけ（save_id が生きている間・同じ会話から）1 手を返す。
    import src.llm as llm
    from src.cad import viewer_ai as viewer_ai_mod

    model = _FakeAiModel(
        [
            {
                "name": "viewer_step",
                "args": {
                    "actions": [{"op": "select", "kind": "face", "where": {"normal": "z"}}, {"op": "teleport"}, {"op": "view", "name": "XY+"}],
                    "reply": "上の面を選びました",
                    "done": True,
                },
            }
        ]
    )
    roles: list[str] = []

    async def fake_build_model(config, role="main", **kwargs):
        roles.append(role)
        return model

    monkeypatch.setattr(llm, "build_model", fake_build_model)
    monkeypatch.setattr(tools._state, "_LLM_CONFIG", SimpleNamespace(bin_path=[], cad_viewer_max_iterations=37, subagent_max_iterations=5))

    async def on_show(props):
        # 周回の上限は [cad_viewer] max_iterations（[subagent] max_iterations とは別）。
        assert props["ai_enabled"] is True and props["ai_max_rounds"] == 37
        payload = {"save_id": props["save_id"], "log": [{"role": "user", "text": "上の面を選んで"}], "context": {"model": {"counts": {"faces": 6}}}, "client_ops": list(viewer_ai_mod._OPS)}
        # 古い画面（当てられる操作が足りない・送ってこない）は AI を呼ばずに再読み込みを頼む。
        stale = await cad_viewer.viewer_ai_step({**payload, "client_ops": ["select"]})
        assert stale["ok"] is False and "F5" in stale["error"]
        assert (await cad_viewer.viewer_ai_step({k: v for k, v in payload.items() if k != "client_ops"}))["ok"] is False
        ok = await cad_viewer.viewer_ai_step(payload)
        # 別の会話からは使えない。
        env.set("thread_id", "other-thread")
        other = await cad_viewer.viewer_ai_step(payload)
        env.set("thread_id", _THREAD)
        empty = await cad_viewer.viewer_ai_step({**payload, "log": []})
        return ok, other, empty

    _viewer.on_show = on_show
    _viewer.response = {
        "submitted": True,
        "selected": [{"kind": "face", "id": 1}],
        "ai_log": [{"role": "user", "text": "上の面を選んで"}, {"role": "ai", "text": "x" * 2000}, {"role": "bogus", "text": "?"}],
    }
    out = json.loads(await _call(file_path=str(_cube_stl(tmp_path))))
    ok, other, empty = _viewer.on_show_result
    # 操作を 1 つ捨てたので、AI が done としても続けさせる（捨てた理由を見て直せるように）。
    assert ok["ok"] is True and ok["done"] is False and ok["reply"] == "上の面を選びました"
    # 知らない操作は捨て、向き・列挙の値は直す。
    assert ok["actions"] == [{"op": "select", "kind": "face", "where": {"normal": {"dir": "+Z"}}}, {"op": "view", "name": "xy+"}]
    assert any("teleport" in d for d in ok["dropped"])
    # 関数を 1 つに絞って必ず呼ばせる（llama-server は関数名を指す tool_choice を無視する）。
    assert model.bound[0][1] == {"tool_choice": "required"} and model.bound[0][0][0]["function"]["name"] == "viewer_step"
    assert roles == ["sub"]
    assert "Current viewer context" in model.messages[-1].content and "上の面を選んで" in model.messages[-1].content
    assert other == {"ok": False, "error": "This viewer belongs to another conversation."}
    assert empty["ok"] is False
    # 確定したら、AI とのやり取りをメインの AI へ伝える（1 件は縮める・知らない role は捨てる）。
    assert [e["role"] for e in out["viewer_ai_log"]] == ["user", "ai"]
    assert len(out["viewer_ai_log"][1]["text"]) <= 600
    assert "do not redo those operations" in out["viewer_ai_note"]
    # ビューアを閉じた後は使えない。
    after = await cad_viewer.viewer_ai_step({"save_id": _viewer.shown[0]["save_id"], "log": [{"role": "user", "text": "x"}]})
    assert after["ok"] is False


@pytest.mark.asyncio
async def test_viewer_ai_step_prepares_the_model_to_open(env, tmp_path, monkeypatch) -> None:
    # open_model は backend が読み込んでから open_id を付けて返す。開けなければ操作を外し、理由を AI へ返して続けさせる。
    import src.llm as llm
    from src.cad import viewer_ai as viewer_ai_mod

    monkeypatch.setattr(tools._state, "_LLM_CONFIG", SimpleNamespace(bin_path=[], skills_dir=None))
    paths = [str(tmp_path / "none.stl"), str(_cube_stl(tmp_path))]

    async def fake_build_model(config, role="main", **kwargs):
        actions = [{"op": "fit"}, {"op": "open_model", "path": paths.pop(0), "compare": False}]
        return _FakeAiModel([{"name": "viewer_step", "args": {"actions": actions, "reply": "開きます", "done": True}}])

    monkeypatch.setattr(llm, "build_model", fake_build_model)

    async def on_show(props):
        payload = {"save_id": props["save_id"], "log": [{"role": "user", "text": "開いて"}], "context": {}, "client_ops": list(viewer_ai_mod._OPS)}
        return [await cad_viewer.viewer_ai_step(payload), await cad_viewer.viewer_ai_step(payload)]

    _viewer.on_show = on_show
    await _call(file_path=str(_cube_stl(tmp_path)))
    bad, good = _viewer.on_show_result
    assert [a["op"] for a in bad["actions"]] == ["fit"] and bad["done"] is False and "open_id" not in bad
    assert "does not exist" in bad["dropped"][0]
    assert good["open_id"] and good["actions"][-1]["op"] == "open_model"


@pytest.mark.asyncio
async def test_viewer_ai_waits_for_a_long_script_and_knows_the_chat(env, tmp_path, monkeypatch) -> None:
    """長いスクリプトは何周かに分けて待ち（その間 AI は呼ばない）、止める・閉じると止まる。チャットの依頼と添付も見せる。"""
    import src.llm as llm
    from src.cad import viewer_ai as viewer_ai_mod
    from src.tools import _script_job

    monkeypatch.setattr(tools._state, "_LLM_CONFIG", SimpleNamespace(bin_path=[], skills_dir=Path(__file__).parents[1] / "skills"))
    monkeypatch.setattr(cad_viewer, "_AI_JOB_WAIT_SECONDS", 0.05)
    env.set("user_texts", ["この写真から3dモデルを作って"])
    folder = cad_viewer._resolve_exec_workdir()
    (folder / "uploads" / "t1").mkdir(parents=True)
    (folder / "uploads" / "t1" / "photo.jpg").write_bytes(b"x")
    (folder / "m.json").write_text('{"dimensions": {"width": 1}, "views": []}', encoding="utf-8")
    release, stopped, models = asyncio.Event(), [], []

    async def fake_tool(tool_obj, args, target):
        await release.wait()
        return "[exit code] 0", None

    async def fake_cancel(thread_id, owner=None):
        stopped.append(owner)
        return True

    async def fake_build_model(config, role="main", **kwargs):
        models.append(_FakeAiModel([{"name": "run_script_background", "args": {"skill_name": "image-measure", "script_filename": "measure_box.py"}}]))
        return models[-1]

    monkeypatch.setattr(cad_viewer, "_run_viewer_ai_tool", fake_tool)
    monkeypatch.setattr(_script_job, "cancel_background_script_jobs_for_thread", fake_cancel)
    monkeypatch.setattr(llm, "build_model", fake_build_model)

    async def on_show(props):
        payload = {"save_id": props["save_id"], "log": [{"role": "user", "text": "測って"}], "context": {}, "client_ops": list(viewer_ai_mod._OPS)}
        first = await cad_viewer.viewer_ai_step(payload)
        second = await cad_viewer.viewer_ai_step({**payload, "log": [*payload["log"], {"role": "ai", "text": ""}]})
        assert len(models) == 1 and not first["found"] and not second["found"]
        assert first["done"] is False and second["done"] is False
        release.set()
        third = await cad_viewer.viewer_ai_step(payload)
        assert len(models) == 1 and "[exit code] 0" in third["found"] and third["done"] is False
        release.clear()
        await cad_viewer.viewer_ai_step(payload)  # もう一度始める
        assert (await cad_viewer.viewer_ai_step({"save_id": props["save_id"], "stop": True}))["ok"] and len(stopped) == 1
        await cad_viewer.viewer_ai_step(payload)  # 動いたまま、別の指示を出す
        await cad_viewer.viewer_ai_step({**payload, "log": [*payload["log"], {"role": "user", "text": "やめて色を変えて"}]})
        assert len(stopped) == 2 and len(models) == 4
        return True

    _viewer.on_show = on_show
    await _call(file_path=str(_cube_stl(tmp_path)))
    assert _viewer.on_show_result is True
    assert len(stopped) == 3 and all(stopped)  # 閉じたときも、動いているものを止める
    system = models[0].messages[0].content
    assert "この写真から3dモデルを作って" in system and "photo.jpg" in system and "m.json" in system
    assert "run_script_background" in [getattr(x, "name", "") for x in models[0].bound[0][0]]


@pytest.mark.asyncio
async def test_viewer_ai_can_be_disabled(env, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(tools._state, "_LLM_CONFIG", SimpleNamespace(bin_path=[], cad_viewer_ai_enabled=False))

    async def on_show(props):
        assert props["ai_enabled"] is False
        return await cad_viewer.viewer_ai_step({"save_id": props["save_id"], "log": [{"role": "user", "text": "x"}], "client_ops": ["zebra"]})

    _viewer.on_show = on_show
    await _call(file_path=str(_cube_stl(tmp_path)))
    assert _viewer.on_show_result["ok"] is False and "ai_enabled" in _viewer.on_show_result["error"]
    # AI が使えないときに指示を任せようとしたら、ビューアを出さずにメインの AI へ伝える。
    shown = len(_viewer.shown)
    out = await _call(file_path=str(_cube_stl(tmp_path)), viewer_ai_instruction="上の面を選んで")
    assert out.startswith("Error:") and "ai_enabled" in out and len(_viewer.shown) == shown


@pytest.mark.asyncio
async def test_delegate_an_instruction_to_the_viewer_ai(env, tmp_path, monkeypatch) -> None:
    # メインの AI が任せた指示は props でビューアへ渡り、利用者が結果を返すのを認めたらその結果として返す。
    _viewer.response = {
        "submitted": True,
        "selected": [{"kind": "face", "id": 1}],
        "ai_log": [{"role": "user", "text": "上の面を選んで"}, {"role": "ai", "text": "上の面を選びました"}],
        "ai_task_done": True,
    }
    out = json.loads(await _call(file_path=str(_cube_stl(tmp_path)), viewer_ai_instruction="  上の面を選んで ", viewer_ai_return_result=True))
    props = _viewer.shown[-1]
    assert props["ai_instruction"] == "上の面を選んで" and props["ai_return_result"] is True
    assert out["status"] == "done_by_viewer_ai" and "viewer_ai_instruction you gave" in out["next_step"]
    assert out["selected_count"] == 1 and [e["role"] for e in out["viewer_ai_log"]] == ["user", "ai"]

    # 結果を求めない指定では、利用者が確定する（いつもの確定と同じ答え）。
    _viewer.response = {"submitted": True, "selected": [], "ai_log": [{"role": "user", "text": "x"}]}
    out = json.loads(await _call(file_path=str(_cube_stl(tmp_path)), viewer_ai_instruction="x"))
    assert _viewer.shown[-1]["ai_return_result"] is False and out["status"] == "confirmed"

    # 指示が無ければ props に入れない。結果を求めるだけの指定はエラー。
    await _call(file_path=str(_cube_stl(tmp_path)))
    assert "ai_instruction" not in _viewer.shown[-1]
    err = await _call(file_path=str(_cube_stl(tmp_path)), viewer_ai_return_result=True)
    assert err.startswith("Error: viewer_ai_return_result needs viewer_ai_instruction")


@pytest.mark.asyncio
async def test_alignment_can_be_cancelled_from_the_viewer(env, tmp_path, monkeypatch) -> None:
    """「キャンセル」（cad_viewer_align_status の cancel）で位置合わせを止めると、位置を変えずに cancelled を返す。"""
    pos, tris = _box_mesh(40, 20, 10)
    nominal = _write_stl(tmp_path / "nominal.stl", pos[tris])
    T_true = np.eye(4)
    T_true[:3, 3] = [1.0, -0.5, 0.25]
    scan = _write_stl(tmp_path / "scan.stl", _moved(T_true, pos)[tris])
    real = cad_viewer._ensure_align_shared

    async def on_show(props):
        sid = props["save_id"]
        state = cad_viewer._ALIGN_STATES[sid]
        before = state.models[0].transform.copy()

        def shared_then_cancel(st, need):
            real(st, need)
            # 計算中に利用者が「キャンセル」を押した（索引を作った後、合わせ始める前）。
            assert cad_viewer.align_viewer_status({"save_id": sid})["running"] is True
            cad_viewer.align_viewer_status({"save_id": sid, "cancel": True})

        monkeypatch.setattr(cad_viewer, "_ensure_align_shared", shared_then_cancel)
        res = await cad_viewer.align_viewer_model({"save_id": sid, "models": [0], "method": "bestfit"})
        assert res == {"ok": False, "cancelled": True, "error": "cancelled"}
        assert np.allclose(state.models[0].transform, before)
        monkeypatch.setattr(cad_viewer, "_ensure_align_shared", real)
        # 次の計算はキャンセルの印を消してから始める。
        res = await cad_viewer.align_viewer_model({"save_id": sid, "models": [0], "method": "bestfit"})
        assert res["ok"] and np.allclose(res["results"][0]["transform"]["translation"], T_true[:3, 3], atol=1e-3)

    _viewer.on_show = on_show
    _viewer.response = {"submitted": True, "selected": []}
    await _call(file_path=nominal, compare_models=[scan], align="none")


@pytest.mark.asyncio
async def test_restore_alignment_by_transform_and_save_aligned_compared_model(env, tmp_path) -> None:
    """前に開いたときの位置合わせを method "transform" で戻せ、比較モデルを位置合わせした位置で STL に書き出せる。"""
    pos, tris = _box_mesh(40, 20, 10)
    nominal = _write_stl(tmp_path / "nominal.stl", pos[tris])
    T_true = np.eye(4)
    T_true[:3, 3] = [1.0, -0.5, 0.25]
    scan = _write_stl(tmp_path / "scan.stl", _moved(T_true, pos)[tris])

    async def on_show(props):
        sid = props["save_id"]
        res = await cad_viewer.align_viewer_model(
            {"save_id": sid, "models": [0], "method": "transform", "transforms": {"0": T_true.tolist()}, "alignments": {"0": {"method": "bestfit"}}}
        )
        assert res["ok"] and res["results"][0]["alignment"]["method"] == "bestfit"
        values = np.frombuffer(cad_viewer.viewer_package(res["results"][0]["values_id"]).path.read_bytes(), dtype="<f4")
        assert np.abs(values).max() < 1e-3  # 戻した位置で偏差を求め直した
        missing = await cad_viewer.align_viewer_model({"save_id": sid, "models": [0], "method": "transform", "transforms": {}})
        assert missing["ok"] is False
        # ② を位置合わせした位置で STL に（① の座標 = 元の箱と同じ範囲）。STL のメッシュは STEP にできない。
        saved = await cad_viewer.save_viewer_edits({"save_id": sid, "model": 1, "format": "stl", "aligned": True})
        assert saved["ok"] and saved["path"].endswith(".stl") and "_aligned_" in saved["path"]
        raw = open(saved["path"], "rb").read()
        n = struct.unpack("<I", raw[80:84])[0]
        verts = np.frombuffer(raw[84:], dtype=[("n", "<f4", (3,)), ("v", "<f4", (3, 3)), ("a", "<u2")], count=n)["v"].reshape(-1, 3)
        assert np.allclose(verts.min(axis=0), pos.min(axis=0), atol=1e-3)
        step = await cad_viewer.save_viewer_edits({"save_id": sid, "model": 1, "format": "step"})
        assert step["ok"] is False and "Save it as STL" in step["error"]
        bad = await cad_viewer.save_viewer_edits({"save_id": sid, "model": 3, "format": "stl"})
        assert bad["ok"] is False
        return saved

    _viewer.on_show = on_show
    _viewer.response = {"submitted": True, "selected": []}
    out = json.loads(await _call(file_path=nominal, compare_models=[scan], align="none"))
    assert _viewer.on_show_result["ok"]
    assert any("exported the 3D model" in n for n in out["notes"])


def test_step_schema_accepts_known_names_and_falls_back_to_the_setting(env) -> None:
    assert cad_viewer._step_schema("ap242") == "AP242"
    assert cad_viewer._step_schema(" AP203 ") == "AP203"
    default = cad_viewer._step_schema(None)
    assert default in cad_viewer._STEP_SCHEMAS
    assert cad_viewer._step_schema("AP999") == default
    assert cad_viewer._step_schema(3) == default


def test_triangle_runs_clamps_and_merges_runs() -> None:
    assert cad_viewer._triangle_runs(None, 10) is None
    assert cad_viewer._triangle_runs([[0, 3]], 0) is None
    assert cad_viewer._triangle_runs([["a", 1], [True, 2], [5, 0]], 10) is None
    runs = cad_viewer._triangle_runs([[8, 5], [0, 2], [1, 2], [-3, 1]], 10)
    assert runs.tolist() == [0, 1, 2, 8, 9]


@pytest.mark.asyncio
async def test_normals_flip_and_unify_in_the_viewer_are_saved(env, tmp_path) -> None:
    """ビューアの「法線を反転」はクリックで選んだデータ（モデル）の面すべての表裏を変え、「法線をそろえる」は全データに当てる。
    「保存」の STL と自動保存のビューア用データに残る。"""
    from src.cad.normals import unify_flips
    from src.cad.stl_reader import read_stl

    async def press(props):
        flipped = await cad_viewer.normals_viewer_data({"save_id": props["save_id"], "op": "flip", "models": [0, 7, "x"]})
        no_models = await cad_viewer.normals_viewer_data({"save_id": props["save_id"], "op": "flip", "models": []})
        bad_op = await cad_viewer.normals_viewer_data({"save_id": props["save_id"], "op": "spin"})
        saved = await cad_viewer.save_viewer_edits({"save_id": props["save_id"], "format": "stl"})
        unified = await cad_viewer.normals_viewer_data({"save_id": props["save_id"], "op": "unify"})
        return flipped, no_models, bad_op, saved, unified

    _viewer.on_show = press
    _viewer.response = {"submitted": True, "selected": [], "normals_changed": True}
    out = json.loads(await _call(file_path=str(_cube_stl(tmp_path))))
    flipped, no_models, bad_op, saved, unified = _viewer.on_show_result
    n_faces = len(flipped["results"][0]["flipped"])
    assert flipped["ok"] and [r["model"] for r in flipped["results"]] == [0] and n_faces >= 6
    assert flipped["results"][0]["normal_flips"] == list(range(n_faces)) and flipped["count"] == n_faces
    assert not no_models["ok"] and not bad_op["ok"]
    # 書き出した STL は全体が裏返っている（符号付き体積が負）。
    stl = read_stl(saved["path"])
    assert len(stl.triangles) == 12
    tri = np.asarray(stl.triangles, dtype=np.float64)
    assert np.einsum("ij,ij->i", tri[:, 0], np.cross(tri[:, 1], tri[:, 2])).sum() < 0
    # そろえると閉じた形は外向きに戻り、反転している面は無くなる。
    assert unified["ok"] and unified["count"] == n_faces and unified["results"][0]["normal_flips"] == []
    assert any("reversed or unified face normals" in n for n in out["notes"])
    data = json.loads(open(out["viewer_data"], encoding="utf-8").read())
    assert unify_flips(data) == [] and "normal_flips" not in (data.get("edits") or {})


@pytest.mark.asyncio
async def test_normals_of_compare_models_flip_by_model_and_unify_all(env, tmp_path) -> None:
    """比較モデル ② も、選んだデータとして丸ごと反転でき、「そろえる」は ① と ② の両方に当たる。② の反転は ② の書き出しに残る。"""
    from src.cad.stl_reader import read_stl

    pos, tris = _box_mesh(10, 10, 10)
    nominal = _write_stl(tmp_path / "nominal.stl", pos[tris])
    scan = _write_stl(tmp_path / "scan.stl", pos[tris])

    async def press(props):
        flipped = await cad_viewer.normals_viewer_data({"save_id": props["save_id"], "op": "flip", "models": [1]})
        exported = await cad_viewer.save_viewer_edits({"save_id": props["save_id"], "format": "stl", "model": 1})
        unified = await cad_viewer.normals_viewer_data({"save_id": props["save_id"], "op": "unify"})
        return flipped, exported, unified

    _viewer.on_show = press
    _viewer.response = {"submitted": True, "selected": [], "normals_changed": True}
    out = json.loads(await _call(file_path=nominal, compare_models=[scan], align="none"))
    flipped, exported, unified = _viewer.on_show_result
    assert flipped["ok"] and [r["model"] for r in flipped["results"]] == [1] and flipped["results"][0]["flipped"]
    assert exported["ok"]
    tri = np.asarray(read_stl(exported["path"]).triangles, dtype=np.float64)
    assert np.einsum("ij,ij->i", tri[:, 0], np.cross(tri[:, 1], tri[:, 2])).sum() < 0
    # そろえるは ① ② の両方を見る（① は元から外向きなので変わらず、② は外向きに戻る）。
    assert unified["ok"] and [r["model"] for r in unified["results"]] == [0, 1]
    assert unified["results"][0]["flipped"] == [] and unified["results"][1]["normal_flips"] == []
    assert any("reversed or unified face normals" in n and "②" in n for n in out["notes"])


@pytest.mark.asyncio
async def test_screenshot_button_saves_png_and_tells_the_ai(env, tmp_path) -> None:
    """ビューアの「スクリーンショット」は PNG を作業フォルダに保存して @N に登録し、閉じたときに LLM へ一覧を伝える。"""
    png = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\0" * 32).decode()

    async def press(props):
        first = await cad_viewer.save_viewer_screenshot({"save_id": props["save_id"], "image": png, "label": "  top   view "})
        second = await cad_viewer.save_viewer_screenshot({"save_id": props["save_id"], "image": png})
        bad = await cad_viewer.save_viewer_screenshot({"save_id": props["save_id"], "image": "data:image/jpeg;base64,AAAA"})
        return first, second, bad

    _viewer.on_show = press
    _viewer.response = {"submitted": True, "selected": []}
    out = json.loads(await _call(file_path=str(_cube_stl(tmp_path))))
    first, second, bad = _viewer.on_show_result
    assert first["ok"] and second["ok"] and second["count"] == 2 and first["path"] != second["path"]
    assert not bad["ok"]
    shots = sorted(tools._state._DEFAULT_WORKDIR.glob("_tmp_*/cube_screenshot_*.png"))
    assert len(shots) == 2 and shots[0].read_bytes().startswith(b"\x89PNG")
    note = next(n for n in out["notes"] if "screenshot(s) of the viewer" in n)
    assert first["token"] in note and "(top view)" in note
    assert not (await cad_viewer.save_viewer_screenshot({"save_id": _viewer.shown[0]["save_id"], "image": png}))["ok"]


@pytest.mark.asyncio
async def test_viewer_ai_sees_its_screenshots(env, tmp_path, monkeypatch) -> None:
    """ビューアの AI が撮ったスクリーンショットは次の手番に画像として見せる。断られたら画像なしでやり直し、以後は添えない。"""
    import io

    from PIL import Image

    import src.llm as llm
    from src.cad import viewer_ai as viewer_ai_mod

    buf = io.BytesIO()
    Image.new("RGB", (1600, 900), (200, 10, 10)).save(buf, format="PNG")
    png = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
    step = [{"name": "viewer_step", "args": {"actions": [], "reply": "ok", "done": True}}]
    calls: list[list] = []

    class Model(_FakeAiModel):
        reject = False

        async def ainvoke(self, messages):
            calls.append(messages)
            if Model.reject and isinstance(messages[-1].content, list):
                raise RuntimeError("image input is not supported")
            return await super().ainvoke(messages)

    async def fake_build_model(config, role="main", **kwargs):
        return Model(step)

    monkeypatch.setattr(llm, "build_model", fake_build_model)
    monkeypatch.setattr(tools._state, "_LLM_CONFIG", SimpleNamespace(bin_path=[]))

    async def on_show(props):
        shot = await cad_viewer.save_viewer_screenshot({"save_id": props["save_id"], "image": png, "label": "top"})
        log = [
            {"role": "user", "text": "上から撮って確かめて"},
            {"role": "ai", "text": "撮ります"},
            {"role": "result", "text": f"1: ok\n2: saved screenshot {shot['token']}"},
        ]
        payload = {"save_id": props["save_id"], "log": log, "context": {}, "client_ops": list(viewer_ai_mod._OPS)}
        seen = await cad_viewer.viewer_ai_step(payload)
        Model.reject = True
        rejected = await cad_viewer.viewer_ai_step(payload)
        after = await cad_viewer.viewer_ai_step(payload)
        return shot, seen, rejected, after

    _viewer.on_show = on_show
    _viewer.response = {"submitted": True, "selected": []}
    await _call(file_path=str(_cube_stl(tmp_path)))
    shot, seen, rejected, after = _viewer.on_show_result
    assert seen["ok"] and rejected["ok"] and after["ok"]
    first = calls[0][-1].content
    images = [p for p in first if p["type"] == "image_url"]
    assert len(images) == 1 and images[0]["image_url"]["url"].startswith("data:image/")
    assert any(p["type"] == "text" and shot["token"] in p["text"] and "(top)" in p["text"] for p in first)
    # 画像を読めないモデル: 画像付きで断られ（calls[1]）、画像なし（calls[2]）でやり直す。次からは最初から添えない（calls[3]）。
    assert isinstance(calls[1][-1].content, list)
    assert isinstance(calls[2][-1].content, str) and "cannot be shown to you" in calls[2][-1].content
    assert len(calls) == 4 and isinstance(calls[3][-1].content, str) and "cannot be shown to you" in calls[3][-1].content


@pytest.mark.asyncio
async def test_viewer_ai_connection_error_with_images_does_not_disable_images(env, tmp_path, monkeypatch) -> None:
    """画像付きの呼び出しが接続の失敗・タイムアウトで落ちたときは、画像のせいにしない（やり直さず、以後も画像を添える）。"""
    import io

    import httpx
    from PIL import Image

    import src.llm as llm
    from src.cad import viewer_ai as viewer_ai_mod

    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (200, 10, 10)).save(buf, format="PNG")
    png = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
    step = [{"name": "viewer_step", "args": {"actions": [], "reply": "ok", "done": True}}]
    calls: list[list] = []

    class Model(_FakeAiModel):
        fail = True

        async def ainvoke(self, messages):
            calls.append(messages)
            if Model.fail:
                raise httpx.ReadTimeout("timed out")
            return await super().ainvoke(messages)

    async def fake_build_model(config, role="main", **kwargs):
        return Model(step)

    monkeypatch.setattr(llm, "build_model", fake_build_model)
    monkeypatch.setattr(tools._state, "_LLM_CONFIG", SimpleNamespace(bin_path=[]))

    async def on_show(props):
        shot = await cad_viewer.save_viewer_screenshot({"save_id": props["save_id"], "image": png, "label": "top"})
        log = [
            {"role": "user", "text": "撮って確かめて"},
            {"role": "ai", "text": "撮ります"},
            {"role": "result", "text": f"1: saved screenshot {shot['token']}"},
        ]
        payload = {"save_id": props["save_id"], "log": log, "context": {}, "client_ops": list(viewer_ai_mod._OPS)}
        failed = await cad_viewer.viewer_ai_step(payload)
        Model.fail = False
        ok = await cad_viewer.viewer_ai_step(payload)
        return failed, ok

    _viewer.on_show = on_show
    _viewer.response = {"submitted": True, "selected": []}
    await _call(file_path=str(_cube_stl(tmp_path)))
    failed, ok = _viewer.on_show_result
    assert not failed["ok"] and ok["ok"]
    # 失敗した 1 回だけ（画像なしでやり直さない）、次は画像を添える。
    assert len(calls) == 2
    assert isinstance(calls[1][-1].content, list)
    assert any(p["type"] == "image_url" for p in calls[1][-1].content)


async def _drive(save_id: str, log: list[dict], state: dict | None = None, max_rounds: int = 10) -> list[dict]:
    """ブラウザ（CadViewerBar.tsx の askAi）と同じく、done になるまで viewer_ai_step を呼ぶ。

    AI の発言・ツールの結果（found）をやり取りに足し、要約した先頭（log_base）の後ろだけを送る。state["base"] に log_base を持つ。
    """
    from src.cad import viewer_ai as viewer_ai_mod

    state = state if state is not None else {}
    steps: list[dict] = []
    for _ in range(max_rounds):
        base = state.get("base", 0)
        r = await cad_viewer.viewer_ai_step(
            {"save_id": save_id, "log": log[base:], "log_base": base, "context": {}, "client_ops": list(viewer_ai_mod._OPS)}
        )
        steps.append(r)
        if isinstance(r.get("log_base"), int):
            state["base"] = r["log_base"]
        if not r["ok"]:
            break
        log.append({"role": "ai", "text": r["reply"] or "(no reply)"})
        if r["found"]:
            log.append({"role": "result", "text": r["found"]})
        if r["done"]:
            break
    return steps


@pytest.mark.asyncio
async def test_viewer_ai_searches_files_before_acting(env, tmp_path, monkeypatch) -> None:
    """ビューアの AI は Read・Glob・Grep（とナレッジ）で調べてから操作できる。

    サブエージェントの ReAct ループの 1 周と同じく 1 手は LLM 1 回: ツールを呼んだら実行して found で返し、done を false にする
    （ブラウザが結果をやり取りに足し、次の周回で AI が見る）。回数の制限は無い。
    """
    import src.llm as llm

    spec = tmp_path / "spec.txt"
    spec.write_text("穴の公差: ±0.05\n", encoding="utf-8")
    replies = [
        [{"name": "Read", "args": {"file_path": str(spec)}, "id": "c1"}],
        [{"name": "Read", "args": {"file_path": str(spec)}, "id": "c2"}, {"name": "Glob", "args": {"pattern": "*.txt", "path": str(tmp_path)}, "id": "c3"}],
        [{"name": "viewer_step", "args": {"actions": [{"op": "view", "name": "iso"}], "reply": "公差は ±0.05 です", "done": True}, "id": "c4"}],
    ]
    seen: list[list] = []
    bound_names: list[list[str]] = []

    class Model:
        def bind_tools(self, tools_, **kwargs):
            names = [tl["function"]["name"] if isinstance(tl, dict) else tl.name for tl in tools_]

            class Bound:
                async def ainvoke(self, messages):
                    seen.append(list(messages))
                    bound_names.append(names)
                    return SimpleNamespace(tool_calls=replies[len(seen) - 1], content="")

            return Bound()

    async def fake_build_model(config, role="main", **kwargs):
        return Model()

    monkeypatch.setattr(llm, "build_model", fake_build_model)
    monkeypatch.setattr(tools._state, "_LLM_CONFIG", SimpleNamespace(bin_path=[], file_tools_duplicate_guard_enabled=False))
    log = [{"role": "user", "text": "spec.txt の穴の公差を調べて"}]

    async def on_show(props):
        return await _drive(props["save_id"], log)

    _viewer.on_show = on_show
    _viewer.response = {"submitted": True, "selected": []}
    await _call(file_path=str(_cube_stl(tmp_path)))
    steps = _viewer.on_show_result
    assert len(steps) == 3 and all(st["ok"] for st in steps)
    # ツールを呼んだ手は操作なしで続ける。結果は found で返す。
    assert steps[0]["done"] is False and steps[0]["actions"] == [] and "tool Read" in steps[0]["found"] and "±0.05" in steps[0]["found"]
    assert steps[1]["done"] is False and "tool Read" in steps[1]["found"] and "tool Glob" in steps[1]["found"]
    assert steps[2]["done"] and steps[2]["reply"] == "公差は ±0.05 です" and steps[2]["actions"] == [{"op": "view", "name": "iso"}]
    # ツールは毎回すべて持たせる（回数で減らさない）。ナレッジは無効なので持たせない。
    assert all(names == ["viewer_step", "Read", "Glob", "Grep", "analyze_image", "Write", "Edit"] for names in bound_names)
    assert "Files and knowledge" in seen[0][0].content and "search_documents" not in seen[0][0].content
    # 前の周回のツールの結果は、やり取り（結果）として次の周回に見せる。
    assert "±0.05" in seen[1][-1].content and "tool Read" in seen[1][-1].content
    assert log[-1]["role"] == "ai" and log[2]["role"] == "result" and log[2]["text"].startswith("tool Read")


@pytest.mark.asyncio
async def test_viewer_ai_conversation_is_compacted(env, tmp_path, monkeypatch) -> None:
    """ビューアの AI のやり取りはサブエージェントと同じ context_compaction で要約する（長さで捨てない）。

    要約した先頭の件数を log_base で返し、ブラウザは次からその後ろだけを送る。log_base が 0（会話を消した）なら要約は捨てる。
    """
    from langchain_core.messages import AIMessage

    import src.llm as llm
    from src.cad import viewer_ai as viewer_ai_mod

    prompt = tmp_path / "compaction_prompt.md"
    prompt.write_text("要約してください", encoding="utf-8")
    cfg = SimpleNamespace(
        context_compaction_enabled=True,
        context_compaction_min_messages_to_compact=4,
        context_compaction_token_threshold=10**9,
        context_compaction_single_request_token_threshold=1000,
        context_compaction_keep_recent_iterations=1,
        context_compaction_prompt_path=prompt,
        context_compaction_summary_source_max_chars=2000,
        context_compaction_skill_reattach_max_chars_per_skill=12000,
        context_compaction_skill_reattach_total_max_chars=36000,
    )
    monkeypatch.setattr(cad_viewer, "_viewer_ai_compaction_config", lambda: cfg)
    usage = {"total_tokens": 5000}
    step_inputs: list[list] = []
    summaries: list[str] = []

    class Model:
        async def ainvoke(self, messages):  # 要約の呼び出し
            summaries.append(messages[0].content)
            return AIMessage(content="穴を赤くした")

        def bind_tools(self, tools_, **kwargs):
            class Bound:
                async def ainvoke(self, messages):
                    step_inputs.append(list(messages))
                    return SimpleNamespace(
                        tool_calls=[{"name": "viewer_step", "args": {"actions": [], "reply": "ok", "done": True}, "id": "s"}],
                        content="",
                        usage_metadata=dict(usage),
                    )

            return Bound()

    async def fake_build_model(config, role="main", **kwargs):
        return Model()

    monkeypatch.setattr(llm, "build_model", fake_build_model)
    monkeypatch.setattr(tools._state, "_LLM_CONFIG", SimpleNamespace(bin_path=[]))
    first = [
        {"role": "user", "text": "穴を赤くして"},
        {"role": "ai", "text": "赤くします"},
        {"role": "result", "text": "1: colored 4"},
        {"role": "user", "text": "上から見せて"},
    ]
    second = [*first, {"role": "ai", "text": "上から"}, {"role": "result", "text": "1: view xy+"}]
    third = [*second, {"role": "ai", "text": "撮ります"}, {"role": "result", "text": "1: saved screenshot @9"}]

    async def on_show(props):
        def payload(log, base=0):
            return {"save_id": props["save_id"], "log": log[base:], "log_base": base, "context": {}, "client_ops": list(viewer_ai_mod._OPS)}

        r1 = await cad_viewer.viewer_ai_step(payload(first))  # 前の呼び出しのトークン数が無いので圧縮しない
        usage["total_tokens"] = 10
        r2 = await cad_viewer.viewer_ai_step(payload(second))  # 前の呼び出しが 5000 > 1000 なので圧縮する
        r3 = await cad_viewer.viewer_ai_step(payload(third, r2["log_base"]))  # 要約の後ろだけ送る（要約し直さない）
        r4 = await cad_viewer.viewer_ai_step(payload(first[3:]))  # 「会話を消す」で log_base が 0 に戻ったら要約は捨てる
        return r1, r2, r3, r4

    _viewer.on_show = on_show
    _viewer.response = {"submitted": True, "selected": []}
    await _call(file_path=str(_cube_stl(tmp_path)))
    r1, r2, r3, r4 = _viewer.on_show_result
    assert len(summaries) == 1 and "穴を赤くして" in summaries[0]
    assert (r1["log_base"], r2["log_base"], r3["log_base"], r4["log_base"]) == (0, 4, 4, 0)
    contents = [[m.content for m in msgs[1:]] for msgs in step_inputs]
    assert contents[0][0].startswith("User: 穴を赤くして")
    # 2 手目: 直近の 1 反復（ai と result）だけ原文で残し、その前は要約（今の指示の原文付き）にする。
    assert "穴を赤くした" in contents[1][0] and "上から見せて" in contents[1][0] and "User: 穴を赤くして" not in contents[1][0]
    assert contents[1][1] == "上から" and contents[1][2].startswith("Results of your actions:\n1: view xy+")
    # 3 手目: 送られてきた後ろの 4 件の前に要約を付ける。
    assert "穴を赤くした" in contents[2][0] and contents[2][1:3] == ["上から", "Results of your actions:\n1: view xy+"]
    assert len(contents[2]) == 5
    assert contents[3][0].startswith("User: 上から見せて")


@pytest.mark.asyncio
async def test_viewer_ai_recompaction_keeps_the_current_request(env, tmp_path, monkeypatch) -> None:
    """今の指示が前の要約に入って送られてこなくなった後に要約し直しても、その指示を原文のまま要約の先頭に残す。"""
    from langchain_core.messages import AIMessage

    import src.llm as llm
    from src.cad import viewer_ai as viewer_ai_mod

    prompt = tmp_path / "compaction_prompt.md"
    prompt.write_text("要約してください", encoding="utf-8")
    cfg = SimpleNamespace(
        context_compaction_enabled=True,
        context_compaction_min_messages_to_compact=4,
        context_compaction_token_threshold=10**9,
        context_compaction_single_request_token_threshold=1000,
        context_compaction_keep_recent_iterations=1,
        context_compaction_prompt_path=prompt,
        context_compaction_summary_source_max_chars=2000,
        context_compaction_skill_reattach_max_chars_per_skill=12000,
        context_compaction_skill_reattach_total_max_chars=36000,
    )
    monkeypatch.setattr(cad_viewer, "_viewer_ai_compaction_config", lambda: cfg)
    step_inputs: list[list] = []

    class Model:
        async def ainvoke(self, messages):  # 要約の呼び出し（要約の LLM は指示を書き落とす）
            return AIMessage(content="いくつか操作した")

        def bind_tools(self, tools_, **kwargs):
            class Bound:
                async def ainvoke(self, messages):
                    step_inputs.append(list(messages))
                    return SimpleNamespace(
                        tool_calls=[{"name": "viewer_step", "args": {"actions": [], "reply": "ok", "done": False}, "id": "s"}],
                        content="",
                        usage_metadata={"total_tokens": 5000},
                    )

            return Bound()

    async def fake_build_model(config, role="main", **kwargs):
        return Model()

    monkeypatch.setattr(llm, "build_model", fake_build_model)
    monkeypatch.setattr(tools._state, "_LLM_CONFIG", SimpleNamespace(bin_path=[]))
    from src import context_compaction

    counted: list[tuple[str, int]] = []

    async def _listener(kind, role, usage):
        counted.append((kind, usage.get("total_tokens")))

    monkeypatch.setattr(context_compaction, "_usage_listener", _listener)
    log = [{"role": "user", "text": "穴をすべて赤くして"}]
    for i in range(4):
        log += [{"role": "ai", "text": f"手 {i}"}, {"role": "result", "text": f"1: colored {i}"}]

    async def on_show(props):
        def payload(base):
            return {"save_id": props["save_id"], "log": log[base:], "log_base": base, "context": {}, "client_ops": list(viewer_ai_mod._OPS)}

        r1 = await cad_viewer.viewer_ai_step(payload(0))  # 前の呼び出しのトークン数が無いので圧縮しない
        r2 = await cad_viewer.viewer_ai_step(payload(0))  # 圧縮する（今の指示はまだ送られてくる）
        log.extend([{"role": "ai", "text": "手 4"}, {"role": "result", "text": "1: colored 4"}])
        r3 = await cad_viewer.viewer_ai_step(payload(r2["log_base"]))  # 今の指示は要約の中。要約し直す
        return r1, r2, r3

    _viewer.on_show = on_show
    _viewer.response = {"submitted": True, "selected": []}
    await _call(file_path=str(_cube_stl(tmp_path)))
    r1, r2, r3 = _viewer.on_show_result
    assert r2["log_base"] > 0 and r3["log_base"] > r2["log_base"]
    assert not any(e["role"] == "user" for e in log[r2["log_base"] :])
    summary = step_inputs[2][1].content
    assert "いくつか操作した" in summary and "穴をすべて赤くして" in summary
    # ビューアの AI の呼び出し（3 回）は会話累計へ足す（グラフの外なので on_chat_model_end では数えられない）。
    assert [c for c in counted if c[0] == "cad_viewer_ai"] == [("cad_viewer_ai", 5000)] * 3


@pytest.mark.asyncio
async def test_viewer_ai_reads_images_and_writes_files(env, tmp_path, monkeypatch) -> None:
    """ビューアの AI は analyze_image で画像を見て（読み込んだ画像は次の周回に添える。同じ画像も何度でも）、Write でファイルを書ける。"""
    import io

    from langchain_core.messages import HumanMessage
    from PIL import Image

    import src.llm as llm

    drawing = tmp_path / "drawing.png"
    buf = io.BytesIO()
    Image.new("RGB", (64, 32), (0, 0, 255)).save(buf, format="PNG")
    drawing.write_bytes(buf.getvalue())
    step = {"name": "viewer_step", "args": {"actions": [], "reply": "図面を見ました", "done": True}, "id": "s"}
    script = [
        [{"name": "analyze_image", "args": {"relative_path": str(drawing)}, "id": "i1"}],
        [{"name": "Write", "args": {"file_path": "viewer_ai_report.txt", "content": "穴 4 個\n"}, "id": "w1"}],
        [step],
    ]
    seen: list[list] = []
    reject_images = {"on": False}

    class Model:
        def bind_tools(self, tools_, **kwargs):
            class Bound:
                async def ainvoke(self, messages):
                    if reject_images["on"] and any(isinstance(m, HumanMessage) and isinstance(m.content, list) for m in messages):
                        raise RuntimeError("image input is not supported")
                    seen.append(list(messages))
                    return SimpleNamespace(tool_calls=script[(len(seen) - 1) % 3], content="")

            return Bound()

    async def fake_build_model(config, role="main", **kwargs):
        return Model()

    monkeypatch.setattr(llm, "build_model", fake_build_model)
    monkeypatch.setattr(tools._state, "_LLM_CONFIG", SimpleNamespace(bin_path=[], file_tools_duplicate_guard_enabled=False))
    monkeypatch.setattr(tools._state, "_SKILLS_ROOTS", [tmp_path / "skills"])

    async def on_show(props):
        env.set("plan_approved", False)  # 開いた後で承認が取り消された（lock_plan_mode 等）とき
        locked = await _drive(props["save_id"], [{"role": "user", "text": "図面を見て報告を書いて"}])
        written_while_locked = list(tools._state._DEFAULT_WORKDIR.glob("_tmp_*/viewer_ai_report.txt"))
        env.set("plan_approved", True)
        written = await _drive(props["save_id"], [{"role": "user", "text": "図面を見て報告を書いて"}])
        reject_images["on"] = True
        rejected = await _drive(props["save_id"], [{"role": "user", "text": "図面を見て報告を書いて"}])
        return locked, written, rejected, written_while_locked

    _viewer.on_show = on_show
    _viewer.response = {"submitted": True, "selected": []}
    await _call(file_path=str(_cube_stl(tmp_path)))
    locked, written, rejected, written_while_locked = _viewer.on_show_result
    assert all(st["ok"] for st in [*locked, *written, *rejected])
    # 1 回目: analyze_image で読み込んだ画像は次の周回の最後の発言に添える。計画が承認されていないので Write は断り、
    # ビューア向けに言い換える。
    last = seen[1][-1]
    assert isinstance(last, HumanMessage) and isinstance(last.content, list)
    assert any(p.get("type") == "image_url" and p["image_url"]["url"].startswith("data:image/") for p in last.content)
    assert "Plan Mode" in locked[1]["found"] and "delegator" not in locked[1]["found"]
    assert written_while_locked == []
    # 画像は 1 回だけ添える（その次の周回には添えない）。
    assert isinstance(seen[2][-1].content, str)
    # 2 回目: 同じ画像ももう一度見られる（メインの AI の重複のガードに掛けない）。承認されたので書ける。
    assert isinstance(seen[4][-1].content, list)
    reports = list(tools._state._DEFAULT_WORKDIR.glob("_tmp_*/viewer_ai_report.txt"))
    assert len(reports) == 1 and reports[0].read_text(encoding="utf-8") == "穴 4 個\n", written[1]["found"]
    assert "tool analyze_image" in written[0]["found"] and "tool Write" in written[1]["found"]
    # 画像を読めないモデル: 画像なしでやり直し、以後は画像を読み込まずに伝える。
    assert "Loaded the image" in rejected[0]["found"]
    assert any("cannot be shown to you" in str(m.content) for m in seen[7])


def _make_skill(root: Path, name: str, body: str) -> None:
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {name} の説明\n---\n{body}\n", encoding="utf-8")


@pytest.mark.asyncio
async def test_viewer_ai_uses_its_own_skills_and_the_bundled_ones(env, tmp_path, monkeypatch) -> None:
    """ビューアの AI は専用の置き場（[cad_viewer] ai_skills_dir）のスキルと同梱スキル（skills/）のすべてを使える。

    メインの AI のスキルは使わない。同じ名前は専用の置き場が優先。スキルの置き場の差し替えは手番の間だけ。
    重複のガードはサブエージェントの 1 回の実行と同じく 1 つの指示の間だけ効くので、次の指示では同じスキルを読める。
    """
    import src.llm as llm
    from src.cad import viewer_ai as viewer_ai_mod

    bundled = tmp_path / "skills"
    dedicated = tmp_path / "cad_viewer_skills"
    main_only = tmp_path / "main_skills"
    _make_skill(bundled, "pdf-tools", "同梱の PDF の手順")
    _make_skill(bundled, "hole-report", "同梱の版（使われない）")
    _make_skill(dedicated, "hole-report", "穴の一覧を CSV にする専用の手順")
    _make_skill(main_only, "main-only", "メインだけのスキル")
    script = [
        [{"name": "read_skill", "args": {"skill_name": "hole-report"}, "id": "r1"}],
        [{"name": "read_skill", "args": {"skill_name": "main-only"}, "id": "r2"}],
        [{"name": "viewer_step", "args": {"actions": [], "reply": "ok", "done": True}, "id": "s"}],
    ]
    seen: list[list] = []
    bound: list[list] = []

    class Model:
        def bind_tools(self, tools_, **kwargs):
            bound.append(tools_)

            class Bound:
                async def ainvoke(self, messages):
                    seen.append(list(messages))
                    return SimpleNamespace(tool_calls=script[(len(seen) - 1) % 3], content="")

            return Bound()

    async def fake_build_model(config, role="main", **kwargs):
        return Model()

    monkeypatch.setattr(llm, "build_model", fake_build_model)
    monkeypatch.setattr(
        tools._state,
        "_LLM_CONFIG",
        SimpleNamespace(
            bin_path=[],
            skills_dir=bundled,
            cad_viewer_ai_skills_dirs=[dedicated],
            file_tools_duplicate_guard_enabled=True,
            file_tools_duplicate_guard_max_calls=1,
            file_tools_duplicate_guard_carry_over_to_main=True,
        ),
    )
    monkeypatch.setattr(tools._state, "_SKILLS_ROOTS", [main_only.resolve(), bundled.resolve()])
    monkeypatch.setattr(tools._state, "_SKILL_DIRS", {})

    async def on_show(props):
        log = [{"role": "user", "text": "穴の一覧を作って"}]
        first = await _drive(props["save_id"], log)
        roots_after = tools._state.current_skills_roots()
        log.append({"role": "user", "text": "穴の一覧を作って"})  # 同じ文の次の指示
        second = await _drive(props["save_id"], log)
        return first, second, roots_after

    _viewer.on_show = on_show
    _viewer.response = {"submitted": True, "selected": []}
    await _call(file_path=str(_cube_stl(tmp_path)))
    first, second, roots_after = _viewer.on_show_result
    assert len(first) == 3 and len(second) == 3 and all(st["ok"] for st in [*first, *second])
    # read_skill の選択肢はビューアの AI のスキルだけ（メインの AI のスキルは含めない）。
    read_skill_tool = next(tl for tl in bound[1] if getattr(tl, "name", "") == "read_skill")
    enum = read_skill_tool.tool_call_schema.model_json_schema()["properties"]["skill_name"]["enum"]
    assert sorted(enum) == ["hole-report", "pdf-tools"]
    assert {getattr(tl, "name", "") for tl in bound[1]} >= {"read_skill_file", "run_script"}
    system = seen[0][0].content
    assert "- hole-report: hole-report の説明" in system and "- pdf-tools:" in system and "main-only" not in system
    # 同じ名前は専用の置き場の版を読む。メインだけのスキルは読めない。
    assert "穴の一覧を CSV にする専用の手順" in first[0]["found"] and "穴の一覧を CSV にする専用の手順" in seen[1][-1].content
    denied = first[1]["found"]
    assert '"main-only"}: Error' in denied and "メインだけのスキル" not in denied
    # 手番が終わればメインの置き場に戻る。次の指示では同じスキルをもう一度読める（重複のガードは指示ごと）。
    assert roots_after == [main_only.resolve(), bundled.resolve()]
    assert "穴の一覧を CSV にする専用の手順" in second[0]["found"]


def test_viewer_ai_skills_dir_accepts_several_folders(tmp_path, monkeypatch) -> None:
    """[cad_viewer] ai_skills_dir は project_locohane_dir と同じリスト形式で複数指定でき、後方の置き場が優先される。"""
    from src.config import _as_dir_list_with_placeholders

    common = tmp_path / "common"
    value = '[\n    "${common_data_dir}/cad_viewer_skills",\n    "./team_${instance}",\n    ]'
    dirs = _as_dir_list_with_placeholders(value, common, "inst1")
    assert dirs[0] == (common / "cad_viewer_skills").resolve()
    assert dirs[1].name == "team_inst1"
    assert _as_dir_list_with_placeholders("${common_data_dir}/one", common, "x") == [(common / "one").resolve()]
    assert _as_dir_list_with_placeholders("[]", common, "x") == []
    assert _as_dir_list_with_placeholders("", common, "x") == []

    bundled, first, second, missing = (tmp_path / n for n in ("skills", "first", "second", "missing"))
    _make_skill(bundled, "common", "同梱の版")
    _make_skill(first, "common", "前の置き場の版")
    _make_skill(first, "only-first", "前の置き場だけ")
    _make_skill(second, "common", "後ろの置き場の版")
    monkeypatch.setattr(
        tools._state,
        "_LLM_CONFIG",
        SimpleNamespace(bin_path=[], skills_dir=bundled, cad_viewer_ai_skills_dirs=[first, missing, second]),
    )
    roots, skills = cad_viewer._viewer_ai_skills()
    assert roots == [second.resolve(), first.resolve(), bundled.resolve()]
    by_name = {s.name: Path(s.dir_path).resolve() for s in skills}
    assert by_name == {"common": (second / "common").resolve(), "only-first": (first / "only-first").resolve()}


def test_viewer_ai_gets_the_memory_tools_when_enabled(env, tmp_path, monkeypatch) -> None:
    """[cad_viewer] ai_memory_enabled なら、ビューアの AI もメインの AI と同じメモリーのツールを持つ。"""
    from types import SimpleNamespace

    from src.tools import cad_viewer

    monkeypatch.setattr(tools._state, "_MEMORY_ROOT", tmp_path / "memory")
    names = {tl.name for tl in cad_viewer._viewer_ai_tools()}
    assert {"search_memory", "read_memory", "list_memories", "create_memory", "update_memory"} <= names
    assert "delete_memory" not in names
    monkeypatch.setattr(tools._state, "_LLM_CONFIG", SimpleNamespace(cad_viewer_ai_memory_enabled=False))
    assert "search_memory" not in {tl.name for tl in cad_viewer._viewer_ai_tools()}


@pytest.mark.asyncio
async def test_surface_analysis_is_made_when_zebra_is_first_chosen(env, tmp_path) -> None:
    """CAD は開くときにゼブラ・曲率のデータ（細かい三角形と法線・主曲率）を作らず、ビューアで選んだとき
    （cad_viewer_analysis）に作ってビューアのデータとパッケージを置き換える。ID はそのままで、法線の反転も引き継ぐ。"""
    cq = pytest.importorskip("cadquery")
    src = tmp_path / "shaft.step"
    cq.exporters.export(cq.Workplane().circle(10).circle(4).extrude(20).edges(">Z").fillet(1), str(src))

    async def choose_zebra(props):
        before = props["data"]
        flipped = await cad_viewer.normals_viewer_data({"save_id": props["save_id"], "op": "flip", "models": [0]})
        loaded = await cad_viewer.surface_analysis_viewer_data({"save_id": props["save_id"]})
        again = await cad_viewer.surface_analysis_viewer_data({"save_id": props["save_id"]})
        # ブラウザは同じ data_id で取り直す。
        after = read_package(cad_viewer.viewer_package(props["data_id"]).path)
        return before, flipped, loaded, again, after

    _viewer.on_show = choose_zebra
    _viewer.response = {"submitted": True, "selected": [{"kind": "face", "id": 0}], "normals_changed": True}
    out = json.loads(await _call(file_path=str(src)))
    before, flipped, loaded, again, after = _viewer.on_show_result
    assert before["analysisDeferred"] is True and "analysis" not in before
    assert flipped["ok"] and loaded == {"ok": True, "reloaded": True} and again == {"ok": True, "reloaded": False}
    assert "analysisDeferred" not in after and after["analysis"]["k1"]
    for key in ("faces", "edges", "vertices"):
        assert after["stats"][key] == before["stats"][key]
    # ゼブラ用の細かさで三角形に分け直している。
    assert after["stats"]["triangles"] > before["stats"]["triangles"]
    # ビューアで反転した面は、新しいデータでも反転している。
    assert after["edits"]["normal_flips"] == list(range(before["stats"]["faces"]))
    assert out["selected_by_kind"] == {"face": 1}
    saved = json.loads(open(out["viewer_data"], encoding="utf-8").read())
    assert saved["analysis"]["k1"] and saved["edits"]["normal_flips"] == after["edits"]["normal_flips"]
    # 閉じた後は受け付けない。
    assert not (await cad_viewer.surface_analysis_viewer_data({"save_id": _viewer.shown[0]["save_id"]}))["ok"]


@pytest.mark.asyncio
async def test_surface_analysis_on_open_makes_it_when_opening(env, monkeypatch, tmp_path) -> None:
    """[cad_viewer] surface_analysis_on_open = true なら、開くときにゼブラ・曲率のデータを作る（以前と同じ）。"""
    cq = pytest.importorskip("cadquery")
    src = tmp_path / "pin.step"
    cq.exporters.export(cq.Workplane().circle(5).extrude(10), str(src))
    monkeypatch.setattr(tools._state, "_LLM_CONFIG", SimpleNamespace(cad_viewer_surface_analysis_on_open=True, bin_path=[]))
    await _call(file_path=str(src))
    shown = _viewer.shown[0]["data"]
    assert "analysisDeferred" not in shown and shown["analysis"]["k1"]


@pytest.mark.asyncio
@pytest.mark.parametrize("submitted", [True, False])
async def test_holes_of_a_large_cad_are_found_after_opening(env, monkeypatch, tmp_path, submitted) -> None:
    """面の多い CAD は穴・外周を求める前に開き、開いた後（cad_viewer_topology）に足す。確定したら LLM への結果にも入り、
    そろったデータをキャッシュに残すので、次に開くときは後回しにしない。"""
    cq = pytest.importorskip("cadquery")
    monkeypatch.setattr(cad_viewer, "_DEFER_TOPOLOGY_FACES", 5)
    src = tmp_path / "plate.step"
    cq.exporters.export(cq.Workplane().box(40, 40, 5).faces(">Z").workplane().rarray(20, 20, 2, 2).hole(6), str(src))

    async def wait_for_holes(props):
        before = json.loads(json.dumps(props["data"]))
        sew = await cad_viewer.sew_viewer_data({"save_id": props["save_id"], "tolerance": 0.5})
        return before, props["select"], sew, await cad_viewer.deferred_topology_viewer_data({"save_id": props["save_id"]})

    _viewer.on_show = wait_for_holes
    _viewer.response = {"submitted": submitted, "selected": []}
    out = await _call(file_path=str(src))
    before, kinds, sew, topo = _viewer.on_show_result
    assert before["topologyDeferred"] and "holeList" not in before and {"hole", "outer"} <= set(kinds)
    assert not sew["ok"]
    assert topo["ok"] and len(topo["holeList"]) == 8 and topo["faceComponents"] and topo["stats"]["holes"] == 8
    if submitted:
        assert json.loads(out)["model"]["holes"]["count"] == 8
        saved = json.loads(open(json.loads(out)["viewer_data"], encoding="utf-8").read())
        assert "topologyDeferred" not in saved and len(saved["holeList"]) == 8

    async def look(props):
        return props["data"]

    _viewer.on_show = look
    await _call(file_path=str(src))
    again = _viewer.on_show_result
    assert "topologyDeferred" not in again and again["holeList"] == topo["holeList"]


@pytest.mark.asyncio
async def test_closing_or_submitting_before_the_holes_are_found(env, monkeypatch, tmp_path) -> None:
    """検出の途中で確定したら終わるのを待ち、閉じたらサブプロセスごと止める。AI が穴を選ばせたいときは検出してから開く。"""
    cq = pytest.importorskip("cadquery")
    monkeypatch.setattr(cad_viewer, "_DEFER_TOPOLOGY_FACES", 5)
    src = tmp_path / "plate.step"
    cq.exporters.export(cq.Workplane().box(40, 40, 5).faces(">Z").workplane().hole(6), str(src))
    _viewer.response = {"submitted": False}
    assert "closed the 3D viewer" in await _call(file_path=str(src))
    assert not cad_viewer._SAVE_TARGETS
    _viewer.response = {"submitted": True, "selected": []}
    assert json.loads(await _call(file_path=str(src)))["model"]["holes"]["count"] == 2
    other = tmp_path / "other.step"
    other.write_bytes(src.read_bytes())
    _viewer.response = {"submitted": True, "selected": [{"kind": "hole", "id": 0}]}
    out = json.loads(await _call(file_path=str(other), select=["hole"]))
    assert out["selected_by_kind"] == {"hole": 1}
    assert _viewer.shown[-1]["initial_kind"] == "hole"


@pytest.mark.asyncio
async def test_stopping_while_waiting_for_the_holes_leaves_nothing_running(env, monkeypatch, tmp_path) -> None:
    """確定した後、穴の検出を待つ間に停止したら、検出も止め、ビューアの後片付けも済ませる。"""
    cq = pytest.importorskip("cadquery")
    monkeypatch.setattr(cad_viewer, "_DEFER_TOPOLOGY_FACES", 5)
    src = tmp_path / "plate.step"
    cq.exporters.export(cq.Workplane().box(40, 40, 5).faces(">Z").workplane().hole(6), str(src))
    started, stopped = asyncio.Event(), asyncio.Event()

    async def never_ends(data, data_path):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    monkeypatch.setattr(cad_viewer, "_complete_topology", never_ends)
    _viewer.response = {"submitted": True, "selected": []}
    call = asyncio.create_task(_call(file_path=str(src)))
    await asyncio.wait_for(started.wait(), 60)
    await asyncio.sleep(0.2)
    assert not call.done() and cad_viewer._VIEWER_PACKAGES
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    await asyncio.wait_for(stopped.wait(), 5)
    assert not cad_viewer._SAVE_TARGETS and not cad_viewer._VIEWER_PACKAGES


@pytest.mark.asyncio
async def test_viewer_data_saved_before_the_holes_are_found_is_completed_for_comparison(env, monkeypatch, tmp_path) -> None:
    """検出の前に保存されたビューア用データを比較に使うときは、穴までそろえたファイルを渡す（元のファイルは変えない）。"""
    cq = pytest.importorskip("cadquery")
    monkeypatch.setattr(cad_viewer, "_DEFER_TOPOLOGY_FACES", 5)
    src = tmp_path / "plate.step"
    cq.exporters.export(cq.Workplane().box(40, 40, 5).faces(">Z").workplane().hole(6), str(src))
    data, path, _notes = await cad_viewer._viewer_data_from_file(str(src), defer_analysis=True)
    assert data["topologyDeferred"]
    before = path.read_bytes()
    full, full_path, _notes = await cad_viewer._viewer_data_from_file(str(path))
    written = json.loads(full_path.read_text(encoding="utf-8"))
    assert "topologyDeferred" not in written and len(written["holeList"]) == len(full["holeList"]) == 2
    assert path.read_bytes() == before
