"""比較モデル（show_cad_viewer の compare_models）を読み、① 基準モデルへの位置合わせと偏差をビューア用データに付ける。

① はビューアに出すモデル（file_path・code）で、② ③ ④（最大 MAX_COMPARISONS 個）はそれと比べるモデル。偏差は
② ③ ④ それぞれの各頂点から ① の表面までの符号付き距離（① の外向きの法線の側 = 肉が多いが正）で、② ③ ④ の側に塗る。
位置合わせも ② ③ ④ を ① に合わせる（① の座標は動かさないので、選択・計測の座標は変わらない）。

サブプロセス（src/cad/run_cad.py）で動く。比較モデルが STL・ビューア用データなら numpy だけで読み、CAD（STEP 等）なら
cadquery で三角形に分ける。① が CAD（元のファイル、CadQuery のコードなら隣の .brep）なら、偏差の誤差を抑えるため
① も表示用より細かく分けた三角形（[cad_viewer].reference_deflection_ratio）を偏差の表面に使い、baseSurface に残す。

① の細かい三角形は、app 側が ② ③ ④ の読み込みと同時に別のプロセス（run_cad.py --base-surface。write_base_surface）で作って
キャッシュにも入れ、options の base_surface_file（.npz）・base_surface_source（その元の CAD ファイル）で渡す。渡されなければ
（CadQuery のコードの ① 等）ここで作る。

比較モデルは ① と同じ読み込み（app 側の show_cad_viewer が run_cad.py --file・キャッシュで作ったビューア用データ）を受け取るので、
面・エッジ・頂点・穴・外周・部品の一覧と、ゼブラ・曲率の法線と主曲率（CAD は B-rep の正確な値）を ① と同じ形で持つ。

ビューア用データに足すもの（src/cad/mesh_data.py の docstring）::

    "comparisons": [
        {<そのモデルのビューア用データ（mesh・edges・vertices・faces・edgeList・vertexList・parts・holes・analysis 等）>,
         "inputPath": 渡されたファイル,
         "deviation": {"values": <float32 base64、このモデルの mesh の頂点ごとの符号付き距離>, "transform": 4×4（このモデル → ①）,
                       "alignment": {"method", "rms", ...}, "stats": {...}, "tolerance": 公差}}
        | {"source": {"path"}, "inputPath": 渡されたファイル, "error": "読めなかった理由"},
        ...  # ② ③ ④ の順
    ],
    "baseSurface": {"positions", "indices", "chordTolerance"}  # ① を細かく分けた三角形（① が CAD のときだけ。ブラウザへは送らない）
"""

from __future__ import annotations

import base64
import math
import os
from pathlib import Path
from typing import Any

import numpy as np

from . import fastjson
from .align import AlignError, SurfaceIndex, TargetMesh, align, deviation_stats, deviations, describe_transform
from .formats import format_of
from .mesh_data import FORMAT as VIEWER_FORMAT
from .mesh_data import TooManyTrianglesError, b64, rnd


class ReferenceModelError(ValueError):
    """基準モデルが読めない。"""


def _decode(value: str, dtype: str) -> np.ndarray:
    return np.frombuffer(base64.b64decode(value), dtype=np.dtype(dtype).newbyteorder("<"))


def mesh_arrays(data: dict[str, Any]) -> tuple[np.ndarray, np.ndarray]:
    """ビューア用データの mesh の (頂点 (n,3) float64, 三角形 (t,3) int64)。"""
    mesh = data.get("mesh") or {}
    if not mesh.get("positions") or not mesh.get("indices"):
        return np.zeros((0, 3)), np.zeros((0, 3), dtype=np.int64)
    pos = _decode(mesh["positions"], "f4").reshape(-1, 3).astype(np.float64)
    idx = _decode(mesh["indices"], "u4").reshape(-1, 3).astype(np.int64)
    return pos, idx


def hole_loop_segments(data: dict[str, Any]) -> list[np.ndarray] | None:
    """ビューア用データの穴の縁（穴検知 src/cad/topology.py の holes。線分ごとに 2 点、穴 i は ranges[i] = [先頭の線分, 数]）を、
    穴ごとの線分 (k,2,3) の並びにする。穴検知をしていない（holes が無い）なら None。"""
    holes = data.get("holes")
    if not isinstance(holes, dict) or "ranges" not in holes:
        return None
    raw = holes.get("positions")
    seg = _decode(raw, "f4").reshape(-1, 2, 3).astype(np.float64) if raw else np.zeros((0, 2, 3))
    out = []
    for r in holes.get("ranges") or []:
        if isinstance(r, (list, tuple)) and len(r) == 2:
            start, count = int(r[0]), int(r[1])
            if count > 0 and 0 <= start and start + count <= len(seg):
                out.append(seg[start : start + count])
    return out


