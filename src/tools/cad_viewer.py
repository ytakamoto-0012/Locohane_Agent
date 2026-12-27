"""show_cad_viewer ツール（チャット内の 3D ビューアで形を見せ、利用者が選んだ面・エッジ・頂点・部品を返す）。

形は CAD ファイル（src/cad/formats.py の拡張子）か CadQuery コードから作る。どちらもサブプロセス
（src/cad/run_cad.py）でビューア用 JSON にし、そのセッションの `_tmp_` フォルダに置く。
コードの実行は execute_python_code と同じ扱い（[scripts] code_execution_enabled・計画の承認・書き込みガード）。

ビューアは cl.AskElementMessage + CustomElement(name="CadViewer") で出し、
frontend/src/components/CadViewerBar.tsx が {submitted, selected: [{kind, id}]} を返す
（ask_user_choice の multi_select と同じ経路。スレッドを切り替えて戻っても答えられる）。
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import json
import logging
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from .. import ui as cl
from langchain_core.tools import tool

from ..ask_relay import ask_turn
from ..cad.formats import format_of, supported_extensions_text
from ..cad.features import summarize_features
from ..cad.profile_holes import profile_size_fields
from ..cad.step_summary import summarize_step
from ..cad.timing import TIMING_MARKER
from ..cad.topology import TOPOLOGY_KEYS, to_local_point, to_local_vector
from ..cad.mesh_data import FORMAT as VIEWER_FORMAT
from ..cad import fastjson
from ..cad.mesh_data import apply_view_edits, write_viewer_json
from ..cad.viewer_package import write_package
from ..cad import viewer_cache
from ..i18n import t
from ..images import image_ref, to_data_url
from . import _state
from ._ask_echo import ASK_TIMEOUT_MESSAGE, _echo_ask_answer
from ._ask_relay_helper import _ask_with_cross_session_relay
from ._path_memory_helpers import _register_path_memory
from ._safe_path import _resolve_file_tools_path
from ._proc_tree import kill_process_tree, run_with_timeout
from ._python_fs_guard import _exec_guard_roots, _python_fs_guard_preamble, _register_exec_output_files
from ._state import _resolve_ask_timeout
from ._subprocess_env import _subprocess_env
from ._workdir import _resolve_exec_workdir, _resolve_workdir, _tmp_dir_parents

logger = logging.getLogger(__name__)

SelectKind = Literal["face", "edge", "vertex", "part", "hole", "outer"]
_ALL_KINDS: tuple[str, ...] = ("face", "edge", "vertex", "part", "hole", "outer")
# 選んだ要素の種類 → ビューア用データでの一覧のキー。hole は開いた形の面の中の穴、outer はつながった面のまとまりの外周
# （src/cad/topology.py）。
_LIST_KEYS = {"face": "faces", "edge": "edgeList", "vertex": "vertexList", "part": "parts", "hole": "holeList", "outer": "outerList"}
# ローカル座標に直して selection_file・計測に添える項目（点と向き）。
# foot は点とエッジの法線距離（point_edge_distance）の垂線の足。
_LOCAL_POINT_KEYS = ("center", "point", "start", "end", "axisOrigin", "circleCenter", "sphereCenter", "apex", "ellipseCenter", "foot")
_LOCAL_VECTOR_KEYS = ("normal", "normalAtCenter", "direction", "axisDirection", "axis", "delta")

# 「キャンセル」は廃止したが、更新前に開いていた古い画面が submitted: false を返したときに使う。
_CANCEL_MESSAGE = "Error: the user closed the 3D viewer without confirming a selection."
_LOAD_CLOSED_MESSAGE = (
    "The user closed the 3D viewer while its data was loading, so nothing was selected and this turn ended here. "
    "Do not open it again unless the user asks."
)
_RUN_CAD = Path(__file__).resolve().parent.parent / "cad" / "run_cad.py"
# エラー時に LLM へ返す、サブプロセスの出力の末尾の長さ。
_OUTPUT_TAIL_CHARS = 3000
_HEX_COLOR = re.compile(r"#[0-9a-fA-F]{6}")
# ビューアの指示欄から受け取る文字数の上限（超えた分は切る）。
_MESSAGE_MAX_CHARS = 4000
# ビューアで測った結果を受け取る数の上限（frontend の CadViewerBar.tsx の MEASUREMENTS_MAX と同じ）。
# 1 件は数十文字なので、戻り値にそのまま入れても大きさは抑えられる。
_MEASUREMENTS_MAX = 50
# ビューア用データに書く「元に戻す」の履歴の上限（frontend の editHistory.ts・CadViewerBar.tsx の上限に余裕を持たせた値）。
_HISTORY_MAX_STEPS = 200
_HISTORY_MAX_CHARS = 4_000_000
# ビューアの答えを受け取った後、重い処理の前にイベントループへ譲る時間（閉じる合図をブラウザへ届けるため）。
_UI_FLUSH_SECONDS = 0.05
# 計測の種類（frontend/src/components/cad/measure.ts の MeasureResult.type）ごとに受け取る項目。
# value は必ず要る値。num = 数、vec = 3 次元の点・向き、text = 短い文字列、points = 点の並び、items = 要素の参照の並び、
# item = 要素の参照 1 つ、flag = 真偽値。
_MEASURE_FIELDS: dict[str, dict[str, tuple[str, ...]]] = {
    # クリックした点の座標（ワールド。ローカル座標系なら _with_local が local.point を添える）。
    "point": {"value": ("point",), "vec": ("point",), "item": ("item",), "flag": ("approximate",)},
    "radius": {
        "value": ("radius",),
        "num": ("radius", "diameter", "major_radius", "semi_angle_deg"),
        "vec": ("center", "axis"),
        "text": ("geomType", "radius_at"),
        "item": ("item",),
        # 円錐の半径を表示用の三角形の上の点で測ったとき（frontend の measure.ts measureRadius）。
        "flag": ("approximate",),
    },
    "distance": {"value": ("distance",), "num": ("distance",), "vec": ("delta",), "points": ("points",), "items": ("items",), "flag": ("approximate",)},
    # 点からエッジへの法線距離（垂線の足 foot。直線は延長線、円は円全体の上の足なら on_extension）。
    "point_edge_distance": {
        "value": ("distance",),
        "num": ("distance",),
        "vec": ("foot", "delta"),
        "points": ("points",),
        "items": ("items",),
        "text": ("geomType",),
        "flag": ("approximate", "on_extension"),
    },
    "plane_distance": {"value": ("distance",), "num": ("distance",), "vec": ("direction",), "items": ("items",)},
    "plane_angle": {"value": ("angle_deg",), "num": ("angle_deg",), "items": ("items",)},
    "arc3": {
        "value": ("radius",),
        "num": ("radius", "diameter"),
        "vec": ("center", "normal"),
        "points": ("points",),
        "items": ("items",),
        "flag": ("approximate",),
    },
}


def _setting(name: str, default: Any) -> Any:
    return getattr(_state._LLM_CONFIG, name, default) if _state._LLM_CONFIG is not None else default


def _options(compare_with: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {
        "linear_deflection_ratio": _setting("cad_viewer_linear_deflection_ratio", 0.005),
        "angular_deflection_deg": _setting("cad_viewer_angular_deflection_deg", 20.0),
        "analysis_angular_deflection_deg": _setting("cad_viewer_analysis_angular_deflection_deg", 0.1),
        "min_mesh_size": _setting("cad_viewer_min_mesh_size", 1.0),
        "max_triangles": _setting("cad_viewer_max_triangles", 3_000_000),
        "stl_region_angle_deg": _setting("cad_viewer_stl_region_angle_deg", 1.0),
        # 開いた形の穴とローカル AXIS（src/cad/topology.py）。キャッシュのキーにも入る。
        "hole_tolerance": _setting("cad_viewer_hole_topology_tolerance", 0.1),
        # 開いたときに縫合しておくか（しなければ 0。ビューアの「縫合」で後から縫合できる）。
        "sew_tolerance": float(_setting("cad_viewer_sew_tolerance", 0.5)) if _setting("cad_viewer_sew_on_open", False) else 0.0,
        "local_axis_lengths": list(_setting("cad_viewer_local_axis_lengths", (100.0, 200.0, 300.0)) or []) or "off",
        "local_axis_length_tolerance": _setting("cad_viewer_local_axis_length_tolerance", 0.1),
        "local_axis_angle_tolerance_deg": _setting("cad_viewer_local_axis_angle_tolerance_deg", 0.5),
        # ゼブラ・曲率の表示に使う頂点ごとの法線と主曲率（src/cad/analysis.py）。
        "surface_analysis": bool(_setting("cad_viewer_surface_analysis", True)),
    }
    if compare_with:
        out["compare_with"] = compare_with
    return out


# ビューア用データがほかのビューア用データを指す連鎖をたどる上限（src/cad/compare.py の LOAD_CHAIN_MAX と同じ）。
_SOURCE_CHAIN_MAX = 10

# 比べる前の形に使える形式（B-rep を持つもの。ビューア用データは元の形のファイルを読み直す）。
_COMPARABLE_FORMATS = ("STEP", "IGES", "BREP", "BIN", "VIEWER_JSON")


def _resolve_input_path(raw: str) -> tuple[Path | None, str]:
    """file_path・compare_with（絶対パス・作業ディレクトリからの相対パス・@N）を絶対パスにする。

    Read/Glob と同じ _resolve_file_tools_path を通す（相対パスは作業ディレクトリ基準、他のセッションの
    `_tmp_` フォルダ・読めない他のユーザーのドラフトは拒否）。使えなければ (None, エラー文。先頭の "Error: " は無し)。
    """
    path, err = _resolve_file_tools_path(raw)
    if err or path is None:
        return None, (err or "the path could not be resolved").removeprefix("Error: ")
    return path, ""


def _source_path_error(data: dict) -> str:
    """ビューア用データが元の形として指すファイル（保存・比較で読み直す）が、このセッションから読めないものなら理由。

    ビューア用データは LLM がコードで書けるので、中の source.path を他のセッションの `_tmp_` 等へ
    向けて、そのファイルを読ませることができないようにする。比べるとき（src/cad/compare.py の load_previous）は
    参照先がまたビューア用データなら、その先もたどるので、連鎖の先のファイルもすべて確かめる。
    参照先の JSON を読むので、大きいときはスレッドで呼ぶ。
    """
    seen: set[str] = set()
    for _ in range(_SOURCE_CHAIN_MAX):
        source = data.get("source") or {}
        if not isinstance(source, dict):
            return ""
        next_json: Path | None = None
        for key in ("path", "brep"):
            src = source.get(key)
            if not src or not isinstance(src, str):
                continue
            if not Path(src).is_absolute():
                # 保存・比較の子プロセスは中の文字列をそのまま（cwd はこのセッションの `_tmp_`）開くので、
                # 相対パス・@N はここで確かめたファイルと別のファイルを指しうる。ビューアが書くパスは常に絶対パス。
                return f"the model file of this viewer data cannot be used: {key} must be an absolute path (got {src!r})"
            path, err = _resolve_input_path(src)
            if err or path is None:
                return f"the model file of this viewer data cannot be used: {err}"
            if key == "path" and format_of(path) == "VIEWER_JSON" and path.is_file():
                next_json = path
        if next_json is None:
            return ""
        marker = os.path.normcase(str(next_json.resolve()))
        if marker in seen:
            return "the viewer data refers back to itself"
        seen.add(marker)
        nxt = _read_viewer_json(next_json)
        if isinstance(nxt, str):
            # 読めない参照先は比べるときにも使われない（load_previous がエラーにする）
            return ""
        data = nxt
    return f"the viewer data refers to other viewer data more than {_SOURCE_CHAIN_MAX} times"


def _read_viewer_json(path: Path) -> dict | str:
    """ビューア用データを読む（大きいとき数秒かかるので、スレッドで呼ぶ）。読めなければ "Error: ..."。"""
    try:
        data = fastjson.loads(path.read_bytes())
    except (OSError, ValueError) as e:
        return f"Error: could not read the viewer data {path}: {e}"
    if not isinstance(data, dict) or data.get("format") != VIEWER_FORMAT:
        return f"Error: {path} is not viewer data made by show_cad_viewer. Pass a CAD file ({supported_extensions_text()})."
    return data


async def _resolve_compare_with(value: str) -> str:
    """compare_with（絶対パスか @N）を絶対パスにする。使えなければ "Error: ..." を返す。"""
    path, err = _resolve_input_path(value)
    if path is None:
        return f"Error: compare_with: {err}"
    if not path.is_file():
        return f"Error: compare_with: the file does not exist: {path}"
    fmt = format_of(path)
    if fmt not in _COMPARABLE_FORMATS:
        return (
            f"Error: compare_with must be a STEP/IGES/BREP/BIN file or viewer_data of one (got {path.suffix!r}; "
            "STL and DXF cannot be compared)."
        )
    if fmt == "VIEWER_JSON":
        # 比べるときはビューア用データが指す元の形のファイルを読み直すので、それもこのセッションから読めるか確かめる。
        data = await asyncio.to_thread(_read_viewer_json, path)
        if isinstance(data, str):
            return data.replace("Error: ", "Error: compare_with: ", 1)
        bad = await asyncio.to_thread(_source_path_error, data)
        if bad:
            return f"Error: compare_with: {bad}"
    return str(path)


# 比較モデル（compare_models）に使える形式。ビューア用データはその中の三角形をそのまま使う（元のファイルは読まない）。
# 比較モデル ② ③ ④ の印（LLM へ返す概要・注意で使う。src/cad/reference.py の MARKS と同じ）。
_MARKS = ("②", "③", "④")
# ① を含めたモデルの印（並べ替えの説明に使う）。
_ALL_MARKS = ("①", *_MARKS)
_REFERENCE_FORMATS = ("STEP", "IGES", "BREP", "BIN", "STL", "VIEWER_JSON")
AlignMode = Literal["none", "bestfit"]


def _resolve_compare_models(values: list[str] | str | None) -> list[str] | str:
    """compare_models（絶対パスか @N。最大 MAX_COMPARISONS 個）を絶対パスの並びにする。使えなければ "Error: ..." を返す。"""
    if isinstance(values, str):
        values = [values]
    items = [str(v).strip() for v in (values or []) if str(v or "").strip()]
    if len(items) > len(_MARKS):
        return f"Error: compare_models takes at most {len(_MARKS)} models (②③④); got {len(items)}."
    out: list[str] = []
    for mark, value in zip(_MARKS, items):
        path, err = _resolve_input_path(value)
        if path is None:
            return f"Error: compare_models {mark}: {err}"
        if not path.is_file():
            return f"Error: compare_models {mark}: the file does not exist: {path}"
        if format_of(path) not in _REFERENCE_FORMATS:
            return f"Error: compare_models {mark} must be a STEP/IGES/BREP/BIN/STL file or viewer_data (got {path.suffix!r}; a DXF is 2D)."
        out.append(str(path))
    return out


def _model_source(data: dict, data_path: Path) -> str:
    """モデルを入れ替えるとき、今の ① を比較モデルとして渡すファイル。

    元の CAD ファイルがあればそれ（比較モデルは表示用より細かく三角形に分けるため）、無ければ（CadQuery のコード等）
    今のビューア用データ。
    """
    src = (data.get("source") or {}).get("path")
    if isinstance(src, str) and src:
        p = Path(src)
        if p.is_absolute() and p.is_file() and format_of(p) in _REFERENCE_FORMATS:
            return str(p)
    return str(data_path)


def _initial_tolerance(data: dict) -> float:
    """ビューアの偏差の公差の初めの値（比較モデルの偏差に入っている公差。無ければ [cad_viewer] deviation_tolerance）。"""
    for entry in data.get("comparisons") or []:
        tol = ((entry or {}).get("deviation") or {}).get("tolerance") if isinstance(entry, dict) else None
        if isinstance(tol, (int, float)) and not isinstance(tol, bool) and tol > 0:
            return float(tol)
    return _deviation_tolerance()


def _deviation_tolerance() -> float:
    try:
        tol = float(_setting("cad_viewer_deviation_tolerance", 0.1))
    except (TypeError, ValueError):
        return 0.1
    return tol if tol > 0 else 0.1


async def _load_models(
    file_path: str, code: str, previous: str, models: list[str], align: str
) -> tuple[dict, Path, list[str]] | str:
    """① をビューア用データにし、比較モデル ② ③ ④ があればその位置合わせ・偏差も足す。

    比較モデルがあるときは、① と ② ③ ④ の読み込みと、偏差を測る ① の細かい三角形（① が CAD ファイルのとき）を、
    [cad_viewer] parallel_loads 個まで同時に作る（どれも別のプロセスなので、待ち時間はおよそ一番遅いものの分になる）。
    """
    limit = asyncio.Semaphore(max(1, int(_setting("cad_viewer_parallel_loads", 3) or 1)))

    async def limited(coro: Any) -> Any:
        async with limit:
            return await coro

    # 前に同じ ① と比較モデルを同じ設定で開いていれば、位置合わせ・偏差まで済んだビューア用データを使う
    # （①②③④ の読み込みも位置合わせもしない）。① がコードのときは使わない（コードの形はキャッシュしない）。
    cmp_key = await asyncio.to_thread(_compare_cache_key, file_path, previous, models, align) if models and not code.strip() else None
    if cmp_key is not None:
        hit = await _cached_compare(cmp_key)
        if hit is not None:
            return hit
    base = asyncio.ensure_future(
        limited(
            _viewer_data_from_code(code, previous)
            if code.strip()
            # 比較モデルの無い表示では、CAD のゼブラ・曲率のデータを開くときに作らない（_defer_analysis）。
            else _viewer_data_from_file(file_path, previous, defer_analysis=not models)
        )
    )
    if not models:
        return await base
    if code.strip():
        # ① がコードのときは、コードを実行し終えてから比較モデルを読む。コードが作ったファイルは実行前後の作業ディレクトリの
        # 差で見つけるので、同時に読むと比較モデルのビューア用データ（cad_view_*.json）までコードの生成物に数えてしまう。
        made_first = await base
        if isinstance(made_first, str):
            return made_first
    loads = [asyncio.ensure_future(limited(_viewer_data_from_file(model))) for model in models]
    surface_source = _base_surface_source(file_path) if not code.strip() else None
    surface = asyncio.ensure_future(limited(_base_surface_file(surface_source))) if surface_source is not None else None
    pending = [base, *loads, *([surface] if surface is not None else [])]
    try:
        made = await base
        if isinstance(made, str):
            return made
        inputs: list[dict[str, str]] = []
        for model, task in zip(models, loads):
            loaded = await task
            if isinstance(loaded, str):
                inputs.append({"input": model, "error": loaded.removeprefix("Error: ")})
            else:
                inputs.append({"input": model, "data": str(loaded[1])})
        surface_file = await surface if surface is not None else None
    finally:
        # ① が読めなかった等で途中で抜けたときは、まだ動いている読み込みを止める（サブプロセスは終わるまで動き、結果は使わない）。
        for task in pending:
            if not task.done():
                task.cancel()
    # 比較モデルの位置合わせ・偏差は、できたビューア用データに後から足す（キャッシュには入れない）。
    base_surface = {"base_surface_file": str(surface_file), "base_surface_source": str(surface_source)} if surface_file else {}
    with_cmp = await _attach_comparisons(made[0], made[1], inputs, align, base_surface)
    if isinstance(with_cmp, str):
        return with_cmp
    # 読めなかった比較モデルがあるときは取っておかない（次に開いたとき、読めるようになっていれば読み直す）。
    if cmp_key is not None and not any("error" in i for i in inputs) and not any(e.get("error") for e in _comparison_entries(with_cmp[0])):
        cache_dir, cache_bytes = _cache_settings()
        await asyncio.to_thread(viewer_cache.store, cache_dir, cmp_key, with_cmp[1], cache_bytes)
    return with_cmp[0], with_cmp[1], made[2]


def _compare_cache_key(file_path: str, previous: str, models: list[str], align: str) -> str | None:
    """① と比較モデル ②③④ を合わせて偏差を足したビューア用データのキャッシュのキー（使えなければ None）。

    ① の CAD ファイルのキー（viewer_cache.cache_key）に、比較モデルのファイルの目印・位置合わせの方法・偏差の設定を足す。
    """
    _cache_dir, cache_bytes = _cache_settings()
    if cache_bytes <= 0:
        return None
    path, _err = _resolve_input_path(file_path)
    # ① がビューア用データ（自動で保存したもの等）のときは使わない（中身の一部を開くたびに捨てる・足すため）。
    if path is None or not path.is_file() or format_of(path) in (None, "VIEWER_JSON"):
        return None
    try:
        signatures = [viewer_cache.file_signatures(m) for m in models]
    except OSError:
        return None
    options = {**_options(previous), "compare": {**_compare_options(), "align": align, "models": signatures}}
    return viewer_cache.cache_key(path, options, _state._SCRIPT_PYTHON)


async def _cached_compare(key: str) -> tuple[dict, Path, list[str]] | None:
    """比較モデルまで足したビューア用データのキャッシュがあれば、会話の _tmp_ に写して読んだもの。"""
    cache_dir, _cache_bytes = _cache_settings()
    cached = await asyncio.to_thread(viewer_cache.lookup, cache_dir, key)
    if cached is None:
        return None
    out = _new_data_path(_resolve_exec_workdir(), prefix="cad_view_compare")
    try:
        await asyncio.to_thread(shutil.copyfile, cached, out)
        made = await asyncio.to_thread(_load_data, out)
    except OSError:
        logger.warning("show_cad_viewer: could not use the cached comparison %s", cached, exc_info=True)
        made = None
    if made is None or isinstance(made, str):
        out.unlink(missing_ok=True)
        return None
    logger.info("show_cad_viewer: used the cached comparison (models and deviations) for %s", made[0].get("source", {}).get("path"))
    return made


# 偏差を測る ① を細かく分け直せる形式（src/cad/reference.py の _CAD_FORMATS と同じ）。
_BASE_SURFACE_FORMATS = ("STEP", "IGES", "BREP", "BIN")


def _base_surface_source(file_path: str) -> Path | None:
    """偏差を測る ① の細かい三角形を、① の読み込みと同時に作れるなら、その CAD ファイル（ビューア用データの source.path と同じ）。"""
    path, _err = _resolve_input_path(file_path)
    if path is None or not path.is_file() or format_of(path) not in _BASE_SURFACE_FORMATS:
        return None
    return path


async def _base_surface_file(path: Path) -> Path | None:
    """偏差を測る ① の細かい三角形（.npz。src/cad/reference.py の write_base_surface）を作る（キャッシュも使う）。

    作れなければ None（--compare の中で作り直すか、表示用の三角形で測る）。
    """
    from ..cad.reference import base_surface_params

    params = base_surface_params(_compare_options())
    workdir = _resolve_exec_workdir()
    out = _new_data_path(workdir, prefix="cad_base_surface").with_suffix(".npz")
    cache_dir, cache_bytes = _cache_settings()
    key = (
        await asyncio.to_thread(viewer_cache.cache_key, path, {"base_surface": params}, _state._SCRIPT_PYTHON)
        if cache_bytes > 0
        else None
    )
    cached = await asyncio.to_thread(viewer_cache.lookup, cache_dir, key, ".npz") if key else None
    if cached is not None:
        try:
            await asyncio.to_thread(shutil.copyfile, cached, out)
            return out
        except OSError:
            logger.warning("show_cad_viewer: could not use the cached base surface %s", cached, exc_info=True)
    cmd = [_state._SCRIPT_PYTHON, str(_RUN_CAD), "--base-surface", str(path), "--out", str(out), "--options", json.dumps(_compare_options())]
    failed = await _run(cmd, workdir)
    if failed or not out.is_file():
        logger.info("show_cad_viewer: could not make the base surface of %s in advance: %s", path.name, failed)
        out.unlink(missing_ok=True)
        return None
    if key:
        await asyncio.to_thread(viewer_cache.store, cache_dir, key, out, cache_bytes, ".npz")
    return out


def _compare_options() -> dict[str, Any]:
    """--compare・--base-surface に渡す設定（比較モデルを除く）。"""
    return {
        **_options(),
        "reference_deflection_ratio": _setting("cad_viewer_reference_deflection_ratio", 0.0002),
        "deviation_tolerance": _deviation_tolerance(),
    }


async def _attach_comparisons(
    data: dict, data_path: Path, inputs: list[dict[str, str]], align: str, base_surface: dict[str, str] | None = None
) -> tuple[dict, Path] | str:
    """ビューア用データに比較モデル ② ③ ④ を ① に合わせた位置・偏差を足したもの（サブプロセス run_cad.py --compare）と、その JSON。

    inputs は比較モデルごとの {"input": 渡されたファイル, "data": そのビューア用データ} か {"input", "error"}。比較モデルは ① と
    同じ読み込み（_viewer_data_from_file。キャッシュも使う）でビューア用データにしてあるので、面・エッジ・頂点・穴・外周・部品と
    ゼブラ・曲率の値（CAD は B-rep の正確な値）を ① と同じ形で持つ。base_surface は先に作った ① の細かい三角形
    （base_surface_file・base_surface_source。無ければ --compare の中で作る）。
    """
    workdir = _resolve_exec_workdir()
    out = _new_data_path(workdir, prefix="cad_view_compare")
    options = {**_compare_options(), **(base_surface or {}), "compare_models": inputs, "align": align}
    cmd = [_state._SCRIPT_PYTHON, str(_RUN_CAD), "--compare", str(data_path), "--out", str(out), "--options", json.dumps(options)]
    failed = await _run(cmd, workdir)
    if failed:
        return failed
    made = await asyncio.to_thread(_load_data, out)
    if isinstance(made, str):
        return made
    # CadQuery のコードの形は、ビューア用データの隣の .brep を読み直す（保存・比較）。新しい JSON の隣にも写す。
    brep = data_path.with_suffix(".brep")
    if brep.is_file() and not out.with_suffix(".brep").exists():
        try:
            shutil.copyfile(brep, out.with_suffix(".brep"))
        except OSError:
            logger.debug("show_cad_viewer: could not copy %s", brep, exc_info=True)
    return made[0], made[1]


def _tail(text: str) -> str:
    text = (text or "").strip()
    return text if len(text) <= _OUTPUT_TAIL_CHARS else "...\n" + text[-_OUTPUT_TAIL_CHARS:]


@tool(response_format="content_and_artifact")
async def show_cad_viewer(
    question: str,
    file_path: str = "",
    code: str = "",
    select: list[SelectKind] | None = None,
    compare_with: str = "",
    compare_models: list[str] | None = None,
    align: AlignMode = "none",
    viewer_ai_instruction: str = "",
    viewer_ai_return_result: bool = False,
) -> tuple[str, dict | None]:
    """Show a 3D model (CAD file, STL or CadQuery shape) in the 3D viewer in the chat, and return the elements the user selects.

    This is the tool for any request to show or view a model in 3D ("3D表示", "3Dで見せて", "3Dビューアで開いて").
    The user can rotate, zoom and pan the model, select faces / edges / vertices (or whole parts of an
    assembly, or holes and outer boundaries of an open surface / mesh) by clicking, box selection, "select all" or "same color" / "same part / layer", hide parts / layers, change face and part
    colors, ask the viewer's built-in AI to operate the viewer, to change the shape (it reopens the viewer with the new version)
    or to pass a request on to you, and press "Close" (only the user closes the viewer). This tool waits for that, writes the geometry of
    each selected element (type such as PLANE/CYLINDER/LINE/CIRCLE, area or length, center, normal,
    radius, bounding box, neighbouring elements, and CadQuery selectors that pick exactly that
    element) to a JSON file, and returns a short summary with that file as @N. Use it when the user
    wants to point at part of a model ("make a hole in this face", "round this edge"), or just wants
    to look at a model.

    It opens only after the plan has been approved with create_plan/approve_plan (also for a file),
    because the viewer's built-in AI can write files and run skills. Put opening the viewer, and what
    to do in it, in the plan.

    Give exactly one of file_path or code.

    file_path: a CAD file (absolute path or @N). Supported extensions:
      .step/.stp (STEP, keeps assembly parts, names and colors), .iges/.igs (IGES, same),
      .brep/.brp (BREP), .bin (binary BREP), .dxf (2D: closed outlines become faces, open lines
      are free curves, POINTs are free points, layers are parts),
      .stl (ASCII or binary, including colored binary STL; STL has no B-rep, so faces are planar
      regions of triangles and edges are their borders, with no vertices. However many triangles
      it has, an STL can always be read: when the request needs a value the result does not have,
      delegate to the explore sub-agent as id_note in the result says, instead of assuming it
      cannot be read),
      .json (viewer data this tool returned before; shows the same model again without rebuilding).

    code: CadQuery Python code. Put the shape in a variable named `result`, or call
      `show_object(shape)` (several calls are shown together). Workplane, Shape, Sketch, Assembly
      and Vector (a point) are accepted. Like execute_python_code, its cwd is this session's temporary
      folder, and writes are limited to the working directory. Files it writes (e.g. an exported .step) are
      registered as @N.

    compare_with: the previous version of the model (a STEP/IGES/BREP/BIN file, or viewer_data this
      tool returned, as an absolute path or @N). The result then has "diff": volumes before / after,
      common, added and removed material (exact B-rep booleans), holes and bosses added or removed,
      solid counts and size, and warnings. The viewer shows added material in green and removed
      material in red.

    compare_models: up to 3 models (②, ③, ④) to compare with the shown model, which is ① the base
      (nominal) model: e.g. file_path = the CAD model and compare_models = scanned STLs, or other versions
      of a part (STEP/IGES/BREP/BIN/STL files or viewer_data, absolute paths or @N). Unlike compare_with,
      it works for STL too and gives a deviation map on each of ②③④: the signed distance from every point
      of that model to the surface of ① (positive = outside ① = extra material). Every comparison is
      against ①, never between ②③④. The viewer overlays them on ① or shows them side by side in a split
      view, and can align each of ②③④ to ①: best fit, best fit on the selected faces of ①, or datums
      A/B/C (+ optional D, picked on ①; points and up to 2 datum holes with round pins, 3-2-1 like a
      checking fixture). The result then has "comparison" (per model: alignment method, transform, RMS,
      deviation statistics with the tolerance, and deviation per selected face of ①).
    align: how to place ②③④ on ① before measuring when the viewer opens:
      "none" (keep the coordinates; use this when all are in the same coordinate system) or
      "bestfit" (least-squares best fit, for a scan in its own coordinates). The user can re-align
      in the viewer.

    The viewer can also show the model with zebra stripes (reflection lines from a dome, or from
    horizontal / vertical tube lights on a cylinder or a flat panel) and a curvature color map (mean, Gaussian, max / min principal
    curvature) to check surface quality; no parameter is needed for these.

    viewer_ai_instruction: delegate viewer operations to the viewer's built-in AI, like giving a task to a
      sub-agent. As soon as the viewer opens, that AI carries out this instruction in the viewer (select
      elements by condition, hide / color them, set the view, zebra / curvature / deviation display and their
      settings, measure, align, save views, change the shape and show the new version), e.g. "select all holes of
      diameter 5, color them red and show the model from the top". Write it as one complete request in the user's language.
    viewer_ai_return_result: with viewer_ai_instruction, set this to true when you need the result to continue: when
      that AI has finished, the viewer asks the user to hand the result (selection, viewer_ai_log, measurements) back to
      you, and you continue after the user accepts. The viewer never closes without the user. Default false: the
      viewer simply stays open for the user, and your turn ends when the user closes it.

    Element IDs are 0-based in CadQuery order: face i is
    `cq.Workplane().add(shape).faces().vals()[i]` (same for edges() / vertices()) for the same shape.
    They are valid only for the shape whose model.digest they came from: after the shape changes,
    find elements again by geometry (center, normal, radius) or selectors, not by the old IDs.
    For STL, IDs are mesh regions and have no CadQuery equivalent.

    How to edit a model reliably:
      1. If a size needed for the change was not given by the user, ask the user instead of guessing it.
      2. After changing a model with code, call this tool with compare_with set to the previous version
         and check the numbers in model.check and diff (volume added / removed, holes before / after,
         warnings) before saying the edit is done. Do not rely on the picture alone.
      3. If the numbers show an unintended change, fix it at most twice; if it is still wrong, tell the
         user what is wrong and ask how to proceed.

    Args:
        question: What you want the user to select, shown above the viewer
            (e.g. "Select the face to put the hole in").
        file_path: The CAD file to show (see above). Leave empty when using code.
        code: CadQuery code that makes the shape (see above). Leave empty when using file_path.
        select: Which kinds of elements you want the user to select: any of "face", "edge", "vertex",
            "part", "hole", "outer". The viewer opens in the first of them that the model has; the user can
            still switch to any kind the model has. Default: all kinds the model has ("part" only for an assembly with 2 or more
            parts, "vertex" not for STL, "hole" only for a model with holes in it (open surfaces and meshes, or
            hole mouths of solids and closed meshes), "outer" only for an open surface or mesh, or a solid / closed
            mesh whose flat faces have hole mouths).
        compare_with: The previous version of the model to compare with (see above). Leave empty
            for no comparison.
        compare_models: The models ②③④ to measure against ① for the deviation maps and alignment
            (see above). Leave empty for none.
        align: "none" or "bestfit" (see above). Used only with compare_models.
        viewer_ai_instruction: The task for the viewer's built-in AI to start with (see above). Leave empty
            to let the user operate the viewer.
        viewer_ai_return_result: Ask the user to hand the result back to you when the viewer AI has finished (see above).

    Returns:
        A short JSON summary whose size does not depend on how many elements were selected:
        selected_count, selected_by_kind, selection_file (@N of a JSON with every selected element
        and its geometry under "selected", and the color changes under "color_changes"; it can be
        very large, so read only the fields you need with json_query), model (format, units, size,
        element counts, digest, check = solids / valid / open edges / volume / warnings, features =
        holes and bosses of solids and closed meshes grouped by shape (round = diameter; rectangle,
        roundedRectangle, polygon with sides and acrossFlats, other = width x height) and depth, holes = holes inside an open surface or mesh
        grouped by diameter and normal, and local_axes = local coordinate systems found as three
        perpendicular lines), diff when compare_with was given, comparison when compare_models was given,
        local_axis when the user viewed the
        model in a local coordinate system (then selected elements and measurements also have
        'local' values), and
        viewer_data (@N of the viewer data). If the user changed face / part
        colors in the viewer, also color_change_count (the original model file itself is not changed).
        If the user measured in the viewer (point coordinates, R / diameter, point distance, point-to-edge normal distance,
        plane distance or angle, 3-point arc), also measurements: one small entry per measurement with its values.
        If the user had the viewer's built-in AI operate the viewer, also viewer_ai_log (its conversation; the
        selection and display already include what it did).
        If the user passed you a request from the viewer (the viewer's built-in AI proposed it and the user
        accepted), it comes first as user_instruction: treat it as the user's next request
        about the selected elements. Then a small screenshot of the viewer when it closed (selected
        elements highlighted) is also shown to you as an image, and screenshot is its @N. When the user
        pressed "Close" (it has no field for a request to you), your turn ends there and you are not called
        after it, even with a selection: the user gives the next request in a new message (the result stays
        in the conversation). To have the user pick elements for an edit, tell them to ask the viewer's
        built-in AI for the edit (it makes the change there or passes it to you), or to close and then write
        the request.
        If the viewer's built-in AI opened another model in the viewer (e.g. a changed version it made), the text before the
        JSON says so, and the result is about the model that was shown last (model.source).
        When the user pressed "Save" in the viewer, the 3D model with the viewer's colors and hidden
        parts applied was exported (STEP for STEP/IGES/BREP/CadQuery, DXF for DXF, colored STL for STL),
        and its download button has already been shown in the chat (no need for provide_download).
        If the user changed colors or the display, viewer_data is viewer data with those changes
        (saved automatically).
        It returns an "Error: ..." string (never raises) if the input is wrong, the code or file
        fails, the plan is not approved, or there is no answer within the timeout. Closing the viewer is
        not an error: it returns the selection as above.
    """
    shot: dict[str, Any] = {}
    delegate = _ViewerAiTask(
        instruction=(viewer_ai_instruction or "").strip()[:_MESSAGE_MAX_CHARS],
        return_result=bool(viewer_ai_return_result),
    )
    if delegate.return_result and not delegate.instruction:
        return "Error: viewer_ai_return_result needs viewer_ai_instruction (the task for the viewer's AI).", None
    if delegate.instruction and not _setting("cad_viewer_ai_enabled", True):
        return (
            "Error: the viewer's built-in AI is disabled in config.ini ([cad_viewer] ai_enabled=false), so "
            "viewer_ai_instruction cannot be used. Call again without it and ask the user to operate the viewer."
        ), None
    text = await _show_cad_viewer(question, file_path, code, select, shot, compare_with, compare_models or [], align, delegate)
    return text, shot.get("artifact")


_VIEWER_NOT_APPROVED = (
    "Error: the 3D viewer opens only after the plan has been approved (the viewer's AI can write files and run "
    "skills). Create a plan with create_plan that includes opening the 3D viewer and what to do in it, get the "
    "user's approval with approve_plan, and then call this tool again. If your tools do not include "
    "create_plan/approve_plan (you are a sub-agent), do not try again; report this error as is to the delegator."
)


@dataclass(frozen=True)
class _ViewerAiTask:
    """メインの AI がビューアの AI へ任せる指示（開いたらすぐ実行する）と、終わったら結果を返すよう利用者に確かめるか。"""

    instruction: str = ""
    return_result: bool = False


# ビューア用データ・その JSON・注意（_load_models の戻り値）。
_Loaded = tuple[dict, Path, list[str]]


@dataclass(frozen=True)
class _PreparedModel:
    """ビューアの AI の open_model・利用者の「前のモデル」で次に開くモデル（_prepare_open_model が読み込みまで済ませたもの）。"""

    open_id: str
    loaded: _Loaded
    # 開き直すときの show_cad_viewer の引数（① のファイル・比較モデル・位置合わせ）。
    file_path: str
    models: list[str]
    align: str
    # 前のモデルへ戻るか（履歴を 1 つ減らす）。
    back: bool
    # ビューアの AI へ伝える結果（開いたファイル・形の検査・前の版との差）。
    note: str


@dataclass(frozen=True)
class _Reopen:
    """開き直すビューア（モデルの並べ替え・open_model・前のモデル）へ、前のビューアから引き継ぐもの。"""

    # 読み込み済みのモデル（無ければ file_path・compare_models から読む）。
    loaded: _Loaded | None = None
    # 前に出していたモデルのビューア用データ（古い順。色・表示の変更を反映したもの）。
    previous: tuple[str, ...] = ()
    # ブラウザが手元に残した、右のパネルの AI とのやり取りの ID（frontend の cad/aiCarry.ts）と、その後ろに足す結果。
    ai_carry: str = ""
    ai_note: str = ""
    # サーバーが持つ、そのやり取りの状態（_SaveTarget の同じ名前の項目）。
    ai_state: dict[str, Any] = field(default_factory=dict)


# 開き直すビューアの _SaveTarget へ写す、右のパネルの AI の状態（要約は、ブラウザが覚えている件数 log_base と組なので要る）。
_AI_STATE_FIELDS = ("ai_summary", "ai_last_usage", "ai_images_rejected", "ai_logged_request", "delegated")


async def _show_cad_viewer(
    question: str,
    file_path: str,
    code: str,
    select: list[str] | None,
    shot: dict[str, Any],
    compare_with: str = "",
    compare_models: list[str] | str | None = None,
    align: str = "none",
    delegate: _ViewerAiTask | None = None,
    reopen: _Reopen | None = None,
) -> str:
    """show_cad_viewer の本体。指示付きの確定で画面を撮っていれば、LLM へ見せる画像を shot["artifact"] に入れる。"""
    delegate = delegate or _ViewerAiTask()
    reopened = reopen is not None
    reopen = reopen or _Reopen()
    if not _setting("cad_viewer_enabled", True):
        return "Error: the 3D viewer is disabled in config.ini ([cad_viewer] enabled=false)."
    # ビューアの AI は Write・Edit・スキル（run_script 等）を使うので、ビューア自体を計画の承認の後だけ開く
    # （開いてから「Plan Mode なので書けない」で止まらないように）。
    # 開き直すときは確かめ直さない（開いている間に承認が取り消されても、利用者の見ているビューアを消さない）。
    if not reopened and not cl.user_session.get("plan_approved"):
        logger.info("show_cad_viewer: blocked because the plan is not approved")
        return _VIEWER_NOT_APPROVED
    file_path, code = (file_path or "").strip(), code or ""
    if bool(file_path) == bool(code.strip()):
        return "Error: give exactly one of file_path (a CAD file) or code (CadQuery code)."
    bad = [k for k in (select or []) if k not in _ALL_KINDS]
    if bad:
        return f"Error: unknown kinds in select: {bad}. Use any of {list(_ALL_KINDS)}."

    previous = ""
    if (compare_with or "").strip():
        previous = await _resolve_compare_with(compare_with.strip())
        if previous.startswith("Error:"):
            return previous
    models = _resolve_compare_models(compare_models)
    if isinstance(models, str):
        return models
    if align not in ("none", "bestfit"):
        return f"Error: align must be 'none' or 'bestfit' (got {align!r})."
    # 大きな CAD ファイルは形を読んでビューア用データにするまで 1 分以上かかることがあるので、その間は準備中と出しておく
    # （ビューアが出るまで何も表示されず、止まったように見えないように）。
    made: _Loaded | str | None = reopen.loaded
    if made is None:
        notice = await _show_preparing_notice()
        try:
            made = await _load_models(file_path, code, previous, models, align)
        finally:
            await _remove_notice(notice)
    if isinstance(made, str):
        return made
    data, data_path, notes = made
    if not reopened and (check_note := await _show_image_check(file_path, code)):
        notes = [*notes, check_note]
    # 前の版のビューア用データの基準モデル・偏差（① の頂点の偏差。向きが今と逆）は使わない。
    data.pop("reference", None)
    data.pop("deviation", None)

    # 選ぶ種類のボタンは、モデルが持つ種類をすべて出す（AI が select で絞っても、利用者は切り替えられる）。
    # select は開いたときのモードと、AI が欲しい種類の目安に使う。
    # 比較モデル（②③④）でも選べるので、それらが持つ種類も含める。
    if data.get("topologyDeferred") and {"hole", "outer"} & set(select or []):
        # AI が穴・外周を選ばせたいときは、選べる状態で開く。
        notice = await _show_preparing_notice()
        try:
            await _complete_topology(data, data_path)
        finally:
            await _remove_notice(notice)
    have = set(_available_kinds(data, None))
    if data.get("topologyDeferred"):
        # 開いた後に求める。見つからなければビューアがボタンを消す。
        have |= {"hole", "outer"}
    for entry in _comparison_entries(data):
        if not entry.get("error"):
            have |= set(_available_kinds(entry, None))
    kinds = [k for k in _ALL_KINDS if k in have]
    if not kinds:
        return "Error: the model has no faces, edges or vertices to select."
    wanted = _available_kinds(data, select)
    initial_kind = wanted[0] if wanted else kinds[0]
    data_token = _register_file(data_path, "3D viewer data (show_cad_viewer)")
    save_id = uuid.uuid4().hex
    thread_id = cl.user_session.get("thread_id") or "_no_session"
    # ブラウザへ送るパッケージ（ビューア用データは props に入れず、ブラウザが HTTP で取りに来る）。
    package_path = _new_data_path(_resolve_exec_workdir(), prefix="cad_package").with_suffix(".lcvd")
    try:
        compress = bool(_setting("cad_viewer_package_compression", True))
        await asyncio.to_thread(lambda: write_package(data, package_path, compress=compress))
    except (OSError, ValueError) as e:
        logger.warning("show_cad_viewer: could not write the viewer package", exc_info=True)
        package_path.unlink(missing_ok=True)
        return f"Error: could not prepare the 3D data for the viewer ({type(e).__name__}: {e})."
    data_id = uuid.uuid4().hex
    _VIEWER_PACKAGES[data_id] = ViewerPackage(path=package_path, thread_id=thread_id)
    _SAVE_TARGETS[save_id] = _SaveTarget(
        data=data, out_dir=_resolve_workdir(need_write=True), thread_id=thread_id, data_path=data_path, package_path=package_path,
        align=align, previous=reopen.previous, **{"delegated": delegate.instruction, **reopen.ai_state}
    )
    align_state = _new_align_state(data, thread_id)
    if align_state is not None:
        _ALIGN_STATES[save_id] = align_state
    topology_task = None
    if data.get("topologyDeferred"):
        topology_task = _SAVE_TARGETS[save_id].topology_task = asyncio.create_task(_complete_topology(data, data_path))
    answer = None
    try:
        answer = await _ask_selection(question, data, kinds, save_id, data_id, align_state is not None, initial_kind, delegate, reopen)
    finally:
        target = _SAVE_TARGETS.pop(save_id, None)
        # 確定したときは穴の数なども LLM へ返すので待つ。閉じた・開き直すときは使わない。
        settled = answer[0] if isinstance(answer, tuple) else {}
        reopening = settled.get("open_model") is not None or settled.get("swap_models") is not None
        try:
            await _settle_topology(topology_task, wait=bool(settled) and bool(settled.get("submitted", True)) and not reopening)
        finally:
            # 待つ間に停止されても、ビューアの後片付けは済ませる。
            _ALIGN_STATES.pop(save_id, None)
            if target is not None:
                await _stop_viewer_ai_job(target)
            if target is not None and target.ai_guard is not None:
                _clear_viewer_ai_guard(target.ai_guard[1])
            if align_state is not None:
                # 位置合わせの計算の途中で確定・閉じたときは、終わるのを待つ（終わった結果を LLM へ返す）。
                async with align_state.lock:
                    _drop_align_state(align_state)
            _VIEWER_PACKAGES.pop(data_id, None)
            # ビューアは答え（時間切れ・閉じたを含む）を受け取った時点で消えるので、パッケージも消す（大きいため）。
            try:
                package_path.unlink(missing_ok=True)
            except OSError:
                logger.debug("show_cad_viewer: could not remove the viewer package %s", package_path, exc_info=True)
    if target is not None:
        # 「保存」の書き出しの途中で確定・閉じたときは、書き終わるのを待つ（待たないと書き出したことを LLM へ伝えられず、
        # 後からダウンロードボタンだけがチャットに出る）。もう新しい保存は受け付けない（_SAVE_TARGETS から外した）。
        async with target.lock:
            pass
    # 閉じた・時間切れでも LLM へ伝える注意（書き出したモデル・自動で保存したビューア用データ）。
    extra: list[str] = []
    if target is not None and target.saved is not None:
        tokens = [tok for _path, tok in target.exports.values()] or [target.saved_token]
        extra.append(
            f"The user exported the 3D model from the viewer to {', '.join(tokens)} (colors and hidden parts applied; compared models "
            "at their aligned position when chosen; the download buttons are already in the chat; no need for provide_download)."
        )
        if target.notes:
            extra.append("Notes on the exported file (tell the user if they matter): " + " / ".join(target.notes))
    if target is not None and target.screenshots:
        shots = ", ".join(f"{tok} ({label})" if label else tok for tok, label in target.screenshots)
        extra.append(
            f"The user took {len(target.screenshots)} screenshot(s) of the viewer (PNG, as shown on the screen): {shots}. "
            "Use them when the user asks for a report or a picture of the model (the download buttons are already in the chat)."
        )
    if isinstance(answer, str):
        return "\n".join([answer, *extra])
    order = _swap_order(answer[0].get("swap_models"), data)
    if order is not None:
        # ビューアの「① にする」・ビューアの AI の並べ替え: モデル（① ② ③ ④）を order の順に並べ直して開き直す
        # （order[k] = 新しい k 番目に置く今のモデル。0 = ①、1..3 = ②③④）。
        # 位置を合わせていたら、並べ替えた後も合わせる（基準が変わると変換の向きも変わるので合わせ直す）。
        swapped_align = "bestfit" if _is_aligned(align, align_state) else "none"
        current = [_model_source(data, data_path), *(_comparison_input(c) for c in _comparison_entries(data))]
        new_base = current[order[0]]
        new_models = [current[j] for j in order[1:]]
        moved = [k for k, j in enumerate(order) if j != k]
        if len(moved) == 2 and moved[0] == 0:
            what = f"swapped ① and {_MARKS[moved[1] - 1]}"
        else:
            what = "reordered the models (" + ", ".join(
                f"{_ALL_MARKS[j]} -> {_ALL_MARKS[k]}" for k, j in enumerate(order) if j != k
            ) + ")"
        next_reopen = _Reopen(
            previous=reopen.previous,
            ai_carry=_carry_id(answer[0]),
            ai_note=f"reorder_models: done, {what}. The viewer was reopened with the new order (do not reorder again); selections and colors started over.",
            ai_state=_ai_state(target),
        )
        # 開き直したビューアが閉じるまで待つ間、前のモデルのデータ（大きいと数百 MB）を持ち続けない。
        data = made = target = align_state = answer = None  # type: ignore[assignment]
        text = await _show_cad_viewer(question, new_base, "", select, shot, "", new_models, swapped_align, None, next_reopen)
        swapped = (
            f"The user {what} in the viewer: the base model ① (selection; deviations are measured against it) "
            f"is now {new_base}, and the compared models are "
            + ", ".join(f"{_MARKS[i]} {p}" for i, p in enumerate(new_models))
            + "."
        )
        # 何度も入れ替えたときに古い順に並ぶよう、開き直した結果（その中の入れ替えの注意）より前に置く。
        return "\n".join([swapped, text, *extra])
    prepared = target.prepared if target is not None else None
    if prepared is not None and answer[0].get("open_model") == prepared.open_id:
        # ビューアの AI の open_model・利用者の「前のモデル」: 読み込み済みのモデルで開き直す。
        shown = _model_name(data)
        if prepared.back:
            previous_models = reopen.previous[:-1]
        else:
            # 今のモデルは、色・表示の変更を反映したビューア用データで残す（元のファイルを上書きされても戻れるように）。
            kept = await asyncio.to_thread(_keep_shown_model, data, data_path, answer[0], answer[2], align_state)
            previous_models = (*reopen.previous, kept)[-_PREVIOUS_MODELS_MAX:]
        next_reopen = _Reopen(
            loaded=prepared.loaded,
            previous=previous_models,
            ai_carry=_carry_id(answer[0]),
            ai_note=prepared.note,
            ai_state=_ai_state(target),
        )
        who = "The user went back to the previous model in the viewer" if prepared.back else "The viewer's built-in AI opened another model in the viewer"
        opened = f"{who}: {_model_name(prepared.loaded[0])} (shown before: {shown}). The result below is about the model shown last. Use that file, not the one shown before, for further changes."
        args = (prepared.file_path, "", select, shot, "", prepared.models, prepared.align, None, next_reopen)
        data = made = target = align_state = answer = prepared = next_reopen = None  # type: ignore[assignment]
        text = await _show_cad_viewer(question, *args)
        return "\n".join([opened, text, *extra])
    # ビューアを閉じる合図（clear_ask・remove_element）は送信の待ち行列に入っただけで、イベントループに戻るまで
    # ブラウザへ届かない。この後の書き出し（大きな CAD ではビューア用データが数十 MB）を同期で行うと、その間
    # ビューアが閉じずに固まって見えるので、一度ループに譲ってから重い処理をスレッドで行う。
    await asyncio.sleep(_UI_FLUSH_SECONDS)
    ends_turn = _closed_without_request(answer)
    text = await asyncio.to_thread(_finish_answer, data, answer, data_token, notes, extra, shot, align_state, ends_turn)
    if ends_turn and not text.startswith("Error:"):
        # app.py の on_tool_end がこの印を見て、メインの AI を呼ばずにこのターンを終える。
        shot["artifact"] = {**(shot.get("artifact") or {}), END_TURN_ARTIFACT_KEY: True}
    return text


# 「前のモデル」で戻れる数の上限（古いものから外す）。
_PREVIOUS_MODELS_MAX = 20


def _carry_id(res: dict[str, Any]) -> str:
    """ブラウザが手元に残した、右のパネルの AI とのやり取りの ID（無ければ空）。"""
    raw = res.get("ai_carry")
    return raw[:64] if isinstance(raw, str) else ""


def _ai_state(target: "_SaveTarget | None") -> dict[str, Any]:
    return {k: getattr(target, k) for k in _AI_STATE_FIELDS} if target is not None else {}


def _model_name(data: dict) -> str:
    """モデルのファイル（コードから作った形なら "a CadQuery shape"）。"""
    return str((data.get("source") or {}).get("path") or "a CadQuery shape")


def _keep_shown_model(
    data: dict, data_path: Path, res: dict[str, Any], colors: list[dict[str, Any]], align_state: "_AlignState | None"
) -> str:
    """別のモデルを開く前に、今のモデルを色・表示・位置合わせの変更ごと残したビューア用データ（変更が無ければ開いたときのもの）。"""
    try:
        if align_state is not None and align_state.changed:
            _store_alignment(data, align_state, res.get("deviation_tolerance"))
            res = {**res, "_alignment_changed": True}
        return _auto_save_view(data, res, colors) or str(data_path)
    except Exception:  # noqa: BLE001 - 変更を残せなくても、新しいモデルは開く
        logger.warning("show_cad_viewer: could not keep the changes of the model shown before", exc_info=True)
        return str(data_path)


# open_model の比較（形のブーリアン）ができる形式。
_BREP_FORMATS = ("STEP", "IGES", "BREP", "BIN")


async def _prepare_open_model(target: "_SaveTarget", save_id: str, path_raw: str, compare: bool) -> str:
    """ビューアの AI の open_model のモデルを読み込んでおく（開き直しても失敗しないと分かってからビューアを閉じるため）。

    Returns:
        "" か、開けない理由（ビューアは今のモデルのまま続ける）。
    """
    path, err = _resolve_input_path(path_raw)
    if path is None:
        return err
    if not path.is_file():
        return f"the file does not exist: {path}"
    data = target.data
    models = _open_model_comparisons(data)
    align_state = _ALIGN_STATES.get(save_id)
    align = "bestfit" if models and _is_aligned(target.align, align_state) else "none"
    previous, no_diff = "", ""
    if compare:
        src = data.get("source") or {}
        shown = str(src.get("path") or "")
        # コードから作った形は format が形式の名前にならないので、残してある BREP があるかで見る。
        if format_of(path) not in _BREP_FORMATS or not (src.get("format") in _BREP_FORMATS or src.get("brep")):
            no_diff = "no 'diff': only STEP / IGES / BREP / BIN models can be compared"
        elif shown and os.path.normcase(str(Path(shown).resolve())) == os.path.normcase(str(path.resolve())):
            no_diff = "no 'diff': the file is the one that was already shown (write a changed version to a new file)"
        else:
            previous = await _resolve_compare_with(shown if shown and Path(shown).is_file() else str(target.data_path))
            if previous.startswith("Error:"):
                previous, no_diff = "", f"no 'diff': {previous.removeprefix('Error: ')}"
    made = await _load_models(str(path), "", previous, models, align)
    if isinstance(made, str):
        return made.removeprefix("Error: ")
    note = _opened_note(made, _model_name(data), no_diff)
    target.prepared = _PreparedModel(uuid.uuid4().hex, made, str(path), models, align, False, note)
    return ""


def _open_model_comparisons(data: dict) -> list[str]:
    """今の比較モデル ②③④ のうち、新しい ① でも比べられるもの（元のファイルが残っているもの）。"""
    return [p for p in map(_comparison_input, _comparison_entries(data)) if p and Path(p).is_file()]


def _opened_note(made: _Loaded, before: str, no_diff: str) -> str:
    """開き直した結果（ビューアの AI のやり取りに足す。形の検査・前の版との差の数値を確かめさせる）。"""
    data, _path, notes = made
    model = {k: v for k, v in _model_summary(data).items() if k in ("format", "units", "size", "counts", "check", "features")}
    info: dict[str, Any] = {"model": model}
    if data.get("diff"):
        info["diff"] = _diff_summary(data["diff"])
    elif no_diff:
        info["note"] = no_diff
    if notes:
        info["notes"] = notes
    text = _clip_text(json.dumps(info, ensure_ascii=False, default=str), _AI_TOOL_RESULT_MAX_CHARS)
    return f"open_model: the viewer now shows {_model_name(data)} (before: {before}). Selections and IDs start over. {text}"


async def open_previous_model(payload: dict[str, Any]) -> dict[str, Any]:
    """ビューアの「前のモデル」（app.py の action_callback "cad_viewer_previous"）。1 つ前のモデルを読み込んでおく。

    Returns:
        {"ok": True, "open_id"} か {"ok": False, "error"}。ブラウザは open_id を答えとして返し、ビューアが開き直る。
    """
    target = _SAVE_TARGETS.get(str(payload.get("save_id") or ""))
    if target is None:
        return {"ok": False, "error": "This viewer is no longer waiting for an answer."}
    if (cl.user_session.get("thread_id") or "_no_session") != target.thread_id:
        return {"ok": False, "error": "This viewer belongs to another conversation."}
    if not target.previous:
        return {"ok": False, "error": "There is no previous model."}
    # ビューア用データには比較モデルと位置合わせも入っているので、読み直さない。
    made = await _load_models(target.previous[-1], "", "", [], "none")
    if isinstance(made, str):
        return {"ok": False, "error": made.removeprefix("Error: ")}
    note = (
        f"The user went back to the previous model: the viewer now shows {_model_name(made[0])} (before: {_model_name(target.data)}). "
        "Selections and IDs start over."
    )
    target.prepared = _PreparedModel(uuid.uuid4().hex, made, target.previous[-1], [], "none", True, note)
    return {"ok": True, "open_id": target.prepared.open_id}


# ツールの結果（ToolMessage.artifact）に付けると、app.py がメインの AI を呼ばずにこのターンを終える印。
END_TURN_ARTIFACT_KEY = "end_turn"


def _closed_without_request(answer: tuple) -> bool:
    """利用者が「閉じる」ボタンで閉じたか（それならメインの AI を呼ばずに、このターンを終える）。

    「閉じる」ボタンにはメインの AI への指示の欄が無いので、選択があっても頼まれたことは無い（メインの AI が選択を求めて
    開いたときも同じ）。ビューアの AI の提案（handoff 操作・任せた指示の結果を返す）を利用者が受けて閉じた（CadViewerBar.tsx が closed_by_ai を
    付ける）ときは、その指示・結果を使ってメインの AI が続ける。読み込めなかったとき（load_error）は利用者へ伝えるので終えない。
    """
    res, _picked, _colors, message = answer
    if not isinstance(res, dict):
        return False
    if res.get("load_cancelled"):
        return True
    if isinstance(res.get("load_error"), str) and res["load_error"].strip():
        return False
    return not message and res.get("closed_by_ai") is not True and res.get("ai_task_done") is not True


def _finish_answer(
    data: dict,
    answer: tuple[dict[str, Any], list[tuple[str, int]], list[dict[str, Any]], str],
    data_token: str,
    notes: list[str],
    extra: list[str],
    shot: dict[str, Any],
    align_state: _AlignState | None = None,
    ends_turn: bool = False,
) -> str:
    """答え後の処理。壊れたビューア用データ（LLM が書いた JSON 等）でも Error: 文字列を返す（例外をもらさない）。

    ends_turn: 利用者が「閉じる」ボタンで閉じたので、この結果でターンを終える（_closed_without_request）。
    """
    try:
        return _finish_answer_body(data, answer, data_token, notes, extra, shot, align_state, ends_turn)
    except Exception as e:  # noqa: BLE001 - LLM が書いた・手で編集した JSON で落とさない（Error: 文字列で返す）
        logger.warning("show_cad_viewer: could not process the viewer's answer", exc_info=True)
        return f"Error: could not process the viewer's answer ({type(e).__name__}: {e}). The selection was lost."


def _finish_answer_body(
    data: dict,
    answer: tuple[dict[str, Any], list[tuple[str, int]], list[dict[str, Any]], str],
    data_token: str,
    notes: list[str],
    extra: list[str],
    shot: dict[str, Any],
    align_state: _AlignState | None = None,
    ends_turn: bool = False,
) -> str:
    """ビューアの答えを受け取った後の処理（自動保存・画面の保存・選択結果の書き出し）。同期処理なのでスレッドで呼ぶ。"""
    res, picked, colors, message = answer
    if align_state is not None and align_state.changed:
        # ビューアで合わせ直した位置と偏差を、自動保存するビューア用データにも残す（開き直すとその位置から始まる）。
        _store_alignment(data, align_state, res.get("deviation_tolerance"))
        res = {**res, "_alignment_changed": True}
    # ブラウザがビューア用データを読み込めなかった・読み込み中に閉じた（CadViewerBar.tsx の CadViewerLoader）。
    # 表示の状態が無いので、自動保存はしない（しないと、隠していた部品を戻したと受け取ってしまう）。
    load_error = res.get("load_error")
    if isinstance(load_error, str) and load_error.strip():
        return "\n".join(
            [
                f"Error: the user's browser could not load the 3D data for the viewer ({load_error.strip()[:300]}). "
                "Tell the user. If the model is very large, a lower [cad_viewer] max_triangles (fewer triangles) may help.",
                *extra,
            ]
        )
    if res.get("load_cancelled"):
        # 読み込み中に「閉じる」を押した（エラーではない。選択も表示の変更も無い）。
        return "\n".join([_LOAD_CLOSED_MESSAGE, *extra])
    attr_changes = _attribute_changes(data, _valid_attributes(data, res.get("attributes")))
    # 色・表示・属性を変えていれば、変更を反映したビューア用データを自動で保存し、それを viewer_data として返す。
    edited_token = _auto_save_view(data, res, colors)
    if not res.get("submitted", True):
        if edited_token:
            extra.append(f"The viewer data with the user's color and display changes was saved to {edited_token} (pass it as file_path to show it again).")
        return "\n".join([_CANCEL_MESSAGE, *extra])
    if edited_token:
        data_token = edited_token
        extra.append("viewer_data has the user's color and display changes (saved automatically).")
    if res.get("normals_changed") is True:
        from ..cad.normals import normal_flips

        counts = [f"{('①', *_MARKS)[k]} {len(normal_flips(d))}" for k, d in _normals_models(data)]
        extra.append(
            f"The user reversed or unified face normals in the viewer: faces now reversed against the original file: {', '.join(counts)} "
            "(edits.normal_flips in viewer_data and in each entry of comparisons; the viewer's Save writes them reversed)."
        )
    screenshot_token = ""
    if message:
        saved = _save_screenshot(res.get("screenshot"))
        if saved is not None:
            screenshot_token = _register_file(saved, "3D viewer screenshot (show_cad_viewer)")
            shot["artifact"] = {
                "image_url": to_data_url(saved),
                "ref": image_ref(saved, screenshot_token if screenshot_token != str(saved) else None),
            }
    measurements = _valid_measurements(data, res.get("measurements"))
    local_axis = _valid_local_axis(data, res.get("local_axis"), res.get("local_axis_def"))
    try:
        comparison = _comparison_summary(data, align_state, picked, res.get("deviation_tolerance"))
    except Exception as e:  # noqa: BLE001 - 比較の要約を作れなくても選択は返す
        logger.warning("show_cad_viewer: could not summarize the comparison", exc_info=True)
        comparison = {"error": f"could not summarize the comparison with the compared models ({type(e).__name__}: {e})"}
    return _format_result(
        data,
        picked,
        data_token,
        [*notes, *extra],
        colors,
        message,
        screenshot_token,
        attr_changes,
        measurements,
        local_axis,
        comparison,
        res.get("_compare_picked") or [],
        _valid_ai_log(res.get("ai_log")),
        res.get("ai_task_done") is True,
        ends_turn,
    )


# 確定したときに LLM へ伝える、右のパネルの AI とのやり取りの件数・1 件の文字数の上限（新しいものを残す）。
_AI_LOG_MAX_ENTRIES = 30
_AI_LOG_ENTRY_CHARS = 600


def _valid_ai_log(raw: Any) -> list[dict[str, str]]:
    """ブラウザから来た右のパネルの AI とのやり取り（[{role: user|ai|result, text}]）を、LLM へ伝える大きさに縮める。"""
    out: list[dict[str, str]] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict) or item.get("role") not in ("user", "ai", "result"):
            continue
        text = item.get("text")
        if not isinstance(text, str) or not text.strip():
            continue
        text = text.strip()
        if len(text) > _AI_LOG_ENTRY_CHARS:
            text = text[: _AI_LOG_ENTRY_CHARS - 1] + "…"
        out.append({"role": item["role"], "text": text})
    return out[-_AI_LOG_MAX_ENTRIES:]


def _screenshot_long_side() -> int:
    """指示付きで確定したときに撮る画面の長辺。[cad_viewer] screenshot_enabled=false か 0 以下なら 0（撮らない）。"""
    if not _setting("cad_viewer_screenshot_enabled", True):
        return 0
    return max(0, int(_setting("cad_viewer_screenshot_long_side_pixels", 512)))


_PNG_DATA_URL_PREFIX = "data:image/png;base64,"
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
# ブラウザから受け取る画面の画像の大きさの上限（低解像度で撮るので、これを超えるものは受け付けない）。
_SCREENSHOT_MAX_BYTES = 4 * 1024 * 1024


def _save_screenshot(raw: Any) -> Path | None:
    """ビューアが撮った画面（PNG の data URL）を、そのセッションの `_tmp_` フォルダに PNG で保存する。

    撮っていない・形がおかしい・大きすぎる・書けないときは None（選択と指示はそのまま返す）。
    """
    if _screenshot_long_side() <= 0:
        return None
    if not isinstance(raw, str) or not raw.startswith(_PNG_DATA_URL_PREFIX):
        return None
    b64 = raw[len(_PNG_DATA_URL_PREFIX) :]
    if len(b64) > _SCREENSHOT_MAX_BYTES * 4 // 3 + 4:
        logger.warning("show_cad_viewer: the screenshot is too large (%d chars); ignored", len(b64))
        return None
    try:
        png = base64.b64decode(b64, validate=True)
    except ValueError:
        logger.warning("show_cad_viewer: the screenshot is not valid base64; ignored")
        return None
    if not png.startswith(_PNG_SIGNATURE):
        logger.warning("show_cad_viewer: the screenshot is not a PNG; ignored")
        return None
    path = _new_data_path(_resolve_exec_workdir(), prefix="cad_screenshot").with_suffix(".png")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(png)
    except OSError:
        logger.warning("show_cad_viewer: could not save the screenshot", exc_info=True)
        return None
    return path


@dataclass
class _ViewerAiJob:
    """ビューアの AI が動かしている run_script_background。"""

    task: asyncio.Task
    args: Any
    # 始めた指示（"位置:文"）と、その範囲（_state._GUARD_SCOPE。ジョブの owner）。
    request: str
    scope: str


@dataclass
class _SaveTarget:
    """ビューアの「保存」ボタンの保存先（ビューアを出している間だけ _SAVE_TARGETS に置く）。"""

    data: dict
    out_dir: Path
    thread_id: str
    # 開いたときのビューア用データの JSON（「縫合」のサブプロセスが読む。穴・外周は色・表示の変更によらない）。
    data_path: Path | None = None
    # ブラウザへ送るパッケージ（ゼブラ・曲率のデータを後から作ったときに書き直す。surface_analysis_viewer_data）。
    package_path: Path | None = None
    saved: Path | None = None
    saved_token: str = ""
    # 書き出したファイル（モデル・形式・位置合わせの組 → (パス, @N)）。同じ組は同じファイルを上書きする。
    exports: dict[str, tuple[Path, str]] = field(default_factory=dict)
    # 最後に保存したときの書き出しの注意書き（確定したときに LLM にも伝える）。
    notes: list[str] = field(default_factory=list)
    # ビューアの「スクリーンショット」で保存した画面（(@N, メモ) の並び。確定・閉じたときに LLM へ伝える）。
    screenshots: list[tuple[str, str]] = field(default_factory=list)
    # そのスクリーンショットの @N → 保存先（ビューアの AI が撮ったものを次の手番に画像として見せるため）。
    screenshot_paths: dict[str, Path] = field(default_factory=dict)
    # ビューアの AI の接続先が画像付きの呼び出しを受け付けなかった（以後はこのビューアで画像を添えない）。
    ai_images_rejected: bool = False
    # 開くときに後回しにした穴・外周・ローカル座標系を求めているタスク（_complete_topology）。
    topology_task: asyncio.Task | None = None
    # ビューアの AI のやり取りの要約（context_compaction）。(要約したやり取りの件数, 要約)。ブラウザは要約した先頭の
    # 件数（log_base）を覚え、次からはその後ろだけを送ってくるので、ここで要約を先頭に付けて LLM へ渡す。
    ai_summary: tuple[int, str] | None = None
    # analyze_image で読み込んだ画像（(説明, data URL) の並び）。ツールは 1 周で実行して結果をブラウザへ返すので、
    # 画像は次の周回に添える。
    ai_pending_images: list[tuple[str, str]] = field(default_factory=list)
    # 重複呼び出しのガードの記録の範囲（(今の指示の位置と文, 範囲の名前)）。サブエージェントの 1 回の実行と同じく、1 つの指示の間だけ効かせる。
    ai_guard: tuple[str, str] | None = None
    # 前の手番のやり取りの件数（要約した分を含む）。減ったら「会話を消す」をしたので、ガードの記録も消す。
    ai_log_total: int = 0
    # ビューアの AI の直前の呼び出しのトークン数（usage_metadata。圧縮するかを決める）。
    ai_last_usage: dict | None = None
    # 会話の記録（viewer_ai_log）へ最後に残した指示（"位置:文"）。同じ指示の続きの手番では指示を残し直さない。
    ai_logged_request: str = ""
    # メインの AI が任せた指示（viewer_ai_instruction）。会話の記録で、利用者の指示と区別する。
    delegated: str = ""
    # ビューアの AI が動かしている長いスクリプト（run_script_background）。終わるまで何周かに分けて待つ。
    ai_job: _ViewerAiJob | None = None
    # 開いたときの位置合わせ（比較モデルを新しい ① にも合わせ直すか）。
    align: str = "none"
    # 前に出していたモデルのビューア用データ（古い順。「前のモデル」で戻る先）。
    previous: tuple[str, ...] = ()
    # 次に開くよう読み込んだモデル（_prepare_open_model・open_previous_model）。
    prepared: _PreparedModel | None = None
    # 書き出しの最中に持つ（同じビューアの保存を 1 つずつにし、確定したときに書き出しの終わりを待つため）。
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


# ビューアに渡した save_id → 保存先。ブラウザから来る save_id はこれに無ければ受け付けない。
_SAVE_TARGETS: dict[str, _SaveTarget] = {}


@dataclass(frozen=True)
class ViewerPackage:
    """ブラウザへ送るビューア用データのパッケージ（src/cad/viewer_package.py）。ビューアを出している間だけ置く。"""

    path: Path
    thread_id: str


# ビューアに渡した data_id → パッケージ。app.py の GET /locohane/cad/data/{id} が viewer_package で引く。
# ビューア用データは props に入れない（曲面の多い STL では数百 MB になり、1 通のメッセージ・1 本の文字列として
# ブラウザへ送ると、ブラウザが扱える文字列の長さを超える。会話の保存・ほかの画面への中継でも重い）。
_VIEWER_PACKAGES: dict[str, ViewerPackage] = {}


def viewer_package(data_id: str) -> ViewerPackage | None:
    """ビューアを出している data_id のパッケージ（無ければ None）。"""
    return _VIEWER_PACKAGES.get(data_id)


def _model_path(target: _SaveTarget, suffix: str, source: dict | None = None, label: str = "edited") -> Path:
    src = source if source is not None else (target.data.get("source") or {})
    stem = Path(src["path"]).stem if src.get("path") else "cadquery"
    # 同じ秒に別のビューアが同じモデルを保存しても上書きし合わないよう、短い乱数を付ける。
    return target.out_dir / f"{stem}_{label}_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}{suffix}"


def _initial_hidden(data: dict) -> set[int]:
    """ビューアを開いたときに隠れている部品（CadViewerBar.tsx の initialHiddenParts と同じ）。"""
    view = data.get("viewState") if isinstance(data.get("viewState"), dict) else {}
    if view.get("hiddenParts") is not None and isinstance(view["hiddenParts"], list):
        # LLM が書いたり手で編集したりした JSON で数ではない項目があっても、例外にしない（壊れた項目は捨てる）
        out: set[int] = set()
        for p in view["hiddenParts"]:
            try:
                out.add(int(p))
            except (TypeError, ValueError):
                continue
        return out
    # 部品の id は parts の並び順と同じ（export_mesh._part_info）。手で書いた JSON で id が無い・数でなくても
    # 例外にしない（並び順で補う）。
    out = set()
    for i, p in enumerate(data.get("parts") or []):
        if not isinstance(p, dict):
            continue
        layer = p.get("layer") or {}
        if isinstance(layer, dict) and (layer.get("off") or layer.get("frozen")):
            out.add(_part_id(p, i))
    return out


def _part_id(part: dict, index: int) -> int:
    """部品の id（無い・数でなければ並び順）。"""
    pid = part.get("id")
    return pid if isinstance(pid, int) and not isinstance(pid, bool) else index


def _view_edits(data: dict, payload: dict[str, Any], colors: list[dict[str, Any]]) -> tuple[dict, bool]:
    """ブラウザから来た色・隠した部品・種類ごとの表示を適用したビューア用データと、開いたときから変わったか。"""
    parts = data.get("parts") or []
    hidden = payload.get("hidden_parts")
    hidden_parts = [p for p in (hidden if isinstance(hidden, list) else []) if isinstance(p, int) and not isinstance(p, bool) and 0 <= p < len(parts)]
    vis = payload.get("visible")
    visible = {k: bool(vis[k]) for k in ("face", "edge", "vertex") if isinstance(vis, dict) and isinstance(vis.get(k), bool)}
    # LLM が書いた・手で編集した JSON で viewState・visible が辞書でなくても例外にしない（_initial_hidden と同じ）。
    view_state = data.get("viewState") if isinstance(data.get("viewState"), dict) else {}
    saved_visible = view_state.get("visible") if isinstance(view_state.get("visible"), dict) else {}
    before_visible = {"face": True, "edge": True, "vertex": True, **saved_visible}
    changed = bool(colors) or set(hidden_parts) != _initial_hidden(data) or any(before_visible.get(k) != v for k, v in visible.items())
    # ビューアで比較モデルの位置を合わせ直した（data["comparisons"] は _store_alignment で書き換えてある）。
    changed = changed or bool(payload.get("_alignment_changed"))
    attrs = _valid_attributes(data, payload.get("attributes"))
    # ビューアで「縫合」をした（data の穴・外周・面のまとまりは sew_viewer_data が求め直してある）。
    changed = changed or bool(attrs) or payload.get("sewn") is True
    # ビューアで面の表裏を反転した（data の三角形・法線は normals_viewer_data が反転してある）。
    changed = changed or payload.get("normals_changed") is True
    edited = apply_view_edits(
        data,
        face_colors={c["id"]: c["to"] for c in colors if c["kind"] == "face"},
        part_colors={c["id"]: c["to"] for c in colors if c["kind"] == "part"},
        hidden_parts=hidden_parts,
        visible=visible,
        color_changes=colors,
        saved_at=time.strftime("%Y-%m-%dT%H:%M:%S"),
        history=_valid_history(data, payload.get("history")),
    )
    if attrs:
        # 製品の属性を置き換え、その製品の部品の情報にも写す（保存・開き直しで編集後の属性になる）。
        edited["edits"]["attribute_changes"] = _attribute_changes(data, attrs)
        for prod in (edited.get("step") or {}).get("products") or []:
            if prod.get("name") in attrs:
                prod["attributes"] = attrs[prod["name"]]
        for part in edited.get("parts") or []:
            if part.get("product") in attrs:
                part["attributes"] = attrs[part["product"]]
    return edited, changed


def _auto_save_view(data: dict, res: dict[str, Any], colors: list[dict[str, Any]]) -> str:
    """確定・閉じたときに、色・表示を変えていれば変更を反映したビューア用データを `_tmp_` に書き、@N を返す。"""
    edited, changed = _view_edits(data, res, colors)
    if not changed:
        return ""
    path = _new_data_path(_resolve_exec_workdir(), prefix="cad_view_edited")
    try:
        _write_atomic(edited, path)
    except OSError:
        logger.warning("show_cad_viewer: could not save the edited viewer data to %s", path, exc_info=True)
        return ""
    return _register_file(path, "3D viewer data with the user's edits (show_cad_viewer)")


# 縫合トレランスの上限（モデルの対角線の長さに対する割合。これより大きいと形全体がつながってしまう）。
_SEW_MAX_RATIO = 0.1


# 開くときに後回しにして、後から足すビューア用データのキー（src/cad/run_cad.py の _topology の complete）。
_DEFERRED_TOPOLOGY_KEYS = (*TOPOLOGY_KEYS, "localAxes", "topologyError")
# CAD の面がこの数以上なら、穴・外周・面のまとまり・ローカル座標系を、ビューアを開いた後に求める（少なければ 1 秒もかからない）。
_DEFER_TOPOLOGY_FACES = 2000


async def _complete_topology(data: dict, data_path: Path) -> None:
    """開くときに後回しにした（data["topologyDeferred"]）穴・外周・面のまとまり・ローカル座標系を求めて data に足す。

    変換したばかりのデータなら、そろったビューア用データで data_path とキャッシュも置き換える（次に開くときは求め直さない）。
    求まらなくても形は使えるので例外は出さず、data["topologyError"] に残す。
    """
    flag = data.get("topologyDeferred")
    if not flag:
        return
    cache_key = flag.get("cache_key") if isinstance(flag, dict) else None
    workdir = _resolve_exec_workdir()
    out = _new_data_path(workdir, prefix="cad_topology")
    complete = _new_data_path(workdir, prefix="cad_complete")
    options = {k: v for k, v in _options().items() if k.startswith(("hole_", "sew_", "local_axis_"))}
    topo: dict[str, Any] = {}
    started = time.monotonic()
    try:
        cmd = [_state._SCRIPT_PYTHON, str(_RUN_CAD), "--topology", str(data_path), "--out", str(out)]
        failed = await _run([*cmd, "--options", json.dumps({**options, "complete": str(complete)})], workdir)
        if failed:
            logger.warning("show_cad_viewer: could not find the holes after opening: %s", failed)
            topo = {"topologyError": failed.split("[stderr]\n", 1)[-1].split("\n[stdout]", 1)[0].strip().removeprefix("Error: ")}
        else:
            topo = await asyncio.to_thread(lambda: json.loads(out.read_text(encoding="utf-8")))
            if isinstance(flag, dict):
                await asyncio.to_thread(os.replace, complete, data_path)
                if cache_key:
                    cache_dir, cache_bytes = _cache_settings()
                    await asyncio.to_thread(viewer_cache.store, cache_dir, cache_key, data_path, cache_bytes)
    except (OSError, ValueError) as e:
        logger.warning("show_cad_viewer: could not find the holes after opening", exc_info=True)
        topo = topo or {"topologyError": str(e)}
    finally:
        for tmp in (out, complete):
            # 止めたばかりのサブプロセスがまだ開いていると、Windows では消せない（取り消しを別の例外に変えない）。
            with contextlib.suppress(OSError):
                tmp.unlink(missing_ok=True)
    # 求めている間にゼブラ・曲率のデータ（穴・外周も入っている）で置き換わっていれば、そちらを使う。
    if data.pop("topologyDeferred", None):
        data.update({k: topo[k] for k in _DEFERRED_TOPOLOGY_KEYS if k in topo})
        data.setdefault("stats", {}).update(topo.get("stats") or {})
    logger.info("show_cad_viewer: found the holes and outer boundaries after opening in %.1f s", time.monotonic() - started)


async def deferred_topology_viewer_data(payload: dict[str, Any]) -> dict[str, Any]:
    """ビューアが開いた直後に呼ぶ（app.py の action_callback "cad_viewer_topology"）。後回しにした穴・外周・面のまとまり・
    ローカル座標系が求まるのを待って返す。待っている間もビューアの操作・保存はできる（target.lock は取らない）。

    Returns:
        {"ok": True, "holeList", "holes", "outerList", "outers", "faceComponents", "faceAdjacency", "localAxes", "topologyError", "stats"}
        （無い項目は入れない）か {"ok": False, "error"}。
    """
    target = _SAVE_TARGETS.get(str(payload.get("save_id") or ""))
    if target is None:
        return {"ok": False, "error": "This viewer is no longer waiting for an answer."}
    if (cl.user_session.get("thread_id") or "_no_session") != target.thread_id:
        return {"ok": False, "error": "This viewer belongs to another conversation."}
    if target.topology_task is not None:
        # 閉じて取り消されたときも、この呼び出しは例外にしない。
        await asyncio.wait([target.topology_task])
    data = target.data
    if data.get("topologyDeferred"):
        return {"ok": False, "error": "The viewer was closed before the holes were found."}
    stats = {k: v for k, v in (data.get("stats") or {}).items() if k in ("holes", "outers")}
    return {"ok": True, **{k: data[k] for k in _DEFERRED_TOPOLOGY_KEYS if k in data}, "stats": stats}


async def _settle_topology(task: asyncio.Task | None, wait: bool) -> None:
    """ビューアが閉じた後: 結果を使うなら（wait）終わるのを待ち、使わなければサブプロセスごと止める。"""
    if task is None:
        return
    if not wait and not task.done():
        task.cancel()
    try:
        await asyncio.wait([task])
    except asyncio.CancelledError:
        # asyncio.wait は取り消されても task を止めない。待つ間に停止されたら、サブプロセスも残さない。
        task.cancel()
        raise
    if not task.cancelled() and task.exception() is not None:
        logger.warning("show_cad_viewer: finding the holes after opening failed", exc_info=task.exception())


async def sew_viewer_data(payload: dict[str, Any]) -> dict[str, Any]:
    """ビューアの「縫合」（app.py の action_callback "cad_viewer_sew"）。

    payload の tolerance（縫合トレランス。0 で縫合をやめる）で、ビューア用データの穴・外周・面のまとまりを
    サブプロセス（src/cad/run_cad.py --topology）で求め直し、ビューアを出している間のデータ（target.data）を
    書き換える。穴・外周の ID は変わる。形のファイルは変えない。

    Returns:
        {"ok": True, "holeList", "holes", "outerList", "outers", "faceComponents", "faceAdjacency", "stats"} か {"ok": False, "error"}。
    """
    save_id = str(payload.get("save_id") or "")
    target = _SAVE_TARGETS.get(save_id)
    if target is None:
        return {"ok": False, "error": "This viewer is no longer waiting for an answer."}
    if (cl.user_session.get("thread_id") or "_no_session") != target.thread_id:
        return {"ok": False, "error": "This viewer belongs to another conversation."}
    raw = payload.get("tolerance")
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(raw) or raw < 0:
        return {"ok": False, "error": "The sewing tolerance must be 0 or a positive number."}
    diag = float(math.hypot(*((target.data.get("bbox") or {}).get("size") or [0.0, 0.0, 0.0])))
    if diag > 0 and raw > diag * _SEW_MAX_RATIO:
        return {"ok": False, "error": f"The sewing tolerance is too large for this model (at most {diag * _SEW_MAX_RATIO:.4g})."}
    hole_tol = float(_setting("cad_viewer_hole_topology_tolerance", 0.1))
    if hole_tol <= 0:
        return {"ok": False, "error": "Holes are not searched ([cad_viewer] hole_topology_tolerance is 0 or less)."}
    if target.data_path is None or not Path(target.data_path).is_file():
        return {"ok": False, "error": "The viewer data is no longer available."}
    if target.data.get("topologyDeferred"):
        return {"ok": False, "error": "The holes and outer boundaries are still being found. Try again when it finishes."}
    if target.lock.locked():
        return {"ok": False, "error": "The model is being saved or sewn. Wait until it finishes."}
    async with target.lock:
        workdir = _resolve_exec_workdir()
        out = _new_data_path(workdir, prefix="cad_topology")
        try:
            cmd = [
                _state._SCRIPT_PYTHON,
                str(_RUN_CAD),
                "--topology",
                str(target.data_path),
                "--out",
                str(out),
                "--options",
                json.dumps({"hole_tolerance": hole_tol, "sew_tolerance": float(raw)}),
            ]
            failed = await _run(cmd, workdir)
            if failed:
                logger.warning("show_cad_viewer: could not sew the faces: %s", failed)
                reason = failed.split("[stderr]\n", 1)[-1].split("\n[stdout]", 1)[0].strip()
                return {"ok": False, "error": reason.removeprefix("Error: ")}
            topo = await asyncio.to_thread(lambda: json.loads(out.read_text(encoding="utf-8")))
        except (OSError, ValueError) as e:
            logger.warning("show_cad_viewer: could not sew the faces", exc_info=True)
            return {"ok": False, "error": str(e)}
        finally:
            out.unlink(missing_ok=True)
        data = target.data
        for key in TOPOLOGY_KEYS:
            data.pop(key, None)
        stats = data.setdefault("stats", {})
        stats.pop("holes", None)
        stats.pop("outers", None)
        for key in TOPOLOGY_KEYS:
            if key in topo:
                data[key] = topo[key]
        stats.update(topo.get("stats") or {})
    return {"ok": True, **{k: topo[k] for k in TOPOLOGY_KEYS if k in topo}, "stats": topo.get("stats") or {}}


# ゼブラ・曲率のデータを後から作ったとき、ID が開いたときのデータと同じか確かめる要素の数。
_ID_COUNT_KEYS = ("faces", "edges", "vertices", "parts")


async def surface_analysis_viewer_data(payload: dict[str, Any]) -> dict[str, Any]:
    """ビューアでゼブラ・曲率を初めて選んだとき（app.py の action_callback "cad_viewer_analysis"）。

    開くときに後回しにした（data["analysisDeferred"]。_defer_analysis）CAD のゼブラ・曲率のデータを作る。元の CAD ファイルを
    ゼブラ用の細かさで三角形に分け直し、頂点ごとの法線・主曲率を足したビューア用データを作り（[cad_viewer] cache_dir のキャッシュに
    残るので、次からはすぐ）、ビューアを出している間のデータ（target.data。確定・自動保存・縫合が使う）をそれに置き換え、
    ブラウザへのパッケージも書き直す（ブラウザは同じ data_id で取り直す）。

    面・エッジ・頂点・部品の ID は三角形の細かさによらず同じなので、選択・色・非表示・属性の変更はそのまま使える。
    このビューアでした変更のうちデータに入っているもの（法線の反転 edits.normal_flips・縫合トレランス）は新しいデータにも当てる。
    穴・外周は三角形から求めるので ID が変わることがある（ブラウザは縫合と同じく、選んでいた穴・外周を外す）。

    Returns:
        {"ok": True, "reloaded": 置き換えたか}（もうデータがあれば reloaded は False）か {"ok": False, "error"}。
    """
    from ..cad.normals import flip_viewer_faces, normal_flips

    save_id = str(payload.get("save_id") or "")
    target = _SAVE_TARGETS.get(save_id)
    if target is None:
        return {"ok": False, "error": "This viewer is no longer waiting for an answer."}
    if (cl.user_session.get("thread_id") or "_no_session") != target.thread_id:
        return {"ok": False, "error": "This viewer belongs to another conversation."}
    if not target.data.get("analysisDeferred"):
        return {"ok": True, "reloaded": False}
    if target.package_path is None:
        return {"ok": False, "error": "The viewer data is no longer available."}
    if target.lock.locked():
        return {"ok": False, "error": "The model is being saved or sewn. Wait until it finishes."}
    async with target.lock:
        data = target.data
        if not data.get("analysisDeferred"):
            return {"ok": True, "reloaded": False}
        src = (data.get("source") or {}).get("path")
        if not isinstance(src, str) or not src:
            return {"ok": False, "error": "The model file is not known, so the zebra and curvature data cannot be made."}
        sew = float((data.get("holes") or {}).get("sewTolerance") or 0.0)
        started = time.monotonic()
        made = await _viewer_data_from_file(src, overrides={"surface_analysis": True, "sew_tolerance": sew})
        if isinstance(made, str):
            logger.warning("show_cad_viewer: could not make the zebra and curvature data: %s", made)
            reason = made.split("[stderr]\n", 1)[-1].split("\n[stdout]", 1)[0].strip()
            return {"ok": False, "error": reason.removeprefix("Error: ")}
        fine, fine_path, _notes = made
        old_stats, new_stats = data.get("stats") or {}, fine.get("stats") or {}
        changed = [k for k in _ID_COUNT_KEYS if old_stats.get(k) != new_stats.get(k)]
        if changed:
            # 開いた後でファイルが書き換わった等。ID が合わないデータで置き換えると、選択・色が別の要素を指してしまう。
            return {"ok": False, "error": f"The model file has changed since the viewer opened ({', '.join(changed)} differ). Open it again."}
        if not fine.get("analysis"):
            return {"ok": False, "error": "The model is too large for the zebra and curvature data ([cad_viewer] max_triangles)."}
        flips = sorted(normal_flips(data))
        edits = data.get("edits") if isinstance(data.get("edits"), dict) else None
        compress = bool(_setting("cad_viewer_package_compression", True))
        package_path = target.package_path

        def replace() -> None:
            if flips:
                flip_viewer_faces(fine, flips)
            if edits:
                fine["edits"] = {**edits, **(fine.get("edits") or {})}
            tmp = package_path.with_name(f".tmp_{uuid.uuid4().hex}{package_path.suffix}")
            try:
                write_package(fine, tmp, compress=compress)
                os.replace(tmp, package_path)
            except BaseException:
                tmp.unlink(missing_ok=True)
                raise
            # 確定・自動保存・縫合は target.data を、確定の後の処理は同じ dict を見るので、中身を入れ替える。
            data.clear()
            data.update(fine)

        try:
            await asyncio.to_thread(replace)
        except (OSError, ValueError) as e:
            logger.warning("show_cad_viewer: could not prepare the zebra and curvature data for the viewer", exc_info=True)
            return {"ok": False, "error": f"could not prepare the 3D data for the viewer ({type(e).__name__}: {e})"}
        target.data_path = fine_path
    logger.info(
        "show_cad_viewer: made the zebra and curvature data (%s triangles) in %.1f s",
        new_stats.get("triangles"),
        time.monotonic() - started,
    )
    return {"ok": True, "reloaded": True}


def _normals_models(data: dict) -> list[tuple[int, dict]]:
    """法線を変えられるモデル（(番号, ビューア用データ)。0 = ①、1〜3 = ② ③ ④。読めなかった・面の無いモデルは除く）。"""
    out = [(0, data)] + [(i + 1, c) for i, c in enumerate(_comparison_entries(data))]
    return [(k, d) for k, d in out if (d.get("mesh") or {}).get("indices") and (d.get("mesh") or {}).get("faceRanges") and not d.get("error")]


async def normals_viewer_data(payload: dict[str, Any]) -> dict[str, Any]:
    """ビューアの「法線を反転」「法線をそろえる」（app.py の action_callback "cad_viewer_normals"。src/cad/normals.py）。

    ビューアを出している間のデータ（target.data。比較モデルは data["comparisons"] の要素）の面の表裏を、データ（モデル）
    単位で変える（三角形の回り方・頂点の法線・主曲率・面の法線。edits.normal_flips に残し、「保存」で書き出すファイルにも
    反映する）。payload の op が "flip" なら models（0 = ①、1〜3 = ② ③ ④。ビューアでクリックして選んだデータ）の面を
    すべて反転し、"unify" なら読めたモデルすべてで、隣り合う面と表裏がそろうように反転する面を求めて反転する（閉じた形は
    外向き、開いた形は面積の多い側に合わせる）。tolerance は境目の隙間をつなぐ縫合トレランス（省くとビューアの縫合の値、
    無ければトポロジートレランスだけ。① の値を ②③④ にも使う）。

    Returns:
        {"ok": True, "results": [{"model": 番号, "flipped": [反転した面の ID], "normal_flips": [元のファイルに対して
        反転している面]}], "count": 反転した面の数} か {"ok": False, "error"}。
    """
    from ..cad.normals import flip_viewer_faces, normal_flips, unify_flips

    save_id = str(payload.get("save_id") or "")
    target = _SAVE_TARGETS.get(save_id)
    if target is None:
        return {"ok": False, "error": "This viewer is no longer waiting for an answer."}
    if (cl.user_session.get("thread_id") or "_no_session") != target.thread_id:
        return {"ok": False, "error": "This viewer belongs to another conversation."}
    op = payload.get("op")
    if op not in ("flip", "unify"):
        return {"ok": False, "error": "op must be flip or unify."}
    data = target.data
    available = _normals_models(data)
    if not available:
        return {"ok": False, "error": "The model has no faces."}
    if op == "flip":
        raw_models = payload.get("models")
        wanted = {int(m) for m in raw_models if isinstance(m, int) and not isinstance(m, bool)} if isinstance(raw_models, list) else set()
        models = [(k, d) for k, d in available if k in wanted]
        if not models:
            return {"ok": False, "error": "Click the model (①〜④) to reverse."}
    else:
        models = available
    raw = payload.get("tolerance")
    sew = float(raw) if isinstance(raw, (int, float)) and not isinstance(raw, bool) and math.isfinite(raw) and raw > 0 else 0.0
    sew = sew or float((data.get("holes") or {}).get("sewTolerance") or 0.0)
    hole_tol = float(_setting("cad_viewer_hole_topology_tolerance", 0.1))
    if target.lock.locked():
        return {"ok": False, "error": "The model is being saved. Wait until it finishes."}
    align_state = _ALIGN_STATES.get(save_id)
    async with target.lock:
        if align_state is not None and align_state.lock.locked():
            return {"ok": False, "error": "The models are being aligned. Wait until it finishes."}

        def run() -> list[tuple[int, list[int]]]:
            out: list[tuple[int, list[int]]] = []
            for k, model_data in models:
                n_faces = len((model_data.get("mesh") or {}).get("faceRanges") or [])
                ids = list(range(n_faces)) if op == "flip" else unify_flips(model_data, (), hole_tol, sew)
                flipped = flip_viewer_faces(model_data, ids)
                out.append((k, flipped))
                if not flipped or align_state is None:
                    continue
                if k == 0:
                    # ① の表面の索引は法線を持つので作り直させる（偏差・曲率の「① との差」は次に求めるときに新しい向きで）。
                    with align_state.build_lock:
                        align_state.base_index = None
                        align_state.base_target = None
                        align_state.base_faces_index = None
                    for cmp in align_state.models:
                        _drop_curvature_reference(cmp)
                else:
                    # 比較モデルの三角形・表面の索引（向きで ① の面を選ぶ位置合わせに使う）を作り直させる。
                    cmp = align_state.model(k - 1)
                    if cmp is not None:
                        with align_state.build_lock:
                            cmp.target = None
                            cmp.surface = None
                        _drop_curvature_reference(cmp)
            return out

        try:
            done = await asyncio.to_thread(run)
        except Exception as e:  # noqa: BLE001 - 失敗はビューアに出す
            logger.warning("show_cad_viewer: could not change the normals", exc_info=True)
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}
    by_model = dict(models)
    results = [{"model": k, "flipped": flipped, "normal_flips": sorted(normal_flips(by_model[k]))} for k, flipped in done]
    count = sum(len(r["flipped"]) for r in results)
    logger.info("show_cad_viewer: %s normals of %d face(s) in model(s) %s", op, count, [k for k, _ in done])
    return {"ok": True, "results": results, "count": count}


# ビューアの「スクリーンショット」で受け取る画面の画像の大きさの上限（画面の大きさのまま撮るので大きめ）。
_SCREENSHOT_SAVE_MAX_BYTES = 40 * 1024 * 1024
# 1 つのビューアで撮れるスクリーンショットの数の上限。
_SCREENSHOT_MAX_COUNT = 200


def _png_from_data_url(raw: Any, max_bytes: int) -> bytes | None:
    """PNG の data URL のバイト列（形がおかしい・大きすぎるときは None）。"""
    if not isinstance(raw, str) or not raw.startswith(_PNG_DATA_URL_PREFIX):
        return None
    b64 = raw[len(_PNG_DATA_URL_PREFIX) :]
    if len(b64) > max_bytes * 4 // 3 + 4:
        return None
    try:
        png = base64.b64decode(b64, validate=True)
    except ValueError:
        return None
    return png if png.startswith(_PNG_SIGNATURE) else None


async def save_viewer_screenshot(payload: dict[str, Any]) -> dict[str, Any]:
    """ビューアの「スクリーンショット」（app.py の action_callback "cad_viewer_screenshot"）。

    payload の image（今の画面の PNG の data URL）を作業フォルダ（書き込めなければこのスレッドの `_tmp_` フォルダ）の
    `<元のファイル名>_screenshot_<日時>.png` に保存して @N に登録し、チャットにダウンロードボタンを出す。label は任意の
    メモ（ビューアの AI が撮ったときは何を撮ったか）。撮ったものは確定・閉じたときにツールの戻り値で LLM へ伝える
    （レポート・説明の画像に使えるように）。ビューアは閉じない。

    Returns:
        {"ok": True, "path", "token", "count"} か {"ok": False, "error"}。
    """
    save_id = str(payload.get("save_id") or "")
    target = _SAVE_TARGETS.get(save_id)
    if target is None:
        return {"ok": False, "error": "This viewer is no longer waiting for an answer."}
    if (cl.user_session.get("thread_id") or "_no_session") != target.thread_id:
        return {"ok": False, "error": "This viewer belongs to another conversation."}
    if len(target.screenshots) >= _SCREENSHOT_MAX_COUNT:
        return {"ok": False, "error": f"At most {_SCREENSHOT_MAX_COUNT} screenshots can be taken in one viewer."}
    png = _png_from_data_url(payload.get("image"), _SCREENSHOT_SAVE_MAX_BYTES)
    if png is None:
        return {"ok": False, "error": "The screenshot is not a PNG image or is too large."}
    raw_label = payload.get("label")
    label = " ".join(raw_label.split())[:200] if isinstance(raw_label, str) else ""
    out = _model_path(target, ".png", label="screenshot")
    try:
        await asyncio.to_thread(out.parent.mkdir, parents=True, exist_ok=True)
        await asyncio.to_thread(out.write_bytes, png)
    except OSError as e:
        logger.warning("show_cad_viewer: could not save the screenshot to %s", out, exc_info=True)
        return {"ok": False, "error": str(e)}
    token = next(
        iter(_register_path_memory([str(out)], description="3D viewer screenshot (show_cad_viewer)", thread_id=target.thread_id)),
        str(out),
    )
    target.screenshots.append((token, label))
    target.screenshot_paths[token] = out
    logger.info("show_cad_viewer: saved a screenshot to %s", out)
    await _offer_download(out)
    return {"ok": True, "path": str(out), "token": token, "count": len(target.screenshots)}


async def save_viewer_edits(payload: dict[str, Any]) -> dict[str, Any]:
    """ビューアの「保存」ボタン（app.py の action_callback "cad_viewer_save"）。

    変えた色・隠した部品を反映した 3D モデルを CAD ファイルに書き出し（src/cad/export_model.py）、@N に登録してチャットに
    ダウンロードボタンを出す。payload の format（"step" / "iges" / "stl" / "dxf"。省くと元の形式で決まる既定）で形式を、
    model（0 = ①、1〜3 = ②③④）で書き出すモデルを選ぶ。②③④ は aligned（既定 true）なら ① に位置合わせした位置で書く
    （色・隠した部品の変更は ① だけ）。同じビューアで同じ組を何度保存しても同じファイルを上書きする。ビューアは閉じない。

    Returns:
        {"ok": True, "path", "token", "color_changes", "notes"} か {"ok": False, "error"}。
    """
    save_id = str(payload.get("save_id") or "")
    target = _SAVE_TARGETS.get(save_id)
    if target is None:
        return {"ok": False, "error": "This viewer is no longer waiting for an answer."}
    if (cl.user_session.get("thread_id") or "_no_session") != target.thread_id:
        return {"ok": False, "error": "This viewer belongs to another conversation."}
    if target.lock.locked():
        return {"ok": False, "error": "The model is still being saved. Wait until it finishes."}
    async with target.lock:
        return await _save_locked(target, payload)


async def viewer_views(payload: dict[str, Any]) -> dict[str, Any]:
    """ゼブラの「保存した設定」の一覧・保存・削除（app.py の action_callback "cad_viewer_views"。src/cad/saved_views.py）。

    設定は会話のユーザーごとのファイルに置く（ビューアの要素は会話の履歴に残らないため）。

    Args:
        payload: op（"list" / "save" / "delete"）と、save では name・view・model、delete では name。

    Returns:
        {"ok": True, "views": [{name, model, updated, view}, ...]} か {"ok": False, "error"}。
    """
    from .. import skill_drafts
    from ..cad import saved_views

    views_dir = _setting("cad_viewer_views_dir", None)
    if views_dir is None:
        return {"ok": False, "error": "The folder for saved settings is not set ([cad_viewer] views_dir)."}
    owner = skill_drafts.current_draft_user() or skill_drafts.draft_owner_name(None)
    op = str(payload.get("op") or "list")
    try:
        if op == "save":
            views = await asyncio.to_thread(
                saved_views.save_view, Path(views_dir), owner, payload.get("name"), payload.get("view"), payload.get("model")
            )
        elif op == "delete":
            views = await asyncio.to_thread(saved_views.delete_view, Path(views_dir), owner, payload.get("name"))
        elif op == "list":
            views = await asyncio.to_thread(saved_views.list_views, Path(views_dir), owner)
        else:
            return {"ok": False, "error": f"unknown op: {op}"}
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    except OSError as e:
        logger.warning("show_cad_viewer: could not access the saved settings in %s", views_dir, exc_info=True)
        return {"ok": False, "error": str(e)}
    return {"ok": True, "views": views}


_AI_IMAGES_REJECTED_NOTE = (
    "(Your screenshots cannot be shown to you as images with this model. Judge the view from the results and the "
    "viewer context instead.)"
)


def _ai_screenshot_long_side() -> int:
    """ビューアの AI が撮ったスクリーンショットを見せるときの長辺（[cad_viewer] ai_screenshot_long_side_pixels。0 以下で見せない）。"""
    return max(0, int(_setting("cad_viewer_ai_screenshot_long_side_pixels", 768) or 0))


async def _viewer_ai_images(target: _SaveTarget, log: list[dict[str, str]]) -> tuple[list[tuple[str, str]], str]:
    """ビューアの AI が直前の手で撮ったスクリーンショットを、次の手番に見せる画像（(説明, data URL) の並び）にする。

    Returns:
        (画像の並び, 画像を見せられないときに添える一文)。撮っていなければ ([], "")。
    """
    from ..cad import viewer_ai

    # 前の周回で analyze_image が読み込んだ画像（その結果の行が、今の手番の直前にあるときだけ。停止して別の指示に
    # なったら添えない）。
    pending, target.ai_pending_images = target.ai_pending_images, []
    images: list[tuple[str, str]] = pending if pending and viewer_ai.latest_results_have_tool(log, "analyze_image") else []
    if images and target.ai_images_rejected:
        images = []
    tokens = viewer_ai.latest_screenshot_tokens(log)
    if not tokens:
        return images, ""
    long_side = _ai_screenshot_long_side()
    if long_side <= 0 or target.ai_images_rejected:
        return images, "" if long_side <= 0 else _AI_IMAGES_REJECTED_NOTE
    labels = dict(target.screenshots)
    for token in tokens:
        path = target.screenshot_paths.get(token)
        if path is None:
            continue
        try:
            url = await asyncio.to_thread(to_data_url, path, max_long_side=long_side)
        except Exception:  # noqa: BLE001 - 読めない画像は見せないだけ（結果の行は残る）
            logger.warning("show_cad_viewer: could not load the screenshot %s for the viewer AI", path, exc_info=True)
            continue
        label = labels.get(token, "")
        images.append((f"Screenshot {token}" + (f" ({label})" if label else "") + " as it looks now:", url))
    return images, ""


# ビューアの AI がツールを呼んだ結果の長さの上限（1 回分）。結果はやり取りに残し、次の周回の AI が見る。
_AI_TOOL_RESULT_MAX_CHARS = 8000


# Write・Edit が計画の承認が無いときに返すエラーの頭（src/tools/file_edit_tools.py の _NOT_APPROVED）。
# ビューアは承認の後だけ開くので通常は出ないが、開いた後で承認が取り消された（lock_plan_mode 等）ときのため。
_NOT_APPROVED_PREFIX = "Error: cannot write because the plan is not approved."
_AI_WRITE_NOT_APPROVED = (
    "Error: cannot write because the plan of this conversation is not approved (Plan Mode). Do not try again. "
    "Tell the user that writing files is locked in this conversation: use handoff with the request as 'message' so the "
    "main assistant makes a plan for it, or ask the user to switch to Edit Automatically if allowed."
)


def _clip_text(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _viewer_ai_skill_roots() -> list[Path]:
    """ビューアの AI のスキルの走査ルート（前方優先）: 専用（[cad_viewer] ai_skills_dir。複数ならリストの後方を優先）・
    同梱（[paths] skills_dir）。

    メインの AI のスキル（.locohane/skills/・インスタンス専用・ドラフト）は含めない。同梱スキルは無条件ですべて使える。
    """
    dedicated = list(_setting("cad_viewer_ai_skills_dirs", None) or [])
    roots: list[Path] = []
    for raw in [*reversed(dedicated), _setting("skills_dir", None)]:
        if raw is None:
            continue
        path = Path(raw).resolve()
        if path.is_dir() and path not in roots:
            roots.append(path)
        elif not path.is_dir():
            logger.debug("show_cad_viewer: the viewer AI skills folder does not exist: %s", path)
    return roots


def _viewer_ai_skills() -> tuple[list[Path], list[Any]]:
    """ビューアの AI のスキル（(走査ルート, Discovery の結果)）。同じ名前は専用の置き場のものを使う。"""
    from ..skills import scan_skills

    roots = _viewer_ai_skill_roots()
    if not roots:
        return [], []
    # scan_skills は後ろのディレクトリを優先するので、低い優先度（同梱）から渡す。
    return roots, scan_skills(list(reversed(roots)))


def _viewer_ai_tools(skills: list[Any] | None = None) -> list[Any]:
    """ビューアの AI に持たせるツール（メインの AI と同じもの）。

    Read・Glob・Grep、[cad_viewer] ai_write_enabled なら Write・Edit（計画の承認が要るのはメインの AI と同じ。
    ツールの中で確かめる）、[cad_viewer] ai_memory_enabled なら永続メモリー（search_memory・read_memory・list_memories・
    create_memory・update_memory）、ナレッジが有効ならその検索、ビューア専用の MCP ツール（settings.json で
    "scope": "cad_viewer" のサーバー）、skills があれば read_skill（名前の選択肢をビューアの AI の
    スキルに絞った複製）・read_skill_file・run_script・run_script_background（と、コードの実行が有効なら execute_python_code）。
    スキルの置き場は呼ぶ側が _state._SKILL_SCOPE で手番の間だけ差し替える。
    """
    from .glob_tool import glob_tool
    from .grep_tool import grep_tool
    from .read_tool import read_tool

    from .analyze_image import analyze_image

    # analyze_image は呼び出しの定義（引数の説明）だけ使い、実行は _run_viewer_ai_tool が load_image で行う。
    tools_: list[Any] = [read_tool, glob_tool, grep_tool, analyze_image]
    if _setting("cad_viewer_ai_write_enabled", True):
        from .file_edit_tools import edit_tool, write_tool

        tools_ += [write_tool, edit_tool]
    if _setting("cad_viewer_ai_memory_enabled", True) and _state._MEMORY_ROOT is not None:
        # メインの AI と同じ永続メモリー（ルートは app.py の on_cad_viewer_ai が _bind_memory_root で決める）。
        from .memory_tools import create_memory, list_memories, read_memory, search_memory, update_memory

        tools_ += [search_memory, read_memory, list_memories, create_memory, update_memory]
    if _setting("vector_db_enabled", False):
        from .vector_db_tools import list_document_collections, search_document_paths, search_documents

        tools_ += [search_documents, search_document_paths, list_document_collections]
    if skills:
        from .read_skill import _skill_name_schema, read_skill
        from .read_skill_file import read_skill_file
        from .run_script import run_script

        names = tuple(dict.fromkeys(s.name for s in skills))
        from .run_script_background import run_script_background

        tools_ += [read_skill.model_copy(update={"args_schema": _skill_name_schema(names)}), read_skill_file, run_script, run_script_background]
        if _state._CODE_EXEC_ENABLED:
            from .execute_python_code import execute_python_code

            tools_.append(execute_python_code)
    # .locohane/settings.json で "scope": "cad_viewer" にした MCP サーバーのツール（CAD 連携等。src/mcp_client.py）。
    from .registry import get_cad_viewer_mcp_tools

    tools_ += get_cad_viewer_mcp_tools()
    return tools_


def _viewer_ai_chat_note(texts: list[str]) -> str:
    """ビューアを開く前のチャットの内容（viewer_ai.chat_note）。調べられないものは省く。"""
    from ..cad import viewer_ai
    from ._chat_facts import uploaded_files
    from .thread_notes import _parse_thread_notes, _thread_notes_path

    try:
        folder = _resolve_exec_workdir()
        measurements = []
        for p in sorted(folder.glob("*.json"), key=lambda p: p.stat().st_mtime):
            if p.stat().st_size > 200_000:
                continue
            try:
                m = json.loads(p.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                continue
            if isinstance(m, dict) and "dimensions" in m and "views" in m:
                measurements.append(str(p))
        notes = _thread_notes_path()
        topics = [b.topic for b in _parse_thread_notes(notes.read_text(encoding="utf-8", errors="replace"))] if notes.is_file() else []
        return viewer_ai.chat_note(texts, [str(p) for p in uploaded_files(folder)], measurements[-5:], list(dict.fromkeys(topics)), str(notes))
    except Exception:  # noqa: BLE001 - 参考の情報なので、無くてもビューアの AI は動かす
        logger.debug("show_cad_viewer: could not collect the chat for the viewer AI", exc_info=True)
        return ""


def _viewer_ai_tools_note(
    target: _SaveTarget, viewer_tools: list[Any], skills: list[Any] | None = None, chat_texts: list[str] | None = None
) -> str:
    """ツールの説明（作業ディレクトリ・見ているモデルのファイル・ナレッジのコレクション）。"""
    from ..cad import viewer_ai
    from ._workdir import _resolve_workdir

    collections = ""
    if any(tl.name == "search_documents" for tl in viewer_tools):
        from .vector_db_tools import render_document_collections_block

        collections = render_document_collections_block(_state._LLM_CONFIG)
    try:
        workdir = str(_resolve_workdir())
    except Exception:  # noqa: BLE001 - 作業ディレクトリが分からなくても検索は絶対パスでできる
        workdir = "(unknown)"
    # コードから作った形はファイルが無いので、残してある BREP を示す（形を変えるコードが読めるように）。
    source = target.data.get("source") or {}
    model_path = str(source.get("path") or source.get("brep") or "")
    from ..skills import render_skills_block

    skills_text = render_skills_block(skills) if skills else ""
    return viewer_ai.tools_note(
        [tl.name for tl in viewer_tools], workdir, model_path, collections, _state._LLM_CONFIG, skills_text, _viewer_ai_chat_note(chat_texts or [])
    )


_AI_IMAGE_UNREADABLE = (
    "Error: images cannot be shown to you with this model. Judge from the file names, the text files and the viewer instead."
)


async def _run_viewer_ai_tool(tool_obj: Any, args: Any, target: _SaveTarget) -> tuple[str, dict | None]:
    """ツールを 1 回実行した結果（文字列。失敗も "Error: ..." の文字列にする）と、見せる画像（analyze_image。無ければ None）。"""
    if tool_obj.name == "analyze_image":
        # メインの AI の analyze_image は同じ画像の 2 回目を断る（会話全体で 1 回）。ビューアの AI は周回ごとに会話を
        # 組み直し、見せた画像は次の周回の 1 回だけ添えるので、ガードを通さずに読み込む（チャットへの表示もしない）。
        if target.ai_images_rejected:
            return _AI_IMAGE_UNREADABLE, None
        from .analyze_image import load_image

        raw = args.get("relative_path") if isinstance(args, dict) else None
        if not isinstance(raw, str) or not raw.strip():
            return "Error: relative_path (the image file) is required.", None
        try:
            return await asyncio.to_thread(load_image, raw.strip())
        except Exception as e:  # noqa: BLE001 - 読めない画像は AI に伝えるだけ
            logger.info("show_cad_viewer: the viewer AI could not load the image %s: %s", raw, e)
            return f"Error: could not load the image: {type(e).__name__}: {e}", None
    try:
        out = await tool_obj.ainvoke(args if isinstance(args, dict) else {})
    except Exception as e:  # noqa: BLE001 - 引数の誤り等は AI に見せて直させる
        logger.info("show_cad_viewer: the viewer AI tool %s failed: %s", tool_obj.name, e)
        return f"Error: {type(e).__name__}: {e}", None
    text = out if isinstance(out, str) else json.dumps(out, ensure_ascii=False, default=str)
    if text.startswith(_NOT_APPROVED_PREFIX):
        # Write・Edit の「計画が承認されていない」は、サブエージェント向けの文面（委譲元へ報告する）なので言い換える。
        return _AI_WRITE_NOT_APPROVED, None
    return _clip_text(text, _AI_TOOL_RESULT_MAX_CHARS), None


# 長いスクリプトを 1 回の呼び出し（ブラウザの HTTP の 1 往復）で待つ秒数。長すぎると、ブラウザや途中のサーバーが応答待ちを
# 打ち切る。終わらなければ操作なしの手を返し、ブラウザが次の周回で続きを待つ（その間 AI は呼ばない）。
_AI_JOB_WAIT_SECONDS = 120.0


async def _wait_viewer_ai_job(target: _SaveTarget) -> str | None:
    """動いている長いスクリプトを待つ。終わったら結果（文字列）、まだなら None。"""
    job = target.ai_job
    if job is None:
        return None
    done, _ = await asyncio.wait({job.task}, timeout=_AI_JOB_WAIT_SECONDS)
    if not done:
        return None
    if target.ai_job is job:
        target.ai_job = None
    try:
        return job.task.result()[0]
    except asyncio.CancelledError:
        return "Error: the script was stopped."
    except Exception as e:  # noqa: BLE001 - 失敗は AI に見せる
        return f"Error: {type(e).__name__}: {e}"


async def _stop_viewer_ai_job(target: _SaveTarget) -> None:
    """動いている長いスクリプトを止める（利用者が止めた・別の指示を出した・ビューアを閉じた）。"""
    from ._script_job import cancel_background_script_jobs_for_thread

    job, target.ai_job = target.ai_job, None
    if job is None:
        return
    await cancel_background_script_jobs_for_thread(cl.user_session.get("thread_id") or "", owner=job.scope)
    job.task.cancel()
    await asyncio.wait({job.task})


def _found_line(name: str, args: Any, out: str) -> str:
    """やり取りに残すツールの 1 件（"tool Grep {...}: 結果"。結果は _run_viewer_ai_tool で上限に収めたもの）。"""
    arg_text = json.dumps(args if isinstance(args, dict) else {}, ensure_ascii=False)
    return f"tool {name} {_clip_text(arg_text, 300)}: {out}"


def _clear_viewer_ai_guard(scope: str) -> None:
    """重複呼び出しのガードの記録（ビューアの AI の 1 つの指示の分）を消す。"""
    for base_key in ("file_tools_call_signatures", "analyze_image_call_signatures"):
        try:
            cl.user_session.set(f"{base_key}_{scope}", None)
        except Exception:  # noqa: BLE001 - 記録の片付けに失敗しても動かす
            pass


def _viewer_ai_guard_scope(target: _SaveTarget, request: str) -> str:
    """重複呼び出しのガードの記録の範囲。サブエージェントの 1 回の実行と同じく、1 つの指示の間だけ効かせる
    （指示が変わったら前の記録を消して新しい範囲にする）。"""
    if target.ai_guard is not None and target.ai_guard[0] == request:
        return target.ai_guard[1]
    if target.ai_guard is not None:
        _clear_viewer_ai_guard(target.ai_guard[1])
    scope = f"viewer_ai_{uuid.uuid4().hex}"
    target.ai_guard = (request, scope)
    return scope



def _viewer_ai_compaction_config() -> Any:
    """ビューアの AI の圧縮に使う設定（[context_compaction.subagent] の値。ビューアの AI も単発のサブの AI なので）。

    圧縮が無効・設定が足りない（テスト用の簡易な設定）ときは None。
    """
    cfg = _state._LLM_CONFIG
    if not getattr(cfg, "context_compaction_subagent_enabled", False):
        return None
    try:
        from ..subagent import _subagent_compaction_config

        return _subagent_compaction_config(cfg)
    except Exception:  # noqa: BLE001 - 圧縮できなくても AI は動かす
        logger.warning("show_cad_viewer: could not prepare the compaction settings for the viewer AI", exc_info=True)
        return None


async def _viewer_ai_compacted(
    target: _SaveTarget, entries: list[dict[str, str]], base: int, role: str
) -> tuple[list[dict[str, str]], int]:
    """ビューアの AI のやり取りに要約（context_compaction）を当てたものと、要約した先頭の件数（log_base）。

    ブラウザは前に要約した先頭の base 件を送らないので、その分は要約を先頭に付ける。直前の呼び出しのトークン数が
    [context_compaction.subagent] の閾値を超えていたら、サブエージェントと同じく src/context_compaction.py の
    maybe_compact で古い部分を要約し直す（今の指示は原文のまま要約の先頭に付ける）。base が 0（「会話を消す」の後等）
    なら前の要約は捨てる。
    """
    from ..cad import viewer_ai

    if base <= 0:
        target.ai_summary = None
        base = 0
    elif target.ai_summary is None or target.ai_summary[0] != base:
        # サーバーを再起動した等で要約が無い。送られてきた分だけで続ける（ブラウザは base を覚えたまま）。
        logger.warning("show_cad_viewer: the viewer AI summary for the first %d entries is missing", base)
    summary = target.ai_summary[1] if target.ai_summary is not None and target.ai_summary[0] == base else ""
    current = viewer_ai.with_summary(entries, summary, 0) if summary else entries
    cfg = _viewer_ai_compaction_config()
    if cfg is None:
        return current, base
    from langchain_core.messages import AIMessage, HumanMessage

    from ..context_compaction import maybe_compact, should_compact
    from ..llm import aclose_model_client, build_model

    if not should_compact(None, target.ai_last_usage, len(current), cfg):
        return current, base
    request = next((e["text"] for e in reversed(entries) if e["role"] == "user"), "")
    if not request and target.ai_guard is not None:
        # 今の指示が前の要約に入って送られてこない（同じ指示の続き）。前の手番で覚えた指示を使う
        # （ai_guard[0] は "位置:文"）。空のまま渡すと、要約し直すたびに指示が要約の書きぶりで薄まる。
        request = target.ai_guard[0].split(":", 1)[-1]
    messages = [AIMessage(content=e["text"]) if e["role"] == "ai" else HumanMessage(content=e["text"]) for e in current]
    model = None
    try:
        model = await build_model(_state._LLM_CONFIG, role=role)
        new = await maybe_compact(
            messages,
            model,
            cfg,
            role="sub" if role == "sub" else "main",
            pinned_instruction="The user's current request in the 3D viewer: " + request if request else None,
        )
    except Exception:  # noqa: BLE001 - 要約に失敗しても AI は動かす
        logger.warning("show_cad_viewer: could not compact the viewer AI conversation", exc_info=True)
        return current, base
    finally:
        if model is not None:
            await aclose_model_client(model)
    if not new:
        return current, base
    text = new[0].content if isinstance(new[0].content, str) else str(new[0].content)
    # 要約に置き換えたのは current の先頭の (len(current) - 残した件数) 件。前の要約があれば、そのうち 1 件は前の要約。
    replaced = len(current) - (len(new) - 1)
    covered = min(len(entries), max(0, replaced - (1 if summary else 0)))
    new_base = base + covered
    target.ai_summary = (new_base, text)
    target.ai_last_usage = None
    logger.info("show_cad_viewer: compacted the viewer AI conversation (%d entries summarized)", new_base)
    return viewer_ai.with_summary(entries, text, covered), new_base


_VIEWER_AI_LOG_CHARS = 4000


async def _record_viewer_ai(thread_id: str, data: dict[str, Any]) -> None:
    """ビューアの AI とのやり取りを、設定ダッシュボードの会話の表示用に残す（src/thread_store.py の viewer_ai_log）。

    会話の保存（[data_persistence]）が無効なとき・テスト等でデータレイヤーが無いときは何もしない。
    残せなくてもビューアの操作は止めない。
    """
    try:
        from ..ui.data import get_data_layer

        layer = get_data_layer()
        add = getattr(layer, "add_viewer_ai_log", None)
        if add is None or not thread_id:
            return
        await add(thread_id, data)
    except Exception:  # noqa: BLE001 - 記録の失敗でビューアの AI を止めない
        logger.debug("show_cad_viewer: could not record the viewer AI log", exc_info=True)


async def _record_viewer_ai_step(target: "_SaveTarget", request: str, result: dict[str, Any]) -> None:
    """viewer_ai_step の 1 手番を記録する（新しい指示ならその指示も先に残す）。"""
    if request and request != target.ai_logged_request:
        target.ai_logged_request = request
        said = request.split(":", 1)[-1]
        by = {"from": "agent"} if target.delegated and said == target.delegated else {}
        await _record_viewer_ai(target.thread_id, {"kind": "user", "text": _clip_text(said, _VIEWER_AI_LOG_CHARS), **by})
    if not result.get("ok"):
        await _record_viewer_ai(target.thread_id, {"kind": "error", "text": _clip_text(str(result.get("error") or ""), _VIEWER_AI_LOG_CHARS)})
        return
    actions = result.get("actions") or []
    await _record_viewer_ai(
        target.thread_id,
        {
            "kind": "round",
            "reply": _clip_text(str(result.get("reply") or ""), _VIEWER_AI_LOG_CHARS),
            "done": bool(result.get("done")),
            "ops": [str(a.get("op")) for a in actions if isinstance(a, dict)],
            "actions": _clip_text(json.dumps(actions, ensure_ascii=False), _VIEWER_AI_LOG_CHARS),
            "tools": _clip_text(str(result.get("found") or ""), _VIEWER_AI_LOG_CHARS),
            "dropped": len(result.get("dropped") or []),
        },
    )


async def viewer_ai_step(payload: dict[str, Any]) -> dict[str, Any]:
    """右のパネルの AI に 1 手考えさせ、そのやり取りを会話の記録に残す（_viewer_ai_step_core・_record_viewer_ai_step）。"""
    result, target, request = await _viewer_ai_step_core(payload)
    if target is not None:
        await _record_viewer_ai_step(target, request, result)
    return result


async def _viewer_ai_step_core(payload: dict[str, Any]) -> tuple[dict[str, Any], "_SaveTarget | None", str]:
    """右のパネルの AI に 1 手考えさせる（app.py の action_callback "cad_viewer_ai"。src/cad/viewer_ai.py）。

    ビューアを出している間、メインの AI はこのツールの答えを待って止まっているので、ここで LLM を単発で呼ぶ
    （[cad_viewer] ai_model_role の接続先）。ループはブラウザが回す（操作を当てた結果を log に足して、また呼ぶ）。
    1 手は LLM 1 回。ツール（Read・スキル等）を呼んだら、ここで実行して結果を found で返し、done を false にする
    （ブラウザが結果をやり取りに足して次の周回を頼む）。サブエージェントの ReAct ループの 1 周と同じで、回数の上限は
    周回の上限（[cad_viewer] max_iterations）だけ。やり取りの長さはサブエージェントと同じ圧縮（[context_compaction.subagent]）で収める。

    Args:
        payload: save_id、log（[{role: user|ai|result, text}]。要約した先頭の log_base 件を除いたもの）、
            log_base（要約した先頭の件数）、context（ブラウザが作ったモデルの概要と今の状態）。

    Returns:
        (結果, 記録する target, 今の指示 "位置:文")。結果は {"ok": True, "actions", "reply", "done", "dropped", "found", "log_base"（open_model があれば "open_id" も）} か {"ok": False, "error"}（記録しない失敗は target が None）。
        found は呼んだツールとその結果（無ければ空文字）。log_base は要約した先頭の件数（ブラウザは次からその後ろだけを送る）。
    """
    from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

    from ..cad import viewer_ai
    from ..llm import ThinkingLoopDetected, aclose_model_client, build_model
    from ..llm.loop_guard import LLM_CONNECTION_ERRORS
    # action_callback から単発で呼ぶ（グラフの外）ので、app.py の on_chat_model_end では数えられない。ここで会話累計へ足す。
    from ..context_compaction import record_llm_usage

    if not _setting("cad_viewer_ai_enabled", True):
        return {"ok": False, "error": "The viewer AI is disabled in config.ini ([cad_viewer] ai_enabled=false)."}, None, ""
    save_id = str(payload.get("save_id") or "")
    target = _SAVE_TARGETS.get(save_id)
    if target is None:
        return {"ok": False, "error": "This viewer is no longer waiting for an answer."}, None, ""
    if (cl.user_session.get("thread_id") or "_no_session") != target.thread_id:
        return {"ok": False, "error": "This viewer belongs to another conversation."}, None, ""
    if payload.get("stop"):
        await _stop_viewer_ai_job(target)
        return {"ok": True, "actions": [], "reply": "", "done": True, "dropped": [], "found": "", "log_base": 0}, None, ""
    # サーバーを更新した後、開いていたタブは読み込み直さずに通信だけつなぎ直すので、古い画面が新しい操作を当てられない
    # （「unknown operation」になる）。画面が当てられる操作（client_ops）が足りなければ、AI を呼ばずに再読み込みを頼む。
    client_ops = payload.get("client_ops")
    if not isinstance(client_ops, list) or not viewer_ai.client_supports_all(client_ops):
        return {"ok": False, "error": t("cad.ai_reload")}, None, ""
    entries = viewer_ai.validate_log(payload.get("log"))
    raw_base = payload.get("log_base")
    base = raw_base if isinstance(raw_base, int) and not isinstance(raw_base, bool) and raw_base > 0 else 0
    if not any(item["role"] == "user" for item in entries) and not (base and target.ai_summary):
        return {"ok": False, "error": "There is no request for the AI."}, None, ""
    if _state._LLM_CONFIG is None:
        return {"ok": False, "error": "The LLM is not configured."}, None, ""
    if target.ai_job is not None:
        # 長いスクリプトの続きを待つ周回（AI は呼ばない）。指示が変わっていれば止めて、新しい指示に答える。
        job, users = target.ai_job, [i for i, e in enumerate(entries) if e["role"] == "user"]
        if users and f"{base + users[-1]}:{entries[users[-1]]['text']}" != job.request:
            await _stop_viewer_ai_job(target)
        else:
            out = await _wait_viewer_ai_job(target)
            found_text = "" if out is None else _found_line("run_script_background", job.args, out)
            step = {"ok": True, "actions": [], "reply": "", "done": False, "dropped": [], "found": found_text, "log_base": base}
            return step, target if found_text else None, job.request
    role = "sub" if str(_setting("cad_viewer_ai_model_role", "sub")) == "sub" else "main"
    sent_base = base
    log, base = await _viewer_ai_compacted(target, entries, base, role)
    kinds = {"system": SystemMessage, "user": HumanMessage, "assistant": AIMessage}
    context = viewer_ai.context_text(payload.get("context"))
    images, image_note = await _viewer_ai_images(target, log)
    skill_roots, skills = await asyncio.to_thread(_viewer_ai_skills)
    viewer_tools = _viewer_ai_tools(skills)
    from ._chat_facts import user_texts

    chat_texts = await user_texts() or []
    extra_system = await asyncio.to_thread(_viewer_ai_tools_note, target, viewer_tools, skills, chat_texts) if viewer_tools else ""
    # この手番の間だけ、スキルの置き場をビューアの AI のもの（専用・同梱）にし、重複ガードの記録を今の指示の分にする
    # （サブエージェントの 1 回の実行と同じく、1 つの指示の間だけ効かせる）。
    total = sent_base + len(entries)
    if total < target.ai_log_total and target.ai_guard is not None:
        _clear_viewer_ai_guard(target.ai_guard[1])
        target.ai_guard = None
    target.ai_log_total = total
    last_user = max((i for i, e in enumerate(entries) if e["role"] == "user"), default=None)
    # 今の指示が要約に入った（送られてこない）ときは、前の手番と同じ指示の続き。
    request = f"{sent_base + last_user}:{entries[last_user]['text']}" if last_user is not None else (target.ai_guard[0] if target.ai_guard else "")
    guard_scope = _viewer_ai_guard_scope(target, request)
    scope_tokens = (
        # スキルの置き場が 1 つも無い（専用・同梱ともフォルダが無い）ときは差し替えない（空にすると analyze_image の
        # 相対パスの解決等が init_tools 前と同じ扱いになる。スキルのツールは持たせないので、メインの置き場は見えない）。
        _state._SKILL_SCOPE.set((tuple(skill_roots), {s.name: Path(s.dir_path).resolve() for s in skills})) if skill_roots else None,
        _state._GUARD_SCOPE.set(guard_scope),
    )

    def messages_for(with_images: list[tuple[str, str]], note: str) -> list[Any]:
        return [
            kinds[m["role"]](content=m["content"])
            for m in viewer_ai.build_messages(log, context, with_images, note, extra_system, _state._LLM_CONFIG)
        ]

    model = None
    found: list[str] = []
    pending: list[tuple[str, str]] = []
    try:
        model = await build_model(_state._LLM_CONFIG, role=role)
        # llama-server は特定の関数名を指す tool_choice を無視するので、"required" にして本文だけの返事（何もしない）を減らす
        # （src/context_compaction.py の force_thread_note と同じ）。
        bound = model.bind_tools([viewer_ai.tool_schema(), *viewer_tools], tool_choice="required")
        try:
            response = await bound.ainvoke(messages_for(images, image_note))
            await record_llm_usage("cad_viewer_ai", role, getattr(response, "usage_metadata", None))
        except ThinkingLoopDetected:
            raise
        except Exception as e:
            # 接続の失敗・タイムアウトは画像のせいではない（画像なしでやり直すと待ち時間が倍になり、以後このビューアで
            # 画像を見せられなくなる）ので、そのまま失敗にする。
            if not images or isinstance(e, (*LLM_CONNECTION_ERRORS, asyncio.TimeoutError)):
                raise
            # 画像を読めないモデル（llama-server を --mmproj なしで起動した等）は画像付きの呼び出しを断る。
            # 画像なしでやり直し、このビューアでは以後添えない。
            logger.warning("show_cad_viewer: the viewer AI call with images failed; retrying without images", exc_info=True)
            target.ai_images_rejected = True
            response = await bound.ainvoke(messages_for([], _AI_IMAGES_REJECTED_NOTE))
            await record_llm_usage("cad_viewer_ai", role, getattr(response, "usage_metadata", None))
        # ツールを呼んだら、ここで実行して結果を返す（ブラウザがやり取りに足し、次の周回で AI が見る）。
        by_name = {tl.name: tl for tl in viewer_tools}
        for call in [c for c in (getattr(response, "tool_calls", None) or []) if isinstance(c, dict)]:
            name = call.get("name")
            if name == "viewer_step":
                continue
            if name not in by_name:
                found.append(_found_line(str(name), call.get("args"), f"Error: unknown function {name!r}."))
                continue
            if name == "run_script_background":
                if target.ai_job is not None:
                    found.append(_found_line(name, call.get("args"), "Error: another script is still running. Run this one after it."))
                    continue
                task = asyncio.create_task(_run_viewer_ai_tool(by_name[name], call.get("args"), target))
                target.ai_job = _ViewerAiJob(task=task, args=call.get("args"), request=request, scope=guard_scope)
                continue
            out, artifact = await _run_viewer_ai_tool(by_name[name], call.get("args"), target)
            found.append(_found_line(name, call.get("args"), out))
            if isinstance(artifact, dict) and artifact.get("image_url"):
                pending.append((f"Image loaded by analyze_image ({artifact.get('ref') or call.get('args')}):", artifact["image_url"]))
    except ThinkingLoopDetected:
        logger.warning("show_cad_viewer: the viewer AI got stuck in a thinking loop")
        return {"ok": False, "error": "The AI got stuck while thinking. Try a shorter or clearer request.", "log_base": base}, target, request
    except Exception as e:  # noqa: BLE001 - LLM の接続・応答の失敗はビューアに出す（ビューアは閉じない）
        logger.warning("show_cad_viewer: the viewer AI call failed", exc_info=True)
        # 要約した後で失敗しても、要約した件数は返す（ブラウザが次に送るやり取りを要約に合わせる）。
        return {"ok": False, "error": f"The AI could not be reached ({type(e).__name__}: {e}).", "log_base": base}, target, request
    finally:
        # 1 手ごとに作る使い捨てのモデルなので、成功・失敗にかかわらずその接続だけを閉じる（指示のたびに最大
        # [cad_viewer] max_iterations 個の接続が残らないように。タイムアウト等で応答の途中なら、llama-server 側の生成も止まる）。
        if model is not None:
            await aclose_model_client(model)
        _state._GUARD_SCOPE.reset(scope_tokens[1])
        if scope_tokens[0] is not None:
            _state._SKILL_SCOPE.reset(scope_tokens[0])
    target.ai_pending_images = pending
    usage = getattr(response, "usage_metadata", None)
    target.ai_last_usage = dict(usage) if isinstance(usage, dict) else None
    step_calls = [c for c in (getattr(response, "tool_calls", None) or []) if isinstance(c, dict) and c.get("name") == "viewer_step"]
    step = viewer_ai.parse_step(step_calls, getattr(response, "content", "") if not found or step_calls else "")
    open_at = next((i for i, a in enumerate(step["actions"]) if a["op"] == "open_model"), None)
    if open_at is not None:
        # 開くモデルをここで読み込み、開けなければ操作を外して理由を AI へ返す（ビューアは今のモデルのまま）。
        action = step["actions"][open_at]
        try:
            problem = await _prepare_open_model(target, save_id, action["path"], action.get("compare") is True)
        except Exception as e:  # noqa: BLE001 - 読めないモデルは AI に伝えるだけ
            logger.warning("show_cad_viewer: could not prepare the model for open_model", exc_info=True)
            problem = f"{type(e).__name__}: {e}"
        if problem:
            step["actions"] = step["actions"][:open_at]
            step["dropped"].append(f"open_model: {problem}. The viewer still shows the same model.")
            step["done"] = False
        elif target.prepared is not None:
            step["open_id"] = target.prepared.open_id
    if target.ai_job is not None:
        job_args, out = target.ai_job.args, await _wait_viewer_ai_job(target)
        if out is not None:
            found.append(_found_line("run_script_background", job_args, out))
    if found or target.ai_job is not None:
        # ツールの結果をまだ見ていないので、終えずにもう 1 周させる。
        step["done"] = False
    logger.info(
        "show_cad_viewer: viewer AI step: %d tool call(s), %d action(s) %s, done=%s, dropped=%d",
        len(found),
        len(step["actions"]),
        [a["op"] for a in step["actions"]],
        step["done"],
        len(step["dropped"]),
    )
    return {"ok": True, **step, "found": "\n".join(found), "log_base": base}, target, request


_STEP_SCHEMAS = ("auto", "AP203", "AP214", "AP242")


def _step_schema(value: Any) -> str:
    """保存で書く STEP のスキーマ。ビューアで選んだもの（auto・AP203・AP214・AP242）か、無い・おかしければ [cad_viewer] step_write_schema。"""
    if isinstance(value, str):
        text = value.strip()
        for s in _STEP_SCHEMAS:
            if text.upper() == s.upper():
                return s
    return str(_setting("cad_viewer_step_write_schema", "auto"))


async def _save_locked(target: _SaveTarget, payload: dict[str, Any]) -> dict[str, Any]:
    """save_viewer_edits の本体（target.lock を持って呼ぶ）。"""
    from ..cad.export_model import output_suffix

    data = target.data
    raw_fmt = payload.get("format")
    fmt = str(raw_fmt).lower() if isinstance(raw_fmt, str) and raw_fmt else None
    raw_model = payload.get("model", 0)
    model = raw_model if isinstance(raw_model, int) and not isinstance(raw_model, bool) else 0
    entries = _comparison_entries(data)
    if not 0 <= model <= len(entries):
        return {"ok": False, "error": "There is no such model to export."}
    aligned = payload.get("aligned") is not False
    colors: list[dict[str, Any]] = []
    if model == 0:
        source_data = data
    else:
        # 比較モデル（②③④）は、そのモデルのビューア用データ（色・隠した部品の変更は無い）。
        entry = entries[model - 1]
        if entry.get("error") or not (entry.get("mesh") or {}).get("indices"):
            return {"ok": False, "error": f"{_MARKS[model - 1]} could not be read, so it cannot be exported."}
        source_data = entry
    suffix = output_suffix(source_data, fmt)
    if suffix is None:
        src_fmt = str((source_data.get("source") or {}).get("format") or "")
        if fmt in ("step", "iges") and src_fmt not in ("STEP", "IGES", "BREP", "BIN", "CADQUERY"):
            return {"ok": False, "error": f"A {src_fmt or 'mesh'} model has no exact surfaces (B-rep), so it cannot be written as {fmt.upper()}. Save it as STL."}
        return {"ok": False, "error": "This model cannot be exported in that format."}
    schema = _step_schema(payload.get("step_schema"))
    options: dict[str, Any] = {"step_write_schema": schema}
    if fmt:
        options["format"] = fmt
    if model == 0:
        # 色を当てたビューア用データを作るのは、大きなモデルでは数秒かかる（JSON の写し・三角形の色の書き換え）。
        try:
            colors = _valid_colors(data, payload.get("colors"))
            edited, _changed = await asyncio.to_thread(_view_edits, data, payload, colors)
        except Exception as e:  # noqa: BLE001 - 壊れたビューア用データ（LLM が書いた JSON 等）で落とさない
            logger.warning("show_cad_viewer: could not apply the viewer edits", exc_info=True)
            return {"ok": False, "error": f"could not apply the viewer's edits: {e}"}
    else:
        edited = {k: v for k, v in source_data.items() if k not in ("deviation", "comparisons", "baseSurface", "diff")}
        if aligned:
            state = _ALIGN_STATES.get(str(payload.get("save_id") or ""))
            cmp_state = state.model(model - 1) if state is not None else None
            T = cmp_state.transform if cmp_state is not None else (source_data.get("deviation") or {}).get("transform")
            if T is not None:
                options["transform"] = [[float(v) for v in row] for row in (T.tolist() if hasattr(T, "tolist") else T)]
    edited["exportOptions"] = options
    # STEP はスキーマ（AP203・AP214・AP242）ごとに別のファイルにする（版を変えて書き比べたとき前のファイルを上書きしない）。
    schema_key = f":{schema}" if suffix == ".step" else ""
    key = f"{model}:{fmt or 'default'}{schema_key}:{'aligned' if model and aligned else 'own'}"
    previous = target.exports.get(key)
    label = "edited" if model == 0 else ("aligned" if aligned else "export")
    if schema_key and schema != "auto":
        label += f"_{schema}"
    out = previous[0] if previous else _model_path(target, suffix, source_data.get("source") or {}, label)
    workdir = _resolve_exec_workdir()
    spec = _new_data_path(workdir, prefix="cad_export")
    tmp_out = out.with_name(f".{out.stem}.writing{out.suffix}")
    try:
        await asyncio.to_thread(_write_atomic, edited, spec)
        cmd = [_state._SCRIPT_PYTHON, str(_RUN_CAD), "--export", str(spec), "--out", str(tmp_out)]
        stdout: list[str] = []
        failed = await _run(cmd, workdir, stdout_sink=stdout)
        if failed:
            logger.warning("show_cad_viewer: could not export the model: %s", failed)
            # 画面に出すのはサブプロセスが標準エラーに書いた理由だけにする。
            reason = failed.split("[stderr]\n", 1)[-1].split("\n[stdout]", 1)[0].strip()
            return {"ok": False, "error": reason.removeprefix("Error: ")}
        os.replace(tmp_out, out)
    except OSError as e:
        logger.warning("show_cad_viewer: could not export the model to %s", out, exc_info=True)
        return {"ok": False, "error": str(e)}
    finally:
        spec.unlink(missing_ok=True)
        # 書き出しに失敗した・置き換えられなかった（保存先を別のプログラムが開いている等）ときの書きかけを残さない。
        # 置き換えた後は tmp_out はもう無い。
        try:
            tmp_out.unlink(missing_ok=True)
        except OSError:
            logger.warning("show_cad_viewer: could not remove %s", tmp_out, exc_info=True)
    if previous is None:
        token = next(
            iter(_register_path_memory([str(out)], description="3D model exported from the 3D viewer (show_cad_viewer)", thread_id=target.thread_id)),
            str(out),
        )
        target.exports[key] = (out, token)
    else:
        token = previous[1]
    target.saved, target.saved_token = out, token
    notes = _export_notes(stdout[0] if stdout else "")
    target.notes = notes
    logger.info("show_cad_viewer: exported model %d as %s (%d color changes) to %s; notes: %s", model, fmt or "default", len(colors), out, notes)
    await _offer_download(out)
    return {"ok": True, "path": str(out), "token": token, "color_changes": len(colors), "notes": notes}


@dataclass
class _CompareState:
    """比較モデル 1 つ（② ③ ④ のどれか）の ① への位置合わせ。"""

    number: int  # data["comparisons"] の位置（0 = ②）
    transform: Any  # np.ndarray (4,4)。このモデル → ①
    initial_transform: Any
    alignment: dict[str, Any]
    values: Any = None  # np.ndarray（このモデルの頂点ごとの偏差）。None なら comparisons[i]["deviation"]["values"] のまま
    changed: bool = False
    values_id: str = ""
    values_path: Path | None = None
    target: Any = None  # src.cad.align.TargetMesh（このモデルの三角形。偏差を塗る側）
    surface: Any = None  # src.cad.align.SurfaceIndex（このモデルの表面。① の面・データムを当てる側）
    # このモデルの穴の縁（穴検知の結果。穴ごとの線分 (k,2,3)。穴検知をしていなければ None）。基準穴の対応穴に使う。
    hole_loops: Any = None
    # 曲率の「① との差」で使う、このモデルの頂点に対応する ① の表面の点（① の三角形の角の番号と重み）。
    # キーは変換（位置を合わせ直すと作り直す）。
    curv_key: bytes = b""
    curv_id: str = ""
    curv_path: Path | None = None


@dataclass
class _AlignState:
    """比較モデルの ① への位置合わせ（ビューアを出している間だけ _ALIGN_STATES に置く。キーは save_id）。

    ビューアの「位置合わせ」（app.py の action_callback "cad_viewer_align"）は、ここで覚えた今の変換から
    詰め直して偏差を求め直す。偏差の値はブラウザが GET /locohane/cad/data/{values_id} で取りに来る
    （float32 の並び。_VIEWER_PACKAGES に置く）。
    """

    data: dict
    thread_id: str
    workdir: Path
    tolerance: float
    models: list[_CompareState]
    base_index: Any = None  # src.cad.align.SurfaceIndex（偏差を測る ① の表面。初めて合わせ直すときに作る）
    base_target: Any = None  # src.cad.align.TargetMesh（① の表示用の三角形。選んだ面・データムで合わせるとき）
    base_faces_index: Any = None  # ① の表示用の三角形の索引（選んだ面ごとの偏差・曲率の「① との差」）
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    # 索引（base_index 等）を作るとき（開いた直後に裏で作り始める _prewarm_align と、位置合わせの計算が同じものを作らないよう）。
    build_lock: threading.Lock = field(default_factory=threading.Lock)
    # 計算中の進み具合（モデルの番号 → 0〜1）と段階（"prepare" = 索引を作っている、"align" = 合わせている）。
    # ブラウザが action_callback "cad_viewer_align_status" で問い合わせて、進み具合の表示に使う。
    progress: dict[int, float] = field(default_factory=dict)
    stage: str = ""
    cancel: threading.Event = field(default_factory=threading.Event)

    @property
    def changed(self) -> bool:
        return any(m.changed for m in self.models)

    def model(self, number: int) -> _CompareState | None:
        return next((m for m in self.models if m.number == number), None)


_ALIGN_STATES: dict[str, _AlignState] = {}


def _is_aligned(align: str, state: _AlignState | None) -> bool:
    """今のビューアで比較モデルを ① に合わせてあるか（① を替えて開き直すときに合わせ直すかを決める）。

    開いたときの指定（align）ではなく今の位置合わせで見る（合わせた位置で保存したビューア用データを開いたとき・
    「前のモデル」で戻ったときは align が "none" でも合わせてあり、リセットした後は合わせていない）。
    """
    if state is None:
        return align == "bestfit"
    return any(str(m.alignment.get("method") or "none") != "none" for m in state.models)


# ブラウザから受け取る面の ID の数の上限（データム・部分ベストフィット）。
_ALIGN_MAX_FACES = 200_000


def _comparison_entries(data: dict) -> list[dict]:
    """比較モデル ② ③ ④（最大 len(_MARKS) 個。ビューアも 3 個までしか出さない）。

    LLM が書いた・手で編集したビューア用データに 4 個以上あっても、_MARKS[番号] で落ちないよう切り詰める。
    """
    raw = data.get("comparisons")
    return [c if isinstance(c, dict) else {} for c in raw[: len(_MARKS)]] if isinstance(raw, list) else []


def _usable_comparison(entry: dict) -> bool:
    dev = entry.get("deviation") if isinstance(entry.get("deviation"), dict) else {}
    mesh = entry.get("mesh") if isinstance(entry.get("mesh"), dict) else {}
    return not entry.get("error") and bool(mesh.get("indices")) and bool(dev.get("values"))


def _comparison_input(entry: dict) -> str:
    """比較モデルとして渡されたファイル（無ければそのビューア用データの元のファイル）。"""
    path = entry.get("inputPath") or (entry.get("source") or {}).get("path") or ""
    return str(path)


def _swap_order(raw: Any, data: dict) -> list[int] | None:
    """ビューアが送ったモデルの並べ替え（swap_models）を、新しい並び（今のモデルの番号の列）にする。使えなければ None。

    - 整数 n: 「① にする」で選んだ比較モデルの位置（0 = ②）。① とそのモデルを入れ替える。
      前の版のビューアは true を送る（② と入れ替える）。
    - 整数の列: 新しい ① ② ③ ④ に置く今のモデル（0 = ①、1..3 = ②③④）。今あるモデルをちょうど 1 回ずつ並べたもの
      （ビューアの AI の reorder_models）。

    Returns:
        order（order[k] = 新しい k 番目に置く今のモデル。長さは 1 + 比較モデルの数）。何も変わらないときも None。
    """
    entries = _comparison_entries(data)
    count = 1 + len(entries)
    if raw is True:
        raw = 0
    if isinstance(raw, int) and not isinstance(raw, bool):
        if not 0 <= raw < len(entries):
            return None
        order = list(range(count))
        order[0], order[raw + 1] = raw + 1, 0
    elif isinstance(raw, list) and all(isinstance(j, int) and not isinstance(j, bool) for j in raw):
        order = list(raw)
        if sorted(order) != list(range(count)):
            return None
    else:
        return None
    if order == list(range(count)):
        return None
    # 位置の変わる比較モデルは、元のファイルが無いと開き直せない（① は _model_source がビューア用データで代わりにする）。
    for k, j in enumerate(order):
        if j != k and j > 0:
            path = _comparison_input(entries[j - 1])
            if not path or not Path(path).is_file():
                return None
    return order


def _new_align_state(data: dict, thread_id: str) -> _AlignState | None:
    """① からの偏差がある比較モデルがあれば、位置合わせの状態を作る。"""
    import numpy as np

    from ..cad.align import as_matrix

    models: list[_CompareState] = []
    tolerance: float | None = None
    for number, entry in enumerate(_comparison_entries(data)):
        if not _usable_comparison(entry):
            continue
        dev = entry["deviation"]
        T = as_matrix(dev.get("transform"))
        if T is None:
            T = np.eye(4)
        tol = dev.get("tolerance")
        if tolerance is None and isinstance(tol, (int, float)) and not isinstance(tol, bool) and tol > 0:
            tolerance = float(tol)
        models.append(
            _CompareState(number=number, transform=T, initial_transform=T.copy(), alignment=dict(dev.get("alignment") or {"method": "none"}))
        )
    if not models:
        return None
    state = _AlignState(
        data=data, thread_id=thread_id, workdir=_resolve_exec_workdir(), tolerance=tolerance or _deviation_tolerance(), models=models
    )
    # 位置合わせに要る ① の表面の索引・比較モデルの三角形は大きなモデルで数秒かかるので、開いた直後に裏で作っておく
    # （初めて「ベストフィット」等を押したときに待たないよう）。計算はこの続きの索引を使い、作り終わるまで待つ。
    if _setting("cad_viewer_align_prewarm", True):
        threading.Thread(target=_prewarm_align, args=(state,), name="cad-prewarm", daemon=True).start()
    return state


def _ensure_align_shared(state: _AlignState, need_base_target: bool) -> None:
    """位置合わせで共有する ① の索引（と、選んだ面・データムで合わせるときの ① の三角形）を作る（作ってあれば何もしない）。"""
    from ..cad.reference import base_index, target_mesh

    with state.build_lock:
        if state.base_index is None:
            state.base_index = base_index(state.data)
        if need_base_target and state.base_target is None:
            state.base_target = target_mesh(state.data)


def _ensure_model_target(state: _AlignState, model: _CompareState) -> Any:
    from ..cad.reference import comparison_mesh

    with state.build_lock:
        if model.target is None:
            model.target = comparison_mesh(_comparison_entries(state.data)[model.number])
        return model.target


def _prewarm_align(state: _AlignState) -> None:
    try:
        _ensure_align_shared(state, False)
        for model in state.models:
            _ensure_model_target(state, model)
    except Exception:  # noqa: BLE001 - 作れなければ位置合わせのときに作り直して、その理由を利用者へ返す
        logger.debug("show_cad_viewer: could not prepare the alignment index in advance", exc_info=True)


def _hole_edge_settings(fit: Any, sigma: Any) -> tuple[float, float]:
    """基準穴の縁の当てはめの (縁の位置の係数 0〜1, 使う点の標準偏差の倍数 0 以上)。ビューアから来た値が数でなければ
    [cad_viewer] datum_hole_edge_fit・datum_hole_edge_sigma。"""

    def num(v: Any) -> float | None:
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None

    f = num(fit)
    sg = num(sigma)
    if f is None:
        f = float(_setting("cad_viewer_datum_hole_edge_fit", 0.0))
    if sg is None:
        sg = float(_setting("cad_viewer_datum_hole_edge_sigma", 3.0))
    return min(1.0, max(0.0, f)), max(0.0, sg)


def _triangle_runs(raw: Any, n_triangles: int) -> Any:
    """範囲選択で選んだ ① の三角形（[[先頭, 数], ...] の連続した並び。ビューアのメッシュの三角形の番号）を番号の配列にする。

    無い・正しい並びが 1 つも無ければ None（面全体の三角形で合わせる）。
    """
    import numpy as np

    if not isinstance(raw, list) or n_triangles <= 0:
        return None
    parts = []
    for run in raw[:_ALIGN_MAX_FACES]:
        if not (isinstance(run, list) and len(run) == 2 and all(isinstance(v, int) and not isinstance(v, bool) for v in run)):
            continue
        start, count = max(0, run[0]), min(run[1], n_triangles - max(0, run[0]))
        if count > 0:
            parts.append(np.arange(start, start + count, dtype=np.int64))
    return np.unique(np.concatenate(parts)) if parts else None


def _face_ids(raw: Any, n_faces: int) -> list[int]:
    if not isinstance(raw, list):
        return []
    out = [f for f in raw[:_ALIGN_MAX_FACES] if isinstance(f, int) and not isinstance(f, bool) and 0 <= f < n_faces]
    return sorted(set(out))


def _align_compute(
    state: _AlignState,
    model: _CompareState,
    method: str,
    faces: list[int],
    datums: dict[str, Any],
    dof: dict[str, int],
    datum_mode: str = "priority",
    pad_radius: float = 0.0,
    matrix: Any = None,
    restored_info: dict[str, Any] | None = None,
    progress: Any = None,
    side: str = "auto",
    triangles: Any = None,
    hole_edge: tuple[float, float] | None = None,
) -> dict[str, Any]:
    """比較モデル 1 つを ① に合わせ直し、偏差を求め直す（重いのでスレッドで呼ぶ。モデルごとに並べて呼んでよい）。

    progress はこのモデルの進み具合（0〜1）で呼ぶ関数（src.cad.align.AlignCancelled を投げれば止まる）。

    method "transform" は matrix（このモデル → ① の 4×4）の位置にそのまま置く（前に開いたときの位置合わせを戻すとき）。

    ベストフィットは比較モデルを ① の表面に当てる。① の選んだ面・① の上で拾ったデータムで合わせるときは、① を比較モデルの
    表面に当てた変換（① → 比較モデル）を求めて逆にする（面・データムは ① の座標なので）。
    """
    import numpy as np

    from ..cad.align import SurfaceIndex, align, deviation_stats, deviations, describe_transform
    from ..cad.reference import hole_loop_segments, mesh_arrays

    def part(lo: float, hi: float) -> Any:
        if progress is None:
            return None
        return lambda f: progress(lo + (hi - lo) * f)

    entry = _comparison_entries(state.data)[model.number]
    _ensure_align_shared(state, method in ("faces", "datum"))
    _ensure_model_target(state, model)
    if progress is not None:
        progress(0.0)
    if method == "reset":
        T, info = np.eye(4), {"method": "none"}
    elif method == "initial":
        T, info = model.initial_transform.copy(), dict((entry.get("deviation") or {}).get("alignment") or {"method": "none"})
    elif method == "transform":
        T = np.asarray(matrix, dtype=np.float64)
        if T.shape != (4, 4) or not np.isfinite(T).all():
            raise ValueError("the transform must be a 4x4 matrix of numbers")
        info = dict(restored_info) if isinstance(restored_info, dict) else {"method": "restored"}
    elif method == "bestfit":
        T, info = align(model.target, state.base_index, "bestfit", start=model.transform, progress=part(0.0, 0.8), side=side)
    else:
        if model.surface is None:
            pos, idx = mesh_arrays(entry)
            model.surface = SurfaceIndex(pos, idx)
            model.hole_loops = hole_loop_segments(entry)
        if progress is not None:
            progress(0.15)
        edge_fit, edge_sigma = hole_edge or _hole_edge_settings(None, None)
        T_inv, info = align(
            state.base_target,
            model.surface,
            method,
            start=np.linalg.inv(model.transform),
            faces=faces,
            triangles=triangles,
            datums=datums,
            datum_dof=dof,
            datum_mode=datum_mode,
            hole_loops=model.hole_loops,
            hole_edge_fit=edge_fit,
            hole_edge_sigma=edge_sigma,
            pad_radius=pad_radius,
            d_weight=float(_setting("cad_viewer_datum_d_weight", 0.3)),
            progress=part(0.15, 0.8),
        )
        T = np.linalg.inv(T_inv)
    values = deviations(model.target, state.base_index, T, progress=part(0.8, 1.0))
    stats = deviation_stats(values, model.target.vertex_weights(), state.tolerance)
    path = state.workdir / f"cad_deviation_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}.f32"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.part")
    tmp.write_bytes(np.ascontiguousarray(values, dtype="<f4").tobytes())
    os.replace(tmp, path)
    model.transform, model.alignment, model.values, model.changed = T, info, values, True
    return {"path": path, "transform": describe_transform(T), "alignment": info, "stats": stats}


async def align_viewer_model(payload: dict[str, Any]) -> dict[str, Any]:
    """ビューアの「位置合わせ」（app.py の action_callback "cad_viewer_align"）。

    payload: {save_id, models: [合わせる比較モデルの位置（0 = ②）。省くとすべて], method: "bestfit" | "faces" | "datum" | "reset" | "initial" | "transform",
    transforms: {"<位置>": 4×4（method "transform" のとき。このモデル → ①）}, alignments: {"<位置>": 前の位置合わせの記録（任意）},
    faces: [① の面の ID], datums: {A〜D（D は任意）: {type: "point", point: [x, y, z]}, H1・H2（基準穴、任意）: {type: "hole", center, axis, diameter, pin}。① の座標},
    datum_mode: "priority" | "average", pad_radius: 点のデータムの当て面の半径（0 以下で自動）, dof: {A, B, C}, tolerance,
    hole_edge_fit: 基準穴の縁の位置の係数（0 = 先端〜1 = いちばん奥）, hole_edge_sigma: 縁の当てはめに使う点（標準偏差の倍数、0 で全点）,
    bestfit_side: ベストフィットで使う ① の面 "auto"（比較モデルの面と向きの合う面だけ。既定）| "both"}。

    Returns:
        {"ok": True, "results": [{"model", "values_id", "transform", "alignment", "stats"}, ...], "errors": [{"model", "error"}, ...]}
        （合わせられたモデルが 1 つも無ければ {"ok": False, "error"}）。
    """
    save_id = str(payload.get("save_id") or "")
    state = _ALIGN_STATES.get(save_id)
    if state is None:
        return {"ok": False, "error": "This viewer has no models to compare, or is no longer waiting for an answer."}
    if (cl.user_session.get("thread_id") or "_no_session") != state.thread_id:
        return {"ok": False, "error": "This viewer belongs to another conversation."}
    method = str(payload.get("method") or "")
    if method not in ("bestfit", "faces", "datum", "reset", "initial", "transform"):
        return {"ok": False, "error": f"unknown alignment method {method!r}"}
    raw_models = payload.get("models")
    if isinstance(raw_models, list):
        numbers = dict.fromkeys(n for n in raw_models if isinstance(n, int) and not isinstance(n, bool))
        models = [m for m in (state.model(n) for n in numbers) if m is not None]
    else:
        models = list(state.models)
    if not models:
        return {"ok": False, "error": "Choose the compared models (②③④) to align."}
    raw_transforms = payload.get("transforms") if isinstance(payload.get("transforms"), dict) else {}
    raw_alignments = payload.get("alignments") if isinstance(payload.get("alignments"), dict) else {}
    if method == "transform":
        models = [m for m in models if str(m.number) in raw_transforms]
        if not models:
            return {"ok": False, "error": "No transform was given for the chosen models."}
    n_faces = len(state.data.get("faces") or [])
    faces = _face_ids(payload.get("faces"), n_faces)
    # 範囲選択で面の一部（枠の中の三角形）だけを選んだときの三角形。①のメッシュの三角形の数で範囲を確かめる。
    ranges = (state.data.get("mesh") or {}).get("faceRanges") or [] if method == "faces" else []
    n_triangles = max((int(r[0]) + int(r[1]) for r in ranges if isinstance(r, (list, tuple)) and len(r) == 2), default=0)
    triangles = _triangle_runs(payload.get("triangles"), n_triangles)
    raw_datums = payload.get("datums") if isinstance(payload.get("datums"), dict) else {}
    # 中身（点・穴の数値）は src/cad/align.py の _parse_datum が確かめる。
    from ..cad.align import DATUM_NAMES

    datums = {k: raw_datums[k] for k in DATUM_NAMES if isinstance(raw_datums.get(k), dict)}
    raw_dof = payload.get("dof") if isinstance(payload.get("dof"), dict) else {}
    dof = {k: int(v) for k, v in raw_dof.items() if k in ("A", "B", "C") and isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 6}
    datum_mode = "average" if payload.get("datum_mode") == "average" else "priority"
    raw_pad = payload.get("pad_radius")
    pad_radius = float(raw_pad) if isinstance(raw_pad, (int, float)) and not isinstance(raw_pad, bool) and math.isfinite(raw_pad) else 0.0
    bestfit_side = "both" if payload.get("bestfit_side") == "both" else "auto"
    hole_edge = _hole_edge_settings(payload.get("hole_edge_fit"), payload.get("hole_edge_sigma"))
    if state.lock.locked():
        return {"ok": False, "error": "The alignment is still running. Wait until it finishes."}
    results: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    from ..cad.align import AlignCancelled

    async with state.lock:
        # 公差は実行中の計算が使うので、断った要求で書き換えないよう、ロックを持ってから変える。
        tol = payload.get("tolerance")
        if isinstance(tol, (int, float)) and not isinstance(tol, bool) and math.isfinite(tol) and tol > 0:
            state.tolerance = float(tol)
        state.cancel.clear()
        state.progress = {m.number: 0.0 for m in models}
        state.stage = "prepare"

        def progress_of(number: int) -> Any:
            def report(f: float) -> None:
                if state.cancel.is_set():
                    raise AlignCancelled()
                state.stage = "align"
                state.progress[number] = max(0.0, min(1.0, float(f)))

            return report

        def compute(model: _CompareState) -> dict[str, Any]:
            return _align_compute(
                state,
                model,
                method,
                faces,
                datums,
                dof,
                datum_mode,
                pad_radius,
                raw_transforms.get(str(model.number)),
                raw_alignments.get(str(model.number)),
                progress_of(model.number),
                side=bestfit_side,
                triangles=triangles,
                hole_edge=hole_edge,
            )

        # 比較モデル（②③④）はそれぞれ別のスレッドで並べて合わせる（共有する ① の索引は先に 1 回だけ作る）。
        try:
            try:
                await asyncio.to_thread(_ensure_align_shared, state, method in ("faces", "datum"))
            except Exception as e:  # noqa: BLE001 - ① に三角形が無い等（AlignError）。壊れたデータでも落とさない
                logger.info("show_cad_viewer: could not prepare the alignment: %s", e)
                return {"ok": False, "error": str(e)}
            outs = await asyncio.gather(*(asyncio.to_thread(compute, m) for m in models), return_exceptions=True)
        finally:
            state.progress = {}
            state.stage = ""
        cancelled = False
        for model, out in zip(models, outs):
            if isinstance(out, AlignCancelled):
                cancelled = True
                errors.append({"model": model.number, "error": "cancelled", "cancelled": True})
                continue
            if isinstance(out, BaseException):
                # 点が足りない等は AlignError、壊れたデータでも落とさない。
                logger.info("show_cad_viewer: alignment of %s failed: %s", _MARKS[model.number], out)
                errors.append({"model": model.number, "error": str(out)})
                continue
            old_id, old_path = model.values_id, model.values_path
            model.values_id = uuid.uuid4().hex
            model.values_path = out["path"]
            _VIEWER_PACKAGES[model.values_id] = ViewerPackage(path=out["path"], thread_id=state.thread_id)
            if old_id:
                _VIEWER_PACKAGES.pop(old_id, None)
            if old_path is not None:
                # ブラウザが前の偏差をまだ読み込んでいると Windows では消せない（`_tmp_` に残るだけなので、結果は返す）。
                try:
                    old_path.unlink(missing_ok=True)
                except OSError:
                    logger.debug("show_cad_viewer: could not remove %s", old_path, exc_info=True)
            logger.info("show_cad_viewer: aligned %s by %s: %s", _MARKS[model.number], method, out["alignment"])
            results.append(
                {"model": model.number, "values_id": model.values_id, "transform": out["transform"], "alignment": out["alignment"], "stats": out["stats"]}
            )
    if not results:
        if cancelled:
            return {"ok": False, "cancelled": True, "error": "cancelled"}
        return {"ok": False, "error": " / ".join(f"{_MARKS[e['model']]}: {e['error']}" for e in errors)}
    return {"ok": True, "results": results, "errors": errors}


def align_viewer_status(payload: dict[str, Any]) -> dict[str, Any]:
    """位置合わせの進み具合（app.py の action_callback "cad_viewer_align_status"）。payload の cancel が true なら止める。

    Returns:
        {"ok": True, "running": 計算中か, "progress": 0〜1（モデルの平均）, "stage": "prepare" | "align" | "", "models": {番号: 0〜1}}
    """
    state = _ALIGN_STATES.get(str(payload.get("save_id") or ""))
    if state is None:
        return {"ok": False, "error": "This viewer has no models to compare, or is no longer waiting for an answer."}
    if (cl.user_session.get("thread_id") or "_no_session") != state.thread_id:
        return {"ok": False, "error": "This viewer belongs to another conversation."}
    running = state.lock.locked()
    if payload.get("cancel") is True and running:
        state.cancel.set()
    shares = dict(state.progress)
    return {
        "ok": True,
        "running": running,
        "progress": (sum(shares.values()) / len(shares)) if shares else None,
        "stage": state.stage,
        "models": {str(k): round(v, 4) for k, v in shares.items()},
    }


def _curvature_reference_compute(state: _AlignState, model: _CompareState) -> dict[str, Any]:
    """比較モデルの頂点ごとに、今の位置合わせで対応する ① の表面の点（① の表示用の三角形の最近点）を書き出す。

    中身は頂点の数 n に対して、① の三角形の角の頂点の番号（int32 で n×3、頂点ごとに 3 つ）の後に、その重心座標
    （float32 で n×3）を続けたバイト列。ブラウザはこれで ① の頂点ごとの曲率（平滑化したものを含む）を補い、
    比較モデルの曲率から引く（① の曲率を backend で補うと、ブラウザで平滑化したときに ①だけ平滑化されない）。
    今の変換で前に求めていれば作り直さない。
    """
    import numpy as np

    from ..cad.align import SurfaceIndex, apply, surface_corners_at
    from ..cad.analysis import weld
    from ..cad.reference import mesh_arrays

    key = np.ascontiguousarray(model.transform, dtype=np.float64).tobytes()
    if model.curv_id and model.curv_key == key:
        return {"values_id": model.curv_id}
    pos, idx = mesh_arrays(state.data)
    with state.build_lock:
        if state.base_faces_index is None:
            state.base_faces_index = SurfaceIndex(pos, idx)
        index = state.base_faces_index
    target = _ensure_model_target(state, model)
    upos, inv = weld(target.positions.astype(np.float32))
    corner, weights = surface_corners_at(index, pos, idx, apply(model.transform, upos.astype(np.float64)))
    path = state.workdir / f"cad_curvature_ref_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}.f32"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.part")
    tmp.write_bytes(
        np.ascontiguousarray(corner[inv], dtype="<i4").tobytes() + np.ascontiguousarray(weights[inv], dtype="<f4").tobytes()
    )
    os.replace(tmp, path)
    _drop_curvature_reference(model)
    model.curv_key, model.curv_id, model.curv_path = key, uuid.uuid4().hex, path
    _VIEWER_PACKAGES[model.curv_id] = ViewerPackage(path=path, thread_id=state.thread_id)
    return {"values_id": model.curv_id}


def _drop_curvature_reference(model: _CompareState) -> None:
    if model.curv_id:
        _VIEWER_PACKAGES.pop(model.curv_id, None)
    if model.curv_path is not None:
        try:
            model.curv_path.unlink(missing_ok=True)
        except OSError:
            logger.debug("show_cad_viewer: could not remove %s", model.curv_path, exc_info=True)
    model.curv_key, model.curv_id, model.curv_path = b"", "", None


async def curvature_reference(payload: dict[str, Any]) -> dict[str, Any]:
    """曲率の「① との差」（app.py の action_callback "cad_viewer_curvature_ref"）。

    payload: {save_id, models: [比較モデルの位置（0 = ②）。省くとすべて]}。比較モデルの頂点ごとに、今の位置合わせで対応する
    ① の表面の点（三角形の角 3 つと重み）を求め、ブラウザが GET /locohane/cad/data/{values_id} で取りに来るバイト列にする
    （中身は _curvature_reference_compute。ブラウザはこれで ① の頂点ごとの曲率を補って差を描く）。

    Returns:
        {"ok": True, "results": [{"model", "values_id"}, ...], "errors": [{"model", "error"}, ...]} か {"ok": False, "error"}。
    """
    state = _ALIGN_STATES.get(str(payload.get("save_id") or ""))
    if state is None:
        return {"ok": False, "error": "This viewer has no models to compare, or is no longer waiting for an answer."}
    if (cl.user_session.get("thread_id") or "_no_session") != state.thread_id:
        return {"ok": False, "error": "This viewer belongs to another conversation."}
    raw_models = payload.get("models")
    if isinstance(raw_models, list):
        numbers = dict.fromkeys(n for n in raw_models if isinstance(n, int) and not isinstance(n, bool))
        models = [m for m in (state.model(n) for n in numbers) if m is not None]
    else:
        models = list(state.models)
    results: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    # 位置合わせの途中なら、合わせ終わった位置で求める（変換が途中で変わらないよう、同じロックを持つ）。
    async with state.lock:
        outs = await asyncio.gather(*(asyncio.to_thread(_curvature_reference_compute, state, m) for m in models), return_exceptions=True)
    for model, out in zip(models, outs):
        if isinstance(out, BaseException):
            logger.info("show_cad_viewer: curvature reference of %s failed: %s", _MARKS[model.number], out)
            errors.append({"model": model.number, "error": str(out)})
        else:
            results.append({"model": model.number, **out})
    if not results:
        return {"ok": False, "error": " / ".join(f"{_MARKS[e['model']]}: {e['error']}" for e in errors) or "no compared models"}
    return {"ok": True, "results": results, "errors": errors}


def _store_alignment(data: dict, state: _AlignState, tolerance: Any = None) -> None:
    """合わせ直した変換・偏差を comparisons[i]["deviation"] に書く（自動保存するビューア用データに残すため）。

    統計（stats）も同じ値で求め直す（開き直したビューアは stats をそのまま出すので、前の位置合わせの統計を残さない）。
    tolerance はビューアで最後に選んでいた公差（無効なら state.tolerance）。
    """
    import numpy as np

    from ..cad.align import describe_transform, deviation_stats
    from ..cad.mesh_data import b64
    from ..cad.reference import comparison_mesh

    entries = data.get("comparisons")
    if not isinstance(entries, list):
        return
    tol = float(tolerance) if isinstance(tolerance, (int, float)) and not isinstance(tolerance, bool) and math.isfinite(tolerance) and tolerance > 0 else state.tolerance
    for model in state.models:
        if not model.changed or model.values is None or not 0 <= model.number < len(entries):
            continue
        entry = dict(entries[model.number])
        dev = dict(entry.get("deviation") or {})
        values = np.asarray(model.values, dtype=np.float32)
        target = model.target if model.target is not None else comparison_mesh(entry)
        dev.update(
            values=b64(values, "f4"),
            transform=describe_transform(model.transform)["matrix"],
            alignment=model.alignment,
            tolerance=tol,
            stats=deviation_stats(values, target.vertex_weights(), tol),
        )
        entry["deviation"] = dev
        entries[model.number] = entry


def _drop_align_state(state: _AlignState | None) -> None:
    """ビューアを閉じたら、偏差の値のファイルを消す。"""
    if state is None:
        return
    for model in state.models:
        _drop_curvature_reference(model)
        if model.values_id:
            _VIEWER_PACKAGES.pop(model.values_id, None)
        if model.values_path is not None:
            try:
                model.values_path.unlink(missing_ok=True)
            except OSError:
                logger.debug("show_cad_viewer: could not remove %s", model.values_path, exc_info=True)


def _comparison_summary(data: dict, state: _AlignState | None, picked: list[tuple[str, int]], tolerance: Any) -> dict[str, Any] | None:
    """LLM へ返す、② ③ ④ と ① の比較の概要（モデルごとの位置合わせ・偏差の統計・① の選んだ面ごとの偏差）。"""
    entries = _comparison_entries(data)
    if not entries:
        return None
    import numpy as np

    from ..cad.align import SurfaceIndex, as_matrix, base_face_deviation_stats, deviation_stats, describe_transform
    from ..cad.reference import _decode, comparison_mesh, mesh_arrays, target_mesh

    tol = float(tolerance) if isinstance(tolerance, (int, float)) and not isinstance(tolerance, bool) and tolerance > 0 else None
    if tol is None:
        first = next((e["deviation"].get("tolerance") for e in entries if _usable_comparison(e)), None)
        tol = state.tolerance if state is not None else float(first or _deviation_tolerance())
    faces = [eid for kind, eid in picked if kind == "face"][:50]
    models: list[dict[str, Any]] = []
    for number, entry in enumerate(entries):
        item: dict[str, Any] = {"model": _MARKS[number], "path": _comparison_input(entry)}
        if not _usable_comparison(entry):
            item["error"] = str(entry.get("error") or (entry.get("deviation") or {}).get("error") or "no deviation for this model")
            models.append(item)
            continue
        dev = entry["deviation"]
        m = state.model(number) if state is not None else None
        if m is not None and m.values is not None:
            values, T, alignment = m.values, m.transform, m.alignment
        else:
            values = _decode(dev["values"], "f4").astype(np.float64)
            T = as_matrix(dev.get("transform"))
            T = np.eye(4) if T is None else T
            alignment = dev.get("alignment") or {"method": "none"}
        target = m.target if m is not None and m.target is not None else comparison_mesh(entry)
        tf = describe_transform(T)
        item["format"] = (entry.get("source") or {}).get("format", "")
        if isinstance(entry.get("units"), str):
            item["units"] = entry["units"]
        item["alignment"] = {**alignment, "translation": tf["translation"], "rotation_deg": tf["rotation_deg"], "matrix": tf["matrix"]}
        item["deviation"] = deviation_stats(values, target.vertex_weights(), tol)
        if faces:
            if state is not None and state.base_target is not None:
                base = state.base_target
            else:
                base = target_mesh(data)
                if state is not None:
                    state.base_target = base
            if state is not None and state.base_faces_index is not None:
                index = state.base_faces_index
            else:
                pos, idx = mesh_arrays(data)
                index = SurfaceIndex(pos, idx)
                if state is not None:
                    state.base_faces_index = index
            item["selected_faces"] = base_face_deviation_stats(base, index, target, np.asarray(values, dtype=np.float64), T, faces, tol)
        models.append(item)
    out: dict[str, Any] = {
        "base": (data.get("source") or {}).get("path") or "your CadQuery code",
        "units": data.get("units", "unknown"),
        "tolerance": tol,
        "models": models,
        "note": (
            "① is the base (nominal) model. For each compared model (②③④), deviation = signed distance from each point of "
            "that model (moved by alignment.matrix, which maps that model's coordinates to ①'s) to the surface of ①; "
            "positive = outside ① (extra material), negative = inside (missing material). Statistics are area-weighted. "
            "within_tolerance_ratio is the area ratio within ±tolerance. selected_faces are faces of ① (points of the "
            "compared model whose nearest point on ① is on that face)."
        ),
    }
    base_chord = (data.get("baseSurface") or {}).get("chordTolerance") if isinstance(data.get("baseSurface"), dict) else None
    if base_chord:
        out["base_chord_tolerance"] = base_chord
        out["note"] += (
            " The CAD base model ① was split into triangles with chords up to base_chord_tolerance for the deviation, "
            "which bounds the accuracy (deviations are measured at the vertices of each compared model)."
        )
    return out


def _export_notes(stdout: str) -> list[str]:
    """書き出しのサブプロセス（run_cad.py --export）が最後の行に出した ``CAD_VIEWER_OK {"notes": [...]}`` の注意書き。"""
    from ..cad.run_cad import OK_MARKER

    for line in reversed(stdout.splitlines()):
        if not line.startswith(OK_MARKER):
            continue
        try:
            notes = json.loads(line[len(OK_MARKER) :].strip()).get("notes")
        except (ValueError, AttributeError):
            return []
        return [str(n) for n in notes if n] if isinstance(notes, list) else []
    return []


async def _show_preparing_notice() -> Any:
    """「3D データを準備しています」の一時的なメッセージを出す（出せなければ None）。ビューアを出す前に _remove_notice で消す。"""
    try:
        return await cl.Message(content=t("notice.cad_viewer_preparing"), type="system_message").send()
    except Exception:  # noqa: BLE001 - 出せなくてもビューアは出せる
        logger.debug("show_cad_viewer: could not show the preparing notice", exc_info=True)
        return None


_IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".heic", ".mp4", ".mov", ".m4v", ".avi", ".mkv", ".webm"}


def _image_check(model: Path | None, code: str) -> dict | None:
    """モデルを画像と比べた結果（image-model-check が <モデル>_check.json に書いたもの）。

    画像・動画を添付した会話でこの会話が作ったモデルに結果が無い（または作り直す前の結果しか無い）ときは {}。比べる話でなければ None。
    """
    from ._chat_facts import uploaded_files

    folder = _resolve_exec_workdir()
    if model is not None:
        try:
            r = json.loads(model.with_name(model.stem + "_check.json").read_text(encoding="utf-8"))
            if isinstance(r, dict) and r.get("model_sha256") == hashlib.sha256(model.read_bytes()).hexdigest():
                return r
        except (OSError, ValueError):
            pass
    uploads = uploaded_files(folder)
    if not any(p.suffix.lower() in _IMAGE_SUFFIXES for p in uploads):
        return None
    if model is None:
        return {} if code.strip() else None
    # 添付より前からあるファイルは、画像から作ったものではない。
    made_here = model.resolve() not in {p.resolve() for p in uploads} and model.stat().st_mtime >= min(p.parent.stat().st_mtime for p in uploads)
    return {} if made_here else None


async def _show_image_check(file_path: str, code: str) -> str:
    """画像との照合の結果を、ビューアを開く前にチャットへ出す（LLM が照合を省いた・不合格を伝えないことがあるため）。LLM へ伝える注意を返す。"""
    try:
        model = _resolve_input_path(file_path)[0] if file_path else None
        r = await asyncio.to_thread(_image_check, model, code)
        if r is None:
            return ""
        if r.get("result") == "pass":
            left_out = " / ".join(str(x) for x in r.get("not_compared") or [])
            text = t("notice.cad_check_pass", gap=r.get("gap_percent"), limit=r.get("limit_percent"), left_out=left_out)
        elif r:
            text = t("notice.cad_check_fail", reason=r.get("reason"))
        else:
            text = t("notice.cad_check_missing")
        picture = _resolve_input_path(str(r["output_path"]))[0] if r.get("output_path") else None
        elements = [cl.Image(name=picture.name, path=str(picture), display="inline")] if picture and picture.is_file() else []
        await cl.Message(content=text, elements=elements, type="system_message").send()
        if r.get("result") == "pass":
            return ""
        return "The user was told that this model " + (
            "FAILED the check against the images" if r else "was not checked against the images. Do not say that it matches them; if the user wants a model that matches, make it from the images with a skill that compares it with them"
        ) + "."
    except Exception:  # noqa: BLE001 - 出せなくてもビューアは開く
        logger.warning("show_cad_viewer: could not show the check against the images", exc_info=True)
        return ""


async def _remove_notice(notice: Any) -> None:
    if notice is None:
        return
    try:
        await notice.remove()
    except Exception:  # noqa: BLE001 - 消せなくても残るのは案内の文だけ
        logger.debug("show_cad_viewer: could not remove the preparing notice", exc_info=True)


async def _offer_download(path: Path) -> None:
    """保存したファイルのダウンロードボタンをチャットに出す（LLM が provide_download を呼ぶのを待たない）。

    保存するたびに出す（cl.File は送った時点の中身を持つので、上書き後は新しいボタンが要る）。
    出せなくても保存自体は成功なので、失敗はログだけにする。
    """
    from .provide_download import download_access_error

    if download_access_error(path):
        logger.warning("show_cad_viewer: did not offer the saved file for download: %s", path)
        return
    try:
        await cl.Message(
            content=t("notice.generated_files", names=path.name),
            elements=[cl.File(name=path.name, path=str(path))],
            type="system_message",
        ).send()
    except Exception:  # noqa: BLE001 - ボタンを出せなくても保存の結果は返す
        logger.warning("show_cad_viewer: could not show the download button for %s", path, exc_info=True)


def _write_atomic(data: dict, out: Path) -> None:
    """書いている途中で壊れたファイルを残さないよう、同じフォルダの一時ファイルに書いて置き換える。"""
    out.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".cad_view_", suffix=".tmp", dir=str(out.parent))
    os.close(fd)
    try:
        write_viewer_json(data, tmp)
        os.replace(tmp, out)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _register_file(path: Path, description: str) -> str:
    """path を @N に登録し、その @N（登録できなければパスそのもの）を返す。"""
    return next(iter(_register_path_memory([str(path)], description=description)), str(path))


# ゼブラ・曲率のデータ（細かい三角形と法線・主曲率）を、開くときではなくビューアで初めて選んだときに作れる形式（B-rep）。
# STL は表示用の三角形のまま求める（細かく分け直さない）ので、開くときに作る。
_DEFERRED_ANALYSIS_FORMATS = ("STEP", "IGES", "BREP", "BIN")


def _defer_analysis(fmt: str, options: dict[str, Any]) -> bool:
    """このファイルのゼブラ・曲率のデータを、開くときに作らずにビューアで選んだときに作るか（[cad_viewer] surface_analysis_on_open）。

    部品の多いアセンブリでは、ゼブラ用の細かい三角形（analysis_angular_deflection_deg）と頂点ごとの法線・主曲率が開く時間の
    大半になる（三角形が表示用の数倍〜十倍になり、穴の検出・ビューア用データの書き出し・ブラウザへの転送もそれに比例する）。
    前の版と比べる（compare_with）ときは、比べた結果と一緒に作り直す手間を避けて開くときに作る。
    """
    return (
        fmt in _DEFERRED_ANALYSIS_FORMATS
        and bool(options.get("surface_analysis"))
        and not options.get("compare_with")
        and not _setting("cad_viewer_surface_analysis_on_open", False)
    )


async def _viewer_data_from_file(
    file_path: str, compare_with: str = "", *, defer_analysis: bool = False, overrides: dict[str, Any] | None = None
) -> tuple[dict, Path, list[str]] | str:
    """CAD ファイル（またはビューア用データ）をビューア用データにする（キャッシュがあれば使う）。

    defer_analysis: 後回しにできる形式（_defer_analysis）なら、ゼブラ・曲率のデータを作らずに開き、data["analysisDeferred"] を
        付ける（ビューアで選んだときに surface_analysis_viewer_data が作る）。
    overrides: 変換の設定（_options）に上書きする値。
    """
    path, err = _resolve_input_path(file_path)
    if path is None:
        return f"Error: {err}"
    if not path.is_file():
        return f"Error: the file does not exist: {path}"
    fmt = format_of(path)
    if fmt is None:
        return f"Error: unsupported file type {path.suffix!r}. Supported: {supported_extensions_text()}"
    if fmt == "VIEWER_JSON":
        # 数十 MB になりうるので、イベントループを止めないようスレッドで読む。
        data = await asyncio.to_thread(_read_viewer_json, path)
        if isinstance(data, str):
            return data
        if data.get("topologyDeferred"):
            # 開いた直後の（穴・外周を求める前の）データを保存したもの。元のファイル・キャッシュは書き換えない。
            data["topologyDeferred"] = True
        bad = await asyncio.to_thread(_source_path_error, data)
        if bad:
            # 「保存」は元の形のファイルを読み直して書き出すので、読めないファイルを指すデータは開かない。
            return f"Error: {bad}"
        if compare_with:
            # ビューア用データは形を作り直さないので比べられない。元の形のファイルを file_path に渡させる。
            src = (data.get("source") or {}).get("path")
            hint = f" (file_path={src})" if src else ""
            return f"Error: compare_with needs the model itself: pass the model file{hint} or the code, not viewer data, as the new version."
        # 前に比べたときの結果は出し直さない（今回は比べていない）。
        data.pop("diff", None)
        if not defer_analysis and data.get("topologyDeferred"):
            await _complete_topology(data, path)
            # 位置合わせ・偏差（_attach_comparisons）はファイルの方を読むので、そろったデータを別のファイルに書く。
            completed = _new_data_path(_resolve_exec_workdir())
            try:
                await asyncio.to_thread(_write_atomic, data, completed)
                path = completed
            except OSError:
                logger.warning("show_cad_viewer: could not write the viewer data with the holes", exc_info=True)
        return data, path, []
    if compare_with and fmt not in _COMPARABLE_FORMATS:
        # STL・DXF は B-rep が無く比べられない（黙って diff の無い結果を返すと、比べたと思われる）。
        return f"Error: compare_with needs a STEP/IGES/BREP/BIN model as the new version (got {fmt}; STL and DXF cannot be compared)."

    workdir = _resolve_exec_workdir()
    out = _new_data_path(workdir)
    options = {**_options(compare_with), **(overrides or {})}
    deferred = defer_analysis and _defer_analysis(fmt, options)
    if deferred:
        options["surface_analysis"] = False
    if defer_analysis and not compare_with and fmt in _DEFERRED_ANALYSIS_FORMATS:
        # 穴・外周等も、面の多い CAD では開いた後に求める（_complete_topology）。
        options["defer_topology_faces"] = _DEFER_TOPOLOGY_FACES
    made = await _convert_file(path, out, options, workdir)
    if deferred and not isinstance(made, str):
        made[0]["analysisDeferred"] = True
    return made


async def _convert_file(path: Path, out: Path, options: dict[str, Any], workdir: Path) -> tuple[dict, Path, list[str]] | str:
    """CAD ファイルを options の設定でビューア用データ（out）にする。同じファイル・設定のものがキャッシュにあれば写して使う。"""
    cache_dir, cache_bytes = _cache_settings()
    # キーは compare_with のビューア用データ（数十 MB になりうる）を読んで作るので、イベントループを止めないようスレッドで。
    key = await asyncio.to_thread(viewer_cache.cache_key, path, options, _state._SCRIPT_PYTHON) if cache_bytes > 0 else None
    cached = await asyncio.to_thread(viewer_cache.lookup, cache_dir, key) if key else None
    if cached is not None:
        # 前に同じファイルを同じ設定で作ったビューア用データを写して使う（会話ごとに別のファイルにして、
        # 色・表示の変更の自動保存がキャッシュや他の会話のデータを書き換えないようにする）。
        try:
            await asyncio.to_thread(shutil.copyfile, cached, out)
            made = await asyncio.to_thread(_load_data, out)
            if not isinstance(made, str):
                _mark_deferred_topology(made[0], key)
                logger.info("show_cad_viewer: used the cached viewer data for %s", path.name)
                return made
        except OSError:
            logger.warning("show_cad_viewer: could not use the cached viewer data %s", cached, exc_info=True)
        out.unlink(missing_ok=True)
    cmd = [_state._SCRIPT_PYTHON, str(_RUN_CAD), "--file", str(path), "--out", str(out), "--options", json.dumps(options)]
    started = time.monotonic()
    stdout: list[str] = []
    failed = await _run(cmd, workdir, stdout)
    if failed:
        return failed
    times = next((line.partition(" ")[2] for line in "".join(stdout).splitlines() if line.startswith(TIMING_MARKER)), "")
    logger.info("show_cad_viewer: converted a %.1f MB file in %.1f s (seconds per step: %s)", path.stat().st_size / 1e6, time.monotonic() - started, times)
    made = await asyncio.to_thread(_load_data, out)
    if key and not isinstance(made, str):
        await asyncio.to_thread(viewer_cache.store, cache_dir, key, out, cache_bytes)
    if not isinstance(made, str):
        _mark_deferred_topology(made[0], key)
    return made


def _mark_deferred_topology(data: dict, key: str | None) -> None:
    """穴・外周を後から求める（_complete_topology）データに、求めた後で置き換えるキャッシュのキーを覚えさせる。"""
    if data.get("topologyDeferred"):
        data["topologyDeferred"] = {"cache_key": key}


def _cache_settings() -> tuple[Path, int]:
    """ビューア用データのキャッシュの置き場と上限（バイト。0 以下なら使わない）。"""
    configured = _setting("cad_viewer_cache_dir", None)
    if configured:
        cache_dir = Path(configured)
    else:
        # 設定が無いとき（テスト等）は default_workdir の親（既定の common_data_dir）の下。
        cache_dir = _state._DEFAULT_WORKDIR.parent / "cad_cache"
    return cache_dir, int(_setting("cad_viewer_cache_max_mb", 2048)) * 1024 * 1024


async def _viewer_data_from_code(code: str, compare_with: str = "") -> tuple[dict, Path, list[str]] | str:
    if not _state._CODE_EXEC_ENABLED:
        return "Error: running Python code generated by the LLM is disabled in config.ini ([scripts] code_execution_enabled=false). Pass a CAD file as file_path instead."
    if not cl.user_session.get("plan_approved"):
        # 開くときに確かめているが、開いた後で承認が取り消された（lock_plan_mode 等）ときのため。
        logger.info("show_cad_viewer: code blocked because the plan is not approved")
        return _VIEWER_NOT_APPROVED
    from ..cad.run_cad import CODE_EPILOGUE, CODE_PROLOGUE

    workdir = _resolve_exec_workdir()
    out = _new_data_path(workdir)
    try:
        before = {p: p.stat().st_mtime for p in workdir.iterdir() if p.is_file()}
    except OSError:
        before = {}
    try:
        roots, display_roots = _exec_guard_roots()
        guard = _python_fs_guard_preamble(roots, tmp_dir_roots=_tmp_dir_parents(workdir.parent), display_roots=display_roots)
        script = (
            guard
            + CODE_PROLOGUE.format(src_root=str(_state._SRC_DIR.parent))
            + code
            + "\n"
            + CODE_EPILOGUE.format(out_path=str(out), options=_options(compare_with))
        )
        tmp = tempfile.NamedTemporaryFile(mode="w", suffix=".py", dir=str(workdir), delete=False, encoding="utf-8")
        tmp.write(script)
        tmp.close()
        script_path = Path(tmp.name)
    except OSError as e:
        return f"Error: could not create a temporary file: {e}"
    try:
        failed = await _run([_state._SCRIPT_PYTHON, str(script_path)], workdir)
    finally:
        script_path.unlink(missing_ok=True)
    # ビューア用データ自体は「コードが作ったファイル」に数えない（今の更新時刻を実行前の値として渡す）。
    # 「保存」で書き出すために残す形の BREP（run_cad.py）も同じ。
    for own in (out, out.with_suffix(".brep")):
        if own.exists():
            before[own] = own.stat().st_mtime
    note = _register_exec_output_files(workdir, before, cl.user_session.get("thread_id") or "_no_session")
    if failed:
        return failed + (f"\n{note}" if note else "")
    made = await asyncio.to_thread(_load_data, out)
    if isinstance(made, str):
        return made
    data, data_path, notes = made
    if note:
        notes.append(note)
    return data, data_path, notes


def _new_data_path(workdir: Path, prefix: str = "cad_view") -> Path:
    return workdir / f"{prefix}_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}.json"


def _subprocess_timeout() -> float | None:
    """ビューアの変換・書き出し（サブプロセス）を打ち切る秒数。

    3D ビューア専用のタイムアウト（[cad_viewer] timeout_seconds）を、開くまで（変換）にも使う。[scripts] timeout
    （コードの実行の上限。既定 300 秒）のままだと、重いデータがビューアを開く前に打ち切られるため。ただし
    [scripts] timeout より短くはしない。timeout_seconds が 0 以下（無期限）なら打ち切らない。
    """
    seconds = int(_setting("show_cad_viewer_timeout_seconds", 43200))
    if seconds <= 0:
        return None
    return float(max(seconds, _state._SCRIPT_TIMEOUT))


async def _run(cmd: list[str], workdir: Path, stdout_sink: list[str] | None = None) -> str | None:
    """サブプロセスを動かす。失敗したら LLM へ返すエラー文、成功したら None。

    stdout_sink を渡すと、成功したときの標準出力をそこへ足す（書き出しの注意書きを読むため）。
    """
    env = _subprocess_env()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    logger.info("show_cad_viewer: running %s", cmd[1])
    limit = _subprocess_timeout()
    started: list[subprocess.Popen] = []
    try:
        proc = await asyncio.to_thread(
            run_with_timeout, cmd, cwd=str(workdir), env=env, timeout=limit, on_start=started.append
        )
    except asyncio.CancelledError:
        # 取り消された（同時に読んでいた ① が読めなかった等）ときは、スレッドを待たずにプロセスごと止める
        # （止めないと結果を使わない重い変換が裏で動き続け、[cad_viewer] parallel_loads を超えて CPU・メモリーを使う）。
        for p in started:
            kill_process_tree(p.pid)
            try:
                p.kill()
            except OSError:
                pass
        raise
    except subprocess.TimeoutExpired:
        return (
            f"Error: making the 3D model timed out after {limit:g} seconds "
            "(for large models, raise [cad_viewer] timeout_seconds in config.ini, or lower [cad_viewer] max_triangles)."
        )
    except OSError as e:
        return f"Error: could not start making the 3D model: {e}"
    if proc.returncode == 0:
        if stdout_sink is not None:
            stdout_sink.append(proc.stdout or "")
        return None
    parts = [f"Error: making the 3D model failed (exit code {proc.returncode})."]
    if proc.stderr and proc.stderr.strip():
        parts.append(f"[stderr]\n{_tail(proc.stderr)}")
    if proc.stdout and proc.stdout.strip():
        parts.append(f"[stdout]\n{_tail(proc.stdout)}")
    return "\n".join(parts)


def _load_data(out: Path) -> tuple[dict, Path, list[str]] | str:
    try:
        return fastjson.loads(out.read_bytes()), out, []
    except (OSError, ValueError) as e:
        return f"Error: the 3D model data was not written: {e}"


def _available_kinds(data: dict, select: list[str] | None) -> list[str]:
    """モデルが持っていて、select で許された種類（ビューアに出す順）。"""
    wanted = set(select) if select else set(_ALL_KINDS)
    has = {
        "face": bool(data.get("faces")),
        "edge": bool(data.get("edgeList")),
        "vertex": bool(data.get("vertexList")),
        "part": len(data.get("parts") or []) >= 2,
        "hole": bool(data.get("holeList")),
        "outer": bool(data.get("outerList")),
    }
    return [k for k in _ALL_KINDS if k in wanted and has[k]]


def _valid_selection(data: dict, kinds: list[str], selected: Any) -> list[tuple[str, int]]:
    """ブラウザから来た選択のうち、正しいものだけを (種類, ID) で返す（重複は除く）。"""
    out: list[tuple[str, int]] = []
    # 全選択では数十万件になりうるので、重複は集合で見る（リストを探すと件数の 2 乗の時間がかかり、
    # イベントループ上で呼ぶのでサーバー全体が止まる）。
    seen: set[tuple[str, int]] = set()
    counts = {k: len(data.get(_LIST_KEYS[k]) or []) for k in kinds if k in _LIST_KEYS}
    for s in selected if isinstance(selected, list) else []:
        if not isinstance(s, dict) or s.get("model") not in (None, 0):
            continue
        kind, eid = s.get("kind"), s.get("id")
        if kind not in counts or not isinstance(eid, int) or isinstance(eid, bool):
            continue
        key = (kind, eid)
        if 0 <= eid < counts[kind] and key not in seen:
            seen.add(key)
            out.append(key)
    return out


def _valid_compare_selection(data: dict, kinds: list[str], selected: Any) -> list[tuple[int, str, int]]:
    """ブラウザから来た選択のうち、比較モデル（model 1〜3 = ②③④）の要素の正しいものだけを (モデル, 種類, ID) で返す。"""
    entries = _comparison_entries(data)
    out: list[tuple[int, str, int]] = []
    seen: set[tuple[int, str, int]] = set()
    for s in selected if isinstance(selected, list) else []:
        if not isinstance(s, dict):
            continue
        model, kind, eid = s.get("model"), s.get("kind"), s.get("id")
        if not isinstance(model, int) or isinstance(model, bool) or not 1 <= model <= len(entries):
            continue
        entry = entries[model - 1]
        if kind not in kinds or kind not in _LIST_KEYS or entry.get("error") or not isinstance(eid, int) or isinstance(eid, bool):
            continue
        key = (model, kind, eid)
        if 0 <= eid < len(entry.get(_LIST_KEYS[kind]) or []) and key not in seen:
            seen.add(key)
            out.append(key)
    return out


def _valid_color_map(raw: Any, count: int) -> dict[str, str | None] | None:
    """{ID の文字列: "#rrggbb" か null}（範囲外の ID・形の違う値は捨てる）。dict でなければ None。"""
    if not isinstance(raw, dict):
        return None
    out: dict[str, str | None] = {}
    for k, v in raw.items():
        try:
            eid = int(k)
        except (TypeError, ValueError):
            continue
        if 0 <= eid < count and (v is None or (isinstance(v, str) and _HEX_COLOR.fullmatch(v))):
            out[str(eid)] = v.lower() if v else None
    return out


def _valid_history(data: dict, raw: Any) -> dict[str, Any] | None:
    """ビューアの「元に戻す」「やり直す」の履歴（frontend の editHistory.ts の CadSavedHistory）。

    中身はビューアだけが使うが、ビューア用データに書くので形と大きさを確かめる。おかしければ履歴を捨てる
    （開き直したときに前の操作まで戻れなくなるだけで、今の状態は変わらない）。
    """
    # ensure_ascii=False: frontend は JSON.stringify の文字数で上限を守るので、日本語を \uXXXX（6 文字）で数えない。
    if not isinstance(raw, dict) or len(json.dumps(raw, ensure_ascii=False, separators=(",", ":"))) > _HISTORY_MAX_CHARS:
        return None
    n_faces = len(data.get("faces") or [])
    n_parts = len(data.get("parts") or [])

    def edit(item: Any) -> dict[str, Any] | None:
        if not isinstance(item, dict) or not isinstance(item.get("colors"), dict):
            return None
        faces = _valid_color_map(item["colors"].get("faces"), n_faces)
        parts = _valid_color_map(item["colors"].get("parts"), n_parts)
        hidden = item.get("hiddenParts")
        vis = item.get("visible")
        if faces is None or parts is None or not isinstance(hidden, list) or not isinstance(vis, dict):
            return None
        return {
            "colors": {"faces": faces, "parts": parts},
            "hiddenParts": sorted({p for p in hidden if isinstance(p, int) and not isinstance(p, bool) and 0 <= p < n_parts}),
            "visible": {k: vis.get(k) is not False for k in ("face", "edge", "vertex")},
            "attributes": _valid_attributes(data, item.get("attributes")),
        }

    past, future, base = raw.get("past"), raw.get("future"), raw.get("base")
    if not isinstance(past, list) or not isinstance(future, list) or not isinstance(base, dict):
        return None
    if len(past) > _HISTORY_MAX_STEPS or len(future) > _HISTORY_MAX_STEPS:
        return None
    past_edits = [edit(i) for i in past]
    future_edits = [edit(i) for i in future]
    base_faces = _valid_color_map(base.get("faces"), n_faces)
    base_parts = _valid_color_map(base.get("parts"), n_parts)
    if None in past_edits or None in future_edits or base_faces is None or base_parts is None or not (past_edits or future_edits):
        return None
    return {
        "past": past_edits,
        "future": future_edits,
        "base": {"faces": base_faces, "parts": base_parts, "attributes": _valid_attributes(data, base.get("attributes"), keep_unchanged=True)},
    }


def _valid_colors(data: dict, colors: Any) -> list[dict[str, Any]]:
    """ブラウザから来た色の変更（{"faces": {ID: "#rrggbb" か null}, "parts": {...}}）のうち、正しいものを
    [{"kind", "id", "from", "to"}] で返す。from は元の色（無ければ None）。to が None は「色なしに戻す」
    （自動保存したデータを開き直して「元に戻す」で、色の無かった元の状態へ戻したとき）。"""
    out: list[dict[str, Any]] = []
    if not isinstance(colors, dict):
        return out
    # 色を変えた部品。その部品の面で元と同じ色の上書きは捨てない（ビューアは面の上書きを部品の色より優先して
    # 描くので、捨てると保存した面が部品の色になり、画面と食い違う）。
    part_list = data.get("parts") or []
    raw_parts = colors.get("parts") if isinstance(colors.get("parts"), dict) else {}
    recolored_parts: set[int] = set()
    for sid, hex_color in raw_parts.items():
        try:
            pid = int(sid)
        except (TypeError, ValueError):
            continue
        valid = hex_color is None or (isinstance(hex_color, str) and _HEX_COLOR.fullmatch(hex_color))
        if valid and 0 <= pid < len(part_list) and (part_list[pid].get("color") or "").lower() != (hex_color or "").lower():
            recolored_parts.add(pid)
    for key, kind in (("faces", "face"), ("parts", "part")):
        items = data.get(_LIST_KEYS[kind]) or []
        changes = colors.get(key)
        for sid, hex_color in (changes.items() if isinstance(changes, dict) else []):
            try:
                eid = int(sid)
            except (TypeError, ValueError):
                continue
            if not (0 <= eid < len(items)) or not (hex_color is None or (isinstance(hex_color, str) and _HEX_COLOR.fullmatch(hex_color))):
                continue
            before = items[eid].get("color")
            if (before or "").lower() == (hex_color or "").lower():
                part = items[eid].get("part") if kind == "face" else None
                if not (isinstance(part, int) and part in recolored_parts):
                    continue
            out.append({"kind": kind, "id": eid, "from": before, "to": hex_color.lower() if hex_color else None})
    out.sort(key=lambda c: (c["kind"], c["id"]))
    return out


# ビューアから受け取る属性の編集の上限（1 製品の行数・名前と値の文字数）。
_ATTR_MAX_ROWS = 200
_ATTR_MAX_NAME = 200
_ATTR_MAX_VALUE = 2000
# 数の属性の型（length_measure 等。STEP の本文にそのまま書くので英字と _ だけ）。
_ATTR_TYPE = re.compile(r"[A-Za-z][A-Za-z_]{0,59}")


def _valid_attributes(data: dict, raw: Any, keep_unchanged: bool = False) -> dict[str, list[dict[str, Any]]]:
    """ブラウザから来た STEP の属性の編集（{製品名: [{name, value, type?}]}）のうち、正しいもので、元と違うもの
    （keep_unchanged なら元と同じものも。「元に戻す」の履歴の base は元の属性そのものなので）。"""
    products = {p.get("name"): p for p in (data.get("step") or {}).get("products") or [] if p.get("name")}
    out: dict[str, list[dict[str, Any]]] = {}
    if not isinstance(raw, dict):
        return out
    for name, rows in raw.items():
        if name not in products or not isinstance(rows, list):
            continue
        clean: list[dict[str, Any]] = []
        for row in rows[:_ATTR_MAX_ROWS]:
            if not isinstance(row, dict) or not isinstance(row.get("name"), str) or not row["name"].strip():
                continue
            value = row.get("value")
            if isinstance(value, bool) or not isinstance(value, (str, int, float)) and value is not None:
                continue
            if isinstance(value, str):
                value = value[:_ATTR_MAX_VALUE]
            item: dict[str, Any] = {"name": row["name"].strip()[:_ATTR_MAX_NAME], "value": value}
            if isinstance(row.get("type"), str) and isinstance(value, (int, float)) and _ATTR_TYPE.fullmatch(row["type"]):
                item["type"] = row["type"]
            if isinstance(row.get("group"), str) and row["group"]:
                item["group"] = row["group"][:_ATTR_MAX_NAME]
            clean.append(item)
        if keep_unchanged or clean != list(products[name].get("attributes") or []):
            out[name] = clean
    return out


def _attribute_changes(data: dict, edits: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """属性の編集を、名前ごとの {product, name, from, to}（追加は from null、削除は to null）にする。"""
    products = {p.get("name"): p for p in (data.get("step") or {}).get("products") or []}
    changes: list[dict[str, Any]] = []
    for prod, rows in edits.items():
        before = {a.get("name"): a.get("value") for a in products.get(prod, {}).get("attributes") or []}
        after = {a["name"]: a.get("value") for a in rows}
        for key in [*before, *[k for k in after if k not in before]]:
            if before.get(key, None) != after.get(key, None) or (key in before) != (key in after):
                changes.append({"product": prod, "name": key, "from": before.get(key), "to": after.get(key) if key in after else None})
    return changes


def _valid_message(message: Any) -> str:
    """ビューアの指示欄の文字列（無ければ空、長すぎれば切る）。"""
    return message.strip()[:_MESSAGE_MAX_CHARS] if isinstance(message, str) else ""


def _measure_number(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    f = float(v)
    if f != f or f in (float("inf"), float("-inf")):
        return None
    r = round(f, 6)
    return 0.0 if r == 0 else r


def _measure_vec(v: Any) -> list[float] | None:
    if not isinstance(v, list) or len(v) != 3:
        return None
    out = [_measure_number(x) for x in v]
    return None if any(x is None for x in out) else out  # type: ignore[return-value]


def _measure_item(data: dict, v: Any) -> dict[str, Any] | None:
    """計測に使った要素の参照 {kind, id}（モデルに無い要素なら None）。"""
    if not isinstance(v, dict):
        return None
    kind, eid, model = v.get("kind"), v.get("id"), v.get("model")
    if kind == "section":
        # 断面の切り口の線の上の点（要素ではないので id は無い）。
        if isinstance(model, int) and not isinstance(model, bool) and 1 <= model <= len(_MARKS):
            return {"model": _MARKS[model - 1], "kind": "section_line"}
        return {"kind": "section_line"}
    if kind not in _LIST_KEYS or isinstance(eid, bool) or not isinstance(eid, int):
        return None
    if isinstance(model, int) and not isinstance(model, bool) and model > 0:
        # 比較モデル（②③④）の要素。
        entries = _comparison_entries(data)
        entry = entries[model - 1] if model <= len(entries) else {}
        ok = not entry.get("error") and 0 <= eid < len(entry.get(_LIST_KEYS[kind]) or [])
        return {"model": _MARKS[model - 1], "kind": kind, "id": eid} if ok else None
    return {"kind": kind, "id": eid} if 0 <= eid < len(data.get(_LIST_KEYS[kind]) or []) else None


def _valid_measurements(data: dict, raw: Any) -> list[dict[str, Any]]:
    """ビューアで測った結果（座標・R・距離・平面どうし・3 点円弧）。種類ごとに決めた項目だけを、形を確かめて受け取る。"""
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for m in raw[:_MEASUREMENTS_MAX]:
        if not isinstance(m, dict) or m.get("type") not in _MEASURE_FIELDS:
            continue
        fields = _MEASURE_FIELDS[m["type"]]
        item: dict[str, Any] = {"type": m["type"]}
        for k in fields.get("num", ()):
            if (n := _measure_number(m.get(k))) is not None:
                item[k] = n
        for k in fields.get("vec", ()):
            if (vec := _measure_vec(m.get(k))) is not None:
                item[k] = vec
        if any(k not in item for k in fields["value"]):
            continue
        for k in fields.get("text", ()):
            if isinstance(m.get(k), str) and m[k]:
                item[k] = m[k][:40]
        for k in fields.get("points", ()):
            pts = [_measure_vec(p) for p in m.get(k)] if isinstance(m.get(k), list) else []
            if pts and len(pts) <= 3 and all(p is not None for p in pts):
                item[k] = pts
        for k in fields.get("items", ()):
            if isinstance(m.get(k), list) and len(m[k]) <= 3:
                item[k] = [_measure_item(data, s) for s in m[k]]
        for k in fields.get("item", ()):
            if (ref := _measure_item(data, m.get(k))) is not None:
                item[k] = ref
        for k in fields.get("flag", ()):
            if isinstance(m.get(k), bool):
                item[k] = m[k]
        out.append(item)
    return out


def _valid_local_axis(data: dict, raw: Any, raw_def: Any = None) -> dict[str, Any] | None:
    """ビューアで「座標系」に選んでいたローカル AXIS。選んでいなければ None。

    raw は ① のビューア用データの localAxes の ID。比較モデル（②③④）の中の線で決まる座標系のときは、ビューアが
    ① の座標に動かしたもの（raw_def。model = 1..3、sourceId = そのモデルの localAxes の ID）も送ってくる。
    """

    def is_vec(v: Any) -> bool:
        return isinstance(v, list) and len(v) == 3 and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in v)

    if isinstance(raw_def, dict):
        model = raw_def.get("model")
        entries = _comparison_entries(data)
        if (
            isinstance(model, int)
            and not isinstance(model, bool)
            and 1 <= model <= len(entries)
            and all(is_vec(raw_def.get(k)) for k in ("origin", "x", "y", "z"))
        ):
            axis: dict[str, Any] = {k: [float(x) for x in raw_def[k]] for k in ("origin", "x", "y", "z")}
            source_id = raw_def.get("sourceId")
            axis["id"] = source_id if isinstance(source_id, int) and not isinstance(source_id, bool) else None
            axis["model"] = _MARKS[model - 1]
            for k in ("rightHanded", "orthogonalityErrorDeg"):
                if isinstance(raw_def.get(k), (bool, int, float)):
                    axis[k] = raw_def[k]
            return axis
    if isinstance(raw, bool) or not isinstance(raw, int):
        return None
    axes = data.get("localAxes") or []
    axis = axes[raw] if 0 <= raw < len(axes) else None
    if not isinstance(axis, dict) or not all(is_vec(axis.get(k)) for k in ("origin", "x", "y", "z")):
        return None
    return axis


def _with_local(item: dict[str, Any], axis: dict[str, Any] | None) -> dict[str, Any]:
    """item の点・向き（_LOCAL_POINT_KEYS・_LOCAL_VECTOR_KEYS）をローカル座標にしたものを item["local"] に添える。"""
    if axis is None:
        return item

    def is_vec(v: Any) -> bool:
        return isinstance(v, list) and len(v) == 3 and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in v)

    local: dict[str, Any] = {}
    for k in _LOCAL_POINT_KEYS:
        if is_vec(item.get(k)):
            local[k] = to_local_point(axis, item[k])
    for k in _LOCAL_VECTOR_KEYS:
        if is_vec(item.get(k)):
            local[k] = to_local_vector(axis, item[k])
    pts = item.get("points")
    if isinstance(pts, list) and pts and all(is_vec(p) for p in pts):
        local["points"] = [to_local_point(axis, p) for p in pts]
    return {**item, "local": local} if local else item


def _local_axis_summary(axis: dict[str, Any]) -> dict[str, Any]:
    out = {k: axis.get(k) for k in ("id", "origin", "x", "y", "z", "rightHanded", "orthogonalityErrorDeg", "edges") if k in axis}
    if axis.get("model"):
        # 比較モデル（②③④）の中の線で決まる座標系。原点・向きは ① の座標（位置合わせ後の位置）に動かしてある。
        out["model"] = axis["model"]
        out["model_note"] = (
            f"The three lines are in the compared model {axis['model']} (id is its local axis ID there); origin and x, y, z "
            "are moved into the world coordinates of the base model ① with its current alignment."
        )
    out["note"] = (
        "The user viewed the model in this local coordinate system (local AXIS: three perpendicular lines found in the model; "
        "origin and the unit vectors x, y, z are in world coordinates). local = [x·(p - origin), y·(p - origin), z·(p - origin)] "
        "for a point p, and [x·v, y·v, z·v] for a direction v. Selected elements and measurements also carry 'local' with "
        "their points and directions in this system. Use the local values when the user speaks in local coordinates; CadQuery "
        "code still works in world coordinates."
    )
    if axis.get("rightHanded") is False:
        out["warning"] = "The three lines form a left-handed system (z = -(x × y)). Check the line lengths with the user."
    return out


def _echo_text(
    data: dict,
    picked: list[tuple[str, int]],
    colors: list[dict[str, Any]],
    message: str = "",
    attr_count: int = 0,
    measure_count: int = 0,
) -> str:
    """チャットに残す、利用者の答えの短い文。指示は省かずに後ろへ付ける。

    この文はユーザー発言として会話に保存され、スレッドを再開すると LLM の文脈にも入るので、選んだ要素は
    種類ごとの件数だけにする（一つずつの ID・情報は選択結果の JSON にある）。
    """
    counts = [
        t("cad.count", kind=t(f"cad.kind.{k}"), count=n) for k in _ALL_KINDS if (n := sum(1 for kind, _ in picked if kind == k))
    ]
    text = t("cad.selected_summary", items=t("list.separator").join(counts)) if counts else t("ask.none_selected")
    if colors:
        text += f" / {t('cad.color_changes', count=len(colors))}"
    if attr_count:
        text += f" / {t('cad.attribute_changes', count=attr_count)}"
    if measure_count:
        text += f" / {t('cad.measurements', count=measure_count)}"
    if message:
        text += f"\n\n{message}"
    return text


async def _ask_selection(
    question: str,
    data: dict,
    kinds: list[str],
    save_id: str = "",
    data_id: str = "",
    can_align: bool = False,
    initial_kind: str = "",
    delegate: _ViewerAiTask | None = None,
    reopen: _Reopen | None = None,
) -> tuple[dict[str, Any], list[tuple[str, int]], list[dict[str, Any]], str] | str:
    delegate = delegate or _ViewerAiTask()
    reopen = reopen or _Reopen()
    ai_enabled = bool(_setting("cad_viewer_ai_enabled", True)) and bool(save_id)
    # 3D ビューア専用のタイムアウト（[cad_viewer] timeout_seconds）。ビューアを閉じずにブラウザを閉じると、
    # 会話の生成がこの秒数まで待ち続けるので、既定は有限にしてある。
    seconds = int(_setting("show_cad_viewer_timeout_seconds", 43200))
    timeout = _resolve_ask_timeout(seconds)
    thread_id = cl.user_session.get("thread_id") or "_no_session"

    async def _factory():
        # CustomElement はセッション文脈に依存するため、中継時に作り直せるよう毎回ここで作る。
        element = cl.CustomElement(
            name="CadViewer",
            props={
                "question": question,
                "select": kinds,
                # 開いたときに選んでおく種類（AI の select の先頭。ボタンは select のすべて）。
                "initial_kind": initial_kind if initial_kind in kinds else kinds[0],
                # ビューア用データの本体はブラウザが GET /locohane/cad/data/{data_id} で取りに来る（_VIEWER_PACKAGES）。
                "data_id": data_id,
                "save_id": save_id,
                # 指示付きで確定したときに撮る画面の長辺（0 以下なら撮らない）。
                "screenshot_long_side": _screenshot_long_side(),
                # 穴にマウスを乗せたとき、同じ向きとしてまとめる法線の角度差の既定値（度。ビューアで変えられる）。
                "hole_normal_angle_deg": float(_setting("cad_viewer_hole_normal_angle_deg", 3.0)),
                # 穴をまとめるときの穴サイズ誤差の既定値（モデルの単位。0 以下なら初めは条件を外す）。
                "hole_size_tolerance": float(_setting("cad_viewer_hole_size_tolerance", 0.3)),
                # 「連続面」で隣の面へ広げる境目の折れ角の上限の既定値（度。0 以下なら初めは条件を外す）。
                "connected_face_angle_deg": float(_setting("cad_viewer_connected_face_angle_deg", 0.0)),
                # 「縫合」の欄の初めの値（モデルの単位）。
                "sew_tolerance": float(_setting("cad_viewer_sew_tolerance", 0.5)),
                # 待つ秒数（0 = 無期限）。ビューアは残りが少なくなったら残り時間を出す（出し直したときはそこから数える）。
                "timeout_seconds": max(0, seconds),
                # 基準モデルとの位置合わせをビューアからやり直せるか（app.py の cad_viewer_align）と、偏差の公差の既定値。
                "can_align": can_align,
                "deviation_tolerance": _initial_tolerance(data),
                # 点のデータムの当て面の半径の既定値（モデルの単位。0 ならビューアが基準モデルの大きさから決める）。
                "datum_pad_radius": float(_setting("cad_viewer_datum_pad_radius", 5.0)),
                # 基準穴の縁の当てはめ（縁の位置の係数・使う点）の初めの値（[cad_viewer] datum_hole_edge_fit・datum_hole_edge_sigma）。
                "datum_hole_edge_fit": _hole_edge_settings(None, None)[0],
                "datum_hole_edge_sigma": _hole_edge_settings(None, None)[1],
                # 「保存」の STEP のバージョンの初めの値（[cad_viewer] step_write_schema。auto は元と同じ、元が STEP でない・版が分からなければ AP214）。
                "step_write_schema": _step_schema(None),
                # 右のパネルの AI（app.py の cad_viewer_ai）を出すか、1 回の指示で「操作 → 結果を見る」を繰り返す上限。
                "ai_enabled": ai_enabled,
                # 1 回の指示で AI を呼ぶ周回の上限（[cad_viewer] max_iterations。サブエージェントの ReAct ループの 1 周と同じ数え方）。
                "ai_max_rounds": max(1, int(_setting("cad_viewer_max_iterations", 100) or 1)),
                # メインの AI が任せた指示（開いたらすぐ右のパネルの AI が実行する）と、終わったら結果を返すよう利用者に確かめるか。
                **(
                    {"ai_instruction": delegate.instruction, "ai_return_result": delegate.return_result}
                    if ai_enabled and delegate.instruction
                    else {}
                ),
                # 開き直したビューア: 前のビューアから続けるやり取りと、「前のモデル」で戻れるか。
                **({"ai_carry": reopen.ai_carry, "ai_note": reopen.ai_note} if ai_enabled and reopen.ai_carry else {}),
                **({"can_go_back": True} if reopen.previous else {}),
            },
        )
        ask_message = cl.AskElementMessage(content=question, element=element, timeout=timeout)
        res = await ask_message.send()
        # ビューアは回答待ちの間しか描かれず、後から見返す用途も無い（データ ID もこの後すぐ使えなくなる）ので、
        # 答え（時間切れを含む）を受け取ったら消す。
        try:
            await element.remove()
        except Exception:  # noqa: BLE001 - 後片付けの失敗でツールの結果を失わせない
            logger.warning("Could not remove the 3D viewer element", exc_info=True)
        # ① と比較モデルの入れ替え・別のモデルを開く（すぐ開き直す）は、閉じたとは出さない。
        # （0 = ② と False を取り違えないよう、型で見分ける。）
        swap_raw = res.get("swap_models") if isinstance(res, dict) else None
        is_swap = swap_raw is True or (isinstance(swap_raw, int) and not isinstance(swap_raw, bool)) or isinstance(swap_raw, list)
        is_open = isinstance(res, dict) and isinstance(res.get("open_model"), str)
        if res is not None and not is_swap and not is_open:
            if res.get("submitted", True):
                try:
                    answer = _echo_text(
                        data,
                        _valid_selection(data, kinds, res.get("selected"))
                        + [(k, i) for _m, k, i in _valid_compare_selection(data, kinds, res.get("selected"))],
                        _valid_colors(data, res.get("colors")),
                        _valid_message(res.get("message")),
                        len(_attribute_changes(data, _valid_attributes(data, res.get("attributes")))),
                        len(_valid_measurements(data, res.get("measurements"))),
                    )
                except Exception:  # noqa: BLE001 - LLM が書いた・手で編集した JSON で落とさない（答えの表示だけ簡単にする）
                    logger.warning("show_cad_viewer: could not summarize the viewer's answer", exc_info=True)
                    answer = t("ask.confirmed")
            else:
                answer = t("ask.cancel")
            await _echo_ask_answer(ask_message, question, answer)
        return res

    async with ask_turn(thread_id):
        res = await _ask_with_cross_session_relay(thread_id, _factory, timeout)
    if res is None:
        return ASK_TIMEOUT_MESSAGE
    if not isinstance(res, dict):
        return "Error: the viewer returned an answer in an unexpected form. The selection was lost."
    # 閉じた（submitted: false）ときも返す（色・表示の変更を自動で保存するため。選択は使わない）。
    try:
        if res.get("submitted", True):
            # 比較モデル（②③④）の要素の選択は、① の選択と分けて res に入れて渡す（_format_result が使う）。
            res = {**res, "_compare_picked": _valid_compare_selection(data, kinds, res.get("selected"))}
        return (
            res,
            _valid_selection(data, kinds, res.get("selected")) if res.get("submitted", True) else [],
            _valid_colors(data, res.get("colors")),
            _valid_message(res.get("message")),
        )
    except Exception as e:  # noqa: BLE001 - 壊れたビューア用データ（LLM が書いた JSON 等）でも Error: 文字列で返す
        logger.warning("show_cad_viewer: could not read the viewer's answer", exc_info=True)
        return f"Error: could not process the viewer's answer ({type(e).__name__}: {e}). The selection was lost."


def _holes_summary(data: dict) -> dict[str, Any]:
    """開いた形の面の中の穴（src/cad/topology.py）の要約（大きさは穴の数によらず一定）。"""
    holes = data.get("holeList") or []
    geom = data.get("holes") or {}
    groups: dict[tuple, int] = {}
    for h in holes:
        # 閉じた形の穴の口（closedShape）は形と大きさ（profile_size_fields）でまとめる。
        size = tuple(profile_size_fields(h).items()) if h.get("closedShape") else (("diameter", round(float(h.get("diameter") or 0), 2)),)
        key = (size, tuple(round(float(c), 2) + 0.0 for c in h.get("normal") or []))
        groups[key] = groups.get(key, 0) + 1
    rows = [{**dict(s), "normal": list(n), "count": c} for (s, n), c in sorted(groups.items(), key=lambda kv: (-kv[1], str(kv[0][0])))[:12]]
    out: dict[str, Any] = {
        "count": len(holes),
        "topology_tolerance": geom.get("tolerance"),
        "outer_boundaries": len(data.get("outerList") or []) or geom.get("outerLoops"),
        "groups": rows,
        "note": (
            "Holes inside the open surface / mesh: closed borders other than the outer boundary of each connected group of faces "
            "(gaps up to topology_tolerance count as connected). Each hole (kind 'hole' in the selection) has center, normal "
            "(facing the same way as the surface; faces that are not sewn may disagree on which side is the front, so treat "
            "opposite normals as the same direction), diameter (mean), area, perimeter, the faces around it and, for B-rep, its border edges. "
            "The outer boundaries (kind 'outer', one per connected group of faces) can be selected too and have the same fields. "
            "For solids and closed meshes (closedShape: true) a hole is the rim of a hole mouth on a flat face (a through hole has "
            "two, one per mouth) with its shape and size (round = diameter; rectangle / roundedRectangle = width x height "
            "(cornerRadius); polygon = sides, acrossFlats), feature (the id under features) and through, and an outer boundary is "
            "the outer border of a flat face that has hole mouths."
        ),
    }
    if geom.get("sewTolerance"):
        # ビューアの「縫合」（または [cad_viewer] sew_on_open）で、別の面どうしの離れを縫合トレランスまで閉じた。
        out["sew_tolerance"] = geom["sewTolerance"]
        out["sew_note"] = (
            "Gaps between different faces up to sew_tolerance were treated as sewn when finding holes and outer boundaries "
            "(the model file itself is not changed or sewn)."
        )
    if len(groups) > len(rows):
        out["more_groups"] = len(groups) - len(rows)
    if geom.get("openChains"):
        out["open_borders"] = geom["openChains"]
    return out


def _model_summary(data: dict) -> dict[str, Any]:
    src = data.get("source") or {}
    stats = data.get("stats") or {}
    out: dict[str, Any] = {
        "format": src.get("format", "?"),
        "source": src.get("path") or "your CadQuery code",
        "units": data.get("units", "unknown"),
        "size": (data.get("bbox") or {}).get("size", []),
        "counts": {k: v for k, v in stats.items() if k != "triangles"},
    }
    if data.get("modelDigest"):
        out["digest"] = data["modelDigest"]
    if data.get("check"):
        out["check"] = data["check"]
    if data.get("features"):
        out["features"] = summarize_features(data["features"])
    if data.get("step"):
        out["step"] = summarize_step(data["step"])
    if data.get("holeList") or data.get("outerList"):
        out["holes"] = _holes_summary(data)
    analysis = data.get("analysis") or {}
    if analysis.get("summary"):
        # ゼブラ・曲率の表示に使う主曲率の概要（凸 = 正。method は exact = B-rep の正確な値、mesh = 三角形から推定）。
        out["curvature"] = {"method": analysis.get("method"), **analysis["summary"]}
    if data.get("localAxes"):
        out["local_axes"] = [{k: a.get(k) for k in ("id", "origin", "x", "y", "z", "rightHanded")} for a in (data.get("localAxes") or [])[:5]]
        if len(data["localAxes"]) > 5:
            out["more_local_axes"] = len(data["localAxes"]) - 5
    return out


def _diff_summary(diff: dict) -> dict[str, Any]:
    """前の版との比較の概要（重ね表示用のメッシュは除く）。"""
    if diff.get("error"):
        return {"error": diff["error"]}
    out = {k: v for k, v in diff.items() if k not in ("added", "removed")}
    shown = "added" in diff or "removed" in diff
    out["overlay"] = "shown in the viewer: green = added material, red = removed material" if shown else "none"
    return out


def _id_note(data: dict) -> str:
    if (data.get("source") or {}).get("format") == "STL":
        # メッシュの数が多い（数十万〜数百万）STL で、LLM が「データにアクセスできない」「数が多くて読めない」と
        # 思い込んで断ることがあった。実際には explore サブエージェントが selection_file・STL をコードで読んで
        # 計算できるので、断らずに委譲させる。委譲は依頼が戻り値に無い値を要るときだけ（指示欄が空のまま確定した
        # ときの next_step「何もしない」と食い違わないように）。viewer_data は数百 MB になり、json_query は呼ぶたびに
        # ファイル全体を読み直すので、多くの要素を引くときは execute_python_code_readonly で 1 回だけ読ませる。
        return (
            "IDs are planar regions of the STL mesh (no CadQuery equivalent); 'meshHints' only tell which region is outermost on an axis. "
            "However many triangles the STL has (even millions), there is always a way to read it and compute from it: never assume "
            "otherwise, and never tell the user that the STL or its data cannot be read or accessed. Only when the user's request needs "
            "a value or information that is not in this result, delegate it with dispatch_agent (agent_type explore), passing "
            "selection_file, viewer_data, the STL path (model.source) and what the user asked. Tell it: selection_file is small and has "
            "the selected elements under 'selected' (read it with json_query); viewer_data has every face under 'faces' and every edge "
            "under 'edgeList' (center, normal, area / length, bbox and neighbouring elements) but can be hundreds of MB, and json_query "
            "reads the whole file again on every call, so to look up many elements, read viewer_data (or the STL triangles) once in one "
            "execute_python_code_readonly run and compute everything there."
        )
    return (
        "IDs are 0-based in CadQuery order (face i = cq.Workplane().add(shape).faces().vals()[i]; same for edges/vertices), "
        "valid only for the shape with this model digest; after the shape changes, find elements again by geometry or selectors. "
        "'selectors' are CadQuery selectors verified to pick exactly that one element. "
        "'feature' on a face names the hole or boss it belongs to (details under 'features'); "
        "'pmi' on a face or edge lists the STEP dimensions / tolerances / datums on it (details under 'pmi')."
    )



def _write_selection(
    data: dict,
    picked: list[tuple[str, int]],
    data_token: str,
    colors: list[dict[str, Any]],
    attr_changes: list[dict[str, Any]] | None = None,
    local_axis: dict[str, Any] | None = None,
    compare_picked: list[tuple[int, str, int]] | None = None,
) -> Path:
    """選んだ要素の詳しい情報（ジオメトリ全部）と色の変更を、そのセッションの `_tmp_` フォルダの JSON に書く。

    比較モデル（②③④）の上で選んだ要素は "model" を付けて同じ "selected" に並べる（座標はそのモデル自身の座標）。
    """
    path = _new_data_path(_resolve_exec_workdir(), prefix="cad_selection")
    body = {
        "model": _model_summary(data),
        "viewer_data": data_token,
        "id_note": _id_note(data),
        "selected": [_with_local({"kind": kind, "id": eid, **data[_LIST_KEYS[kind]][eid]}, local_axis) for kind, eid in picked],
        "color_changes": colors,
    }
    if compare_picked:
        entries = _comparison_entries(data)
        for m, kind, eid in compare_picked:
            entry = entries[m - 1]
            transform = (entry.get("deviation") or {}).get("transform")
            body["selected"].append(
                {"model": _MARKS[m - 1], "kind": kind, "id": eid, **entry[_LIST_KEYS[kind]][eid], "to_base_transform": transform}
            )
        body["compare_note"] = (
            "Entries with 'model' (②③④) are elements of a compared model, with ids, points and directions in that model's own "
            "coordinates (its own viewer data and file: comparison.models[].path). to_base_transform is the 4x4 matrix that maps "
            "them to the coordinates of ① (the base model). Entries without 'model' are elements of ①."
        )
    if local_axis is not None:
        body["local_axis"] = _local_axis_summary(local_axis)
    if attr_changes:
        body["attribute_changes"] = attr_changes
    # 選んだ面が属する穴・ボス（直径・深さ・通しかどうか・軸）。
    used = {data["faces"][eid].get("feature") for kind, eid in picked if kind == "face"} - {None}
    if used:
        body["features"] = [f for f in data.get("features") or [] if f.get("id") in used]
    # 選んだ面・エッジに付いた STEP の PMI（寸法・幾何公差・データム）。
    refs = {r for kind, eid in picked if kind in ("face", "edge") for r in data[_LIST_KEYS[kind]][eid].get("pmi") or []}
    if refs:
        pmi = (data.get("step") or {}).get("pmi") or {}
        # graphic（文字・引き出し線の線分の座標）はビューアで描くためのもので、LLM には渡さない。
        body["pmi"] = [{k: v for k, v in item.items() if k != "graphic"} for items in pmi.values() for item in items if item.get("id") in refs]
    path.write_text(json.dumps(body, ensure_ascii=False, indent=1), encoding="utf-8")
    return path


def _format_result(
    data: dict,
    picked: list[tuple[str, int]],
    data_token: str,
    notes: list[str],
    colors: list[dict[str, Any]] | None = None,
    message: str = "",
    screenshot_token: str = "",
    attr_changes: list[dict[str, Any]] | None = None,
    measurements: list[dict[str, Any]] | None = None,
    local_axis: dict[str, Any] | None = None,
    comparison: dict[str, Any] | None = None,
    compare_picked: list[tuple[int, str, int]] | None = None,
    ai_log: list[dict[str, str]] | None = None,
    ai_task_done: bool = False,
    ends_turn: bool = False,
) -> str:
    """LLM へ返す概要（JSON 文字列）。

    大きな CAD データでは面が数千・三角形が数十万になり、全選択もできるので、選んだ要素の一覧
    （ID だけでも）や色の変更の一覧は戻り値に入れない。すべて選択結果のファイルに書き、戻り値は
    件数とファイルの @N だけにする（要素数によらず大きさが一定）。
    """
    colors = colors or []
    attr_changes = attr_changes or []
    compare_picked = compare_picked or []
    result: dict[str, Any] = {"status": "confirmed"}
    if ai_task_done and not message:
        # メインの AI が viewer_ai_instruction で任せた操作をビューアの AI が終え、利用者が結果を返すのを認めた。
        result["status"] = "done_by_viewer_ai"
        result["next_step"] = (
            "The viewer's built-in AI carried out the viewer_ai_instruction you gave, and the user "
            "handed the result back to you. viewer_ai_log shows what it did and what the viewer reported; "
            "the selection, measurements and display below are the result. Check them against what you asked for, then "
            "continue the user's request with them (read selection_file with json_query only for the fields you need). "
            "If something you asked for is missing, call show_cad_viewer again with a clearer viewer_ai_instruction."
        )
    elif message:
        # ビューアの AI の handoff 操作で利用者が渡した依頼。選択（や色の変更）はこの依頼の対象。
        result["user_instruction"] = message
        result["user_instruction_note"] = (
            "The user asked for this in the 3D viewer: the viewer's built-in AI proposed to pass it to you, and the user accepted, "
            "together with the selection below. Treat it as the user's next request about the selected elements."
        )
        if screenshot_token:
            # 確定したときの画面（選んだ要素は強調表示）。画像はこの結果の直後に見せる。
            result["screenshot"] = screenshot_token
            result["screenshot_note"] = (
                "A small screenshot of the viewer when it closed (selected elements highlighted) "
                "is attached as an image. Use it to understand which part of the model the instruction is about."
            )
    elif ends_turn:
        # 利用者が「閉じる」ボタンで閉じた（指示の欄は無いので、選択があっても頼まれたことは無い）。app.py がこの結果で
        # メインの AI を呼ばずにターンを終える（_closed_without_request）ので、次のターンで履歴として読んだときに分かるようにだけ書く。
        result["next_step"] = (
            "The user pressed Close in the viewer, which has no request for you, so this turn ended here and you were not "
            "called after it. Use this result (the selection, measurements and display) as context when the user's next "
            "message refers to it."
        )
    else:
        # メインの AI への指示（message）を書かずに引き継いだ。選択の詳細を読みにサブエージェントを出す等の無駄な作業をさせない。
        result["next_step"] = (
            "The viewer was handed back without a request for you. If the user's earlier request already "
            "said what to do with the selection (e.g. 'make a hole in the face I pick'), do that. Otherwise do nothing "
            "more: do not read selection_file, do not call json_query or any other tool, and do not dispatch agents. Just "
            "reply in one or two short sentences with what was selected (selected_by_kind) and the measured values "
            "(measurements), if any, and wait for the user's next request."
        )
    result |= {
        "selected_count": len(picked) + len(compare_picked),
        "selected_by_kind": {k: n for k in _ALL_KINDS if (n := sum(1 for kind, _ in picked if kind == k))},
    }
    if compare_picked:
        # 比較モデル（②③④）の上で選んだ要素。selected_by_kind は ① の分。
        result["selected_by_model"] = {
            _MARKS[m - 1]: {k: n for k in _ALL_KINDS if (n := sum(1 for mm, kind, _ in compare_picked if mm == m and kind == k))}
            for m in sorted({m for m, _k, _i in compare_picked})
        }
        if picked:
            result["selected_by_model"] = {"①": result["selected_by_kind"], **result["selected_by_model"]}
    if measurements:
        # 利用者がビューアで測った結果（最大 _MEASUREMENTS_MAX 件、1 件は小さいので戻り値に入れる）。
        result["measurements"] = [_with_local(m, local_axis) for m in measurements]
        units = data.get("units", "unknown")
        result["measurement_note"] = (
            f"The user measured these in the viewer (lengths in the model units: {units}). "
            "point = the XYZ coordinates of a clicked point (in a local coordinate system: local.point); "
            "radius = R of a cylinder / sphere / cone (at the clicked point) / fillet torus face or circle edge; "
            "distance = between 2 points (delta = x, y, z components); point_edge_distance = perpendicular (normal) distance "
            "from a clicked point to an edge (foot = the foot of the perpendicular on the edge; on_extension: true means the foot "
            "is on the extension of a line or on the full circle of an arc, outside the edge itself); plane_distance / plane_angle = between 2 planar faces; "
            "arc3 = circle through 3 clicked points. items are the elements the points were on (null = none; with 'model' "
            "= an element of a compared model ②③④). All points and values are in the coordinates of ①. "
            "approximate: true means a point was on the display triangles of a curved surface, so the value can be off "
            "by the tessellation tolerance (this includes a cone radius taken at a clicked point). The other radii and "
            "plane distances come from the exact model geometry."
        )
    if ai_log:
        # 右のパネルの AI（ビューアの中で操作を実行した AI）とのやり取り。選択・色・表示はその結果を含む今の状態。
        result["viewer_ai_log"] = ai_log
        result["viewer_ai_note"] = (
            "Before confirming, the viewer's built-in AI operated the viewer (role user = the request: your "
            "viewer_ai_instruction if you gave one, then the user's own requests; ai = what that AI replied and did, "
            "result = what the viewer reported). The selection, colors and display in this result already include "
            "those operations. Use the log to understand the context of the user's instruction; do not redo those operations."
        )
    if colors:
        result["color_change_count"] = len(colors)
    if attr_changes:
        result["attribute_change_count"] = len(attr_changes)
        result["attribute_note"] = (
            "The user edited STEP attributes in the viewer (details under 'attribute_changes' in selection_file). "
            "The original file is not changed; the viewer's Save button writes them to the exported STEP."
        )
    if picked or compare_picked or colors or attr_changes:
        try:
            sel_token = _register_file(
                _write_selection(data, picked, data_token, colors, attr_changes, local_axis, compare_picked),
                "3D viewer selection (show_cad_viewer)",
            )
        except OSError as e:
            logger.warning("show_cad_viewer: could not write the selection file", exc_info=True)
            result["selection_file_error"] = f"could not write the selection details: {e}. Ask the user to select again."
        else:
            result["selection_file"] = sel_token
            result["how_to_read"] = (
                f"Only when the task needs the details: {sel_token} has one entry per selected element under 'selected' (kind, id, geomType, area/length, center, normal, "
                f"radius, bbox, neighbouring faces/edges, selectors"
                + ("; entries of the compared models ②③④ also have 'model' and are in that model's own coordinates" if compare_picked else "")
                + ")"
                + (", and the color changes under 'color_changes' ({kind, id, from, to} as #rrggbb; from null = no color in the model, to null = color removed)" if colors else "")
                + ". It can be very large, so never read it whole: query only the fields you need with json_query, "
                f"e.g. file_path={sel_token}, query=\"selected[].id\" or \"selected[?kind=='face'].{{id: id, normal: normal, selectors: selectors}}\"."
            )
    if colors:
        result["color_note"] = (
            "The user changed colors in the viewer. The original model file is not changed; the user can export a model "
            "with the colors applied with the viewer's Save button."
        )
    if local_axis is not None:
        result["local_axis"] = _local_axis_summary(local_axis)
    result["model"] = _model_summary(data)
    if data.get("diff"):
        result["diff"] = _diff_summary(data["diff"])
    if comparison:
        result["comparison"] = comparison
    result["viewer_data"] = data_token
    result["viewer_data_note"] = "Pass viewer_data as file_path to show the same model again without rebuilding."
    result["id_note"] = _id_note(data)
    if notes:
        result["notes"] = notes
    return json.dumps(result, ensure_ascii=False)