def target_mesh(data: dict[str, Any]) -> TargetMesh:
    pos, idx = mesh_arrays(data)
    return TargetMesh(pos, idx, (data.get("mesh") or {}).get("faceRanges") or [])


def load_reference(path: str | Path, *, deflection_ratio: float, angular_deg: float, max_triangles: int) -> dict[str, Any]:
    """基準モデルを三角形にする。戻り値は positions (n,3)・indices (t,3)・source・chordTolerance。"""
    path = Path(path)
    fmt = format_of(path)
    if fmt is None:
        raise ReferenceModelError(f"unsupported file type {path.suffix!r} for the reference model")
    chord: float | None = None
    if fmt == "STL":
        from .stl_reader import read_stl

        stl = read_stl(path)
        if max_triangles > 0 and len(stl.triangles) > max_triangles:
            raise TooManyTrianglesError(
                f"The reference STL has {len(stl.triangles)} triangles, more than [cad_viewer] max_triangles ({max_triangles})."
            )
        pos = stl.triangles.reshape(-1, 3).astype(np.float64)
        idx = np.arange(len(pos), dtype=np.int64).reshape(-1, 3)
    elif fmt == "VIEWER_JSON":
        try:
            data = fastjson.loads(path.read_bytes())
        except (OSError, ValueError) as e:
            raise ReferenceModelError(f"could not read the viewer data {path}: {e}") from e
        if not isinstance(data, dict) or data.get("format") != VIEWER_FORMAT:
            raise ReferenceModelError(f"{path} is not viewer data made by show_cad_viewer")
        pos, idx = mesh_arrays(data)
        src = data.get("source") if isinstance(data.get("source"), dict) else {}
        fmt = f"VIEWER_JSON ({src.get('format', '?')})"
    elif fmt == "DXF":
        raise ReferenceModelError("a DXF (2D) file cannot be a reference model: give a 3D CAD file or an STL")
    else:
        pos, idx, chord = _tessellate_cad(path, fmt, deflection_ratio, angular_deg, max_triangles)
    if not len(idx):
        raise ReferenceModelError("the reference model has no faces (triangles) to measure deviation against")
    return {"positions": pos, "indices": idx, "source": {"format": fmt, "path": str(path)}, "chordTolerance": chord}


def _tessellate_cad(path: Path, fmt: str, ratio: float, angular_deg: float, max_triangles: int) -> tuple[np.ndarray, np.ndarray, float]:
    """CAD ファイルを細かく三角形に分ける（三角形が上限を超えたら粗くする。3 回まで）。"""
    import cadquery as cq
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    from OCP.BRepTools import BRepTools
    from OCP.TopAbs import TopAbs_FACE

    from .export_mesh import _diag, _index_map, _triangulate_face, load_cad_file

    parts, _units = load_cad_file(path, fmt)
    compound = cq.Compound.makeCompound([cq.Shape.cast(p.shape) for p in parts]).wrapped
    face_map = _index_map(compound, TopAbs_FACE)
    diag = _diag(compound, exact=face_map.Extent() <= 2000)
    lin = diag * ratio
    ang = math.radians(angular_deg)
    for _attempt in range(4):
        BRepMesh_IncrementalMesh(compound, lin, False, ang, True)
        meshes = [_triangulate_face(face_map.FindKey(i)) for i in range(1, face_map.Extent() + 1)]
        total = sum(len(t) for _, t in meshes)
        if max_triangles <= 0 or total <= max_triangles:
            break
        lin *= 3
        BRepTools.Clean_s(compound)
    else:
        raise TooManyTrianglesError(
            f"The reference model needs {total} triangles even with a coarse tessellation, more than [cad_viewer] max_triangles ({max_triangles})."
        )
    pos_list, idx_list, offset = [], [], 0
    for nodes, tris in meshes:
        if len(tris):
            pos_list.append(nodes)
            idx_list.append(tris + offset)
            offset += len(nodes)
    if not pos_list:
        return np.zeros((0, 3)), np.zeros((0, 3), dtype=np.int64), lin
    return np.concatenate(pos_list), np.concatenate(idx_list), lin


# ① を偏差のために細かく分け直すときの角度の許容差（度）。
REFERENCE_ANGULAR_DEG = 10.0
# 一度に比べられるモデルの数（② ③ ④）。
MAX_COMPARISONS = 3
# 細かく三角形に分け直せる ① の形式。
_CAD_FORMATS = ("STEP", "IGES", "BREP", "BIN")
# ② ③ ④ の印（LLM へ返す概要・注意で使う）。
MARKS = ("②", "③", "④")


def _base_cad_file(data: dict[str, Any], data_path: str | Path | None) -> Path | None:
    """① を細かく分け直すための CAD ファイル（元のファイル。CadQuery のコードならビューア用データの隣の .brep）。"""
    src = data.get("source") if isinstance(data.get("source"), dict) else {}
    path = src.get("path")
    if src.get("kind") == "file" and isinstance(path, str) and path:
        p = Path(path)
        if p.is_file() and format_of(p) in _CAD_FORMATS:
            return p
    if data_path is not None:
        brep = Path(data_path).with_suffix(".brep")
        if brep.is_file():
            return brep
    return None


def base_surface_params(raw: dict[str, Any]) -> dict[str, Any]:
    """① を細かく分け直す設定（load_reference の引数。app 側のキャッシュのキーにも使う）。"""
    return {
        "deflection_ratio": float(raw.get("reference_deflection_ratio") or 0.0002),
        # 偏差の誤差は弦の許容差（deflection_ratio）で決まるので、角度は表示用（angular_deflection_deg）によらず粗めにする
        # （表示用の細かい角度と細かい弦が重なると、小さいフィレット・穴の三角形が爆発的に増える）。
        "angular_deg": REFERENCE_ANGULAR_DEG,
        "max_triangles": int(raw.get("max_triangles", 3_000_000)),
    }


def write_base_surface(cad: str | Path, out: str | Path, raw: dict[str, Any]) -> int:
    """① の CAD ファイルを細かく分けた三角形を .npz（positions・indices・chord）に書く。三角形の数を返す。"""
    ref = load_reference(cad, **base_surface_params(raw))
    chord = ref["chordTolerance"]
    with open(out, "wb") as f:
        np.savez(f, positions=ref["positions"], indices=ref["indices"], chord=np.array(np.nan if chord is None else chord))
    return int(len(ref["indices"]))


def _read_base_surface(path: str) -> tuple[np.ndarray, np.ndarray, float | None]:
    with np.load(path) as z:
        chord = float(z["chord"])
        return z["positions"], z["indices"], (None if math.isnan(chord) else chord)


def _same_file(a: str, b: Path) -> bool:
    if not a:
        return False
    try:
        return os.path.normcase(str(Path(a).resolve())) == os.path.normcase(str(b.resolve()))
    except OSError:
        return False


def base_surface(data: dict[str, Any], data_path: str | Path | None, raw: dict[str, Any]) -> tuple[np.ndarray, np.ndarray, float | None]:
    """偏差を測る ① の表面の三角形（CAD なら細かく分け直したもの、それ以外は表示用の mesh）と弦の許容差。

    raw の base_surface_file が、今の ① の CAD ファイル（base_surface_source）を分けたもの（write_base_surface）なら、それを使う。
    """
    cad = _base_cad_file(data, data_path)
    if cad is not None:
        made = raw.get("base_surface_file")
        if made and _same_file(str(raw.get("base_surface_source") or ""), cad):
            try:
                pos, idx, chord = _read_base_surface(str(made))
                if len(idx):
                    return pos, idx, chord
            except (OSError, ValueError, KeyError):
                pass  # 読めなければ下で作り直す
        try:
            ref = load_reference(cad, **base_surface_params(raw))
            return ref["positions"], ref["indices"], ref["chordTolerance"]
        except Exception:  # noqa: BLE001 - 分け直せなければ表示用の三角形で測る（OCP の C++ 例外は別の型で来る）
            pass
    pos, idx = mesh_arrays(data)
    return pos, idx, None


def base_index(data: dict[str, Any]) -> SurfaceIndex:
    """ビューア用データの ① の表面の索引（baseSurface があればそれ、無ければ表示用の mesh）。"""
    surf = data.get("baseSurface")
    if isinstance(surf, dict) and surf.get("positions") and surf.get("indices"):
        pos, idx = mesh_arrays({"mesh": surf})
    else:
        pos, idx = mesh_arrays(data)
    return SurfaceIndex(pos, idx)


def comparison_mesh(entry: dict[str, Any]) -> TargetMesh:
    """比較モデル（comparisons の 1 つ）の三角形と面ごとの範囲（位置を合わせる側・偏差を塗る側）。"""
    return target_mesh(entry)


# 比較モデルのビューア用データから外すもの（入れ子の比較・前の版の基準モデル・前の版との比較）。
_NESTED_KEYS = ("comparisons", "baseSurface", "reference", "deviation", "diff")


def _comparison(item: dict[str, Any], index: SurfaceIndex, method: str, tolerance: float) -> dict[str, Any]:
    try:
        data = fastjson.loads(Path(item["data"]).read_bytes())
    except (OSError, ValueError) as e:
        raise ReferenceModelError(f"could not read the viewer data {item['data']}: {e}") from e
    if not isinstance(data, dict) or data.get("format") != VIEWER_FORMAT:
        raise ReferenceModelError(f"{item['data']} is not viewer data made by show_cad_viewer")
    target = target_mesh(data)
    if not len(target.triangles):
        raise ReferenceModelError("the model has no faces (triangles) to compare with ①")
    T, info = align(target, index, method if method in ("none", "bestfit") else "none")
    values = deviations(target, index, T)
    out: dict[str, Any] = {k: v for k, v in data.items() if k not in _NESTED_KEYS}
    out["inputPath"] = str(item.get("input") or (data.get("source") or {}).get("path") or "")
    out["deviation"] = {
        "values": b64(values, "f4"),
        "transform": describe_transform(T)["matrix"],
        "alignment": info,
        "tolerance": rnd(tolerance, 6),
        "stats": deviation_stats(values, target.vertex_weights(), tolerance),
    }
    return out


def _error_text(e: BaseException) -> str:
    if isinstance(e, ImportError):
        return f"cadquery is not installed ({e}), so a CAD model cannot be read for the comparison (an STL works)."
    if isinstance(e, (ReferenceModelError, AlignError, TooManyTrianglesError, OSError)):
        return str(e)
    return f"could not compare with the base model ({type(e).__name__}: {e})"


def attach_comparisons(data: dict[str, Any], raw: dict[str, Any], data_path: str | Path | None = None) -> None:
    """options の compare_models（② ③ ④）があれば、それぞれを ① に合わせた位置と偏差を data["comparisons"] に付ける。

    比較モデルが読めなくても形の表示はできるので、失敗はそのモデルの {"source", "error"} にして続ける（② ③ ④ の番号は保つ）。
    """
    # 各要素は {"input": 渡されたファイル, "data": そのビューア用データの JSON} か {"input", "error"}（app 側で読み込んだもの）。
    items = [x for x in (raw.get("compare_models") or []) if isinstance(x, dict)][:MAX_COMPARISONS]
    paths = [str(x.get("input") or "") for x in items]
    # 前の版の基準モデル（① の偏差）は向きが逆なので使わない。
    data.pop("reference", None)
    data.pop("deviation", None)
    data.pop("comparisons", None)
    data.pop("baseSurface", None)
    if not paths:
        return
    method = str(raw.get("align") or "none")
    tolerance = float(raw.get("deviation_tolerance") or 0.1)
    try:
        pos, idx, chord = base_surface(data, data_path, raw)
        index = SurfaceIndex(pos, idx)
    except Exception as e:  # noqa: BLE001 - ① の三角形が無い等。どの比較もできない
        msg = "the base model ① has no faces (triangles) to measure the deviation against" if isinstance(e, AlignError) else _error_text(e)
        data["comparisons"] = [{"source": {"path": p}, "inputPath": p, "error": msg} for p in paths]
        return
    if chord is not None:
        data["baseSurface"] = {
            "positions": b64(pos.astype(np.float32), "f4"),
            "indices": b64(idx.astype(np.uint32), "u4"),
            "chordTolerance": rnd(chord, 6),
        }
    out: list[dict[str, Any]] = []
    for item, p in zip(items, paths):
        if item.get("error") or not item.get("data"):
            out.append({"source": {"path": p}, "inputPath": p, "error": str(item.get("error") or "the model could not be read")})
            continue
        try:
            out.append(_comparison(item, index, method, tolerance))
        except Exception as e:  # noqa: BLE001 - OCP の C++ 例外は Python の別の型で来る
            out.append({"source": {"path": p}, "inputPath": p, "error": _error_text(e)})
    data["comparisons"] = out
