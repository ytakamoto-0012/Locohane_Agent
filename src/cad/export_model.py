"""ビューアで変えた色・隠した部品を反映した 3D モデルを CAD ファイルに書き出す（3D ビューアの「保存」ボタン）。

入力は、変更を反映したビューア用データ（mesh_data.apply_view_edits の結果）。書き出す形式は
``data["exportOptions"]["format"]``（"step" / "iges" / "stl" / "dxf"。省くと元の形式で決まる既定）で選べる:

- STEP・IGES: 元が B-rep（STEP / IGES / BREP / BIN / CadQuery コード）のときだけ（メッシュの STL・DXF からは作れない）。
- STL: どの形式でも書ける（表示用の三角形。隠した部品の三角形は含めない）。
- DXF: 元が DXF のときだけ。

``data["exportOptions"]["transform"]``（4×4、行ごと）があれば、その変換で動かした位置に書く（比較モデル ②③④ を
① に位置合わせした位置で書き出すとき）。STEP・IGES では部品の配置として書く。

既定（format を省いたとき）:

- STEP / IGES / BREP / BIN / CadQuery コード → STEP（部品の名前・部品の色・面の色。隠した部品は含めない）。
  形は元のファイル（コードのときはビューア用データを作ったときに書いた BREP）から読み直す。面の番号は
  shapes_to_viewer_data と同じ順になるので、ビューア用データの面の色をそのまま当てられる。cadquery が要る。
  元が STEP なら、読み直した XCAF の文書に変更を当てて書くので、PMI（GD&T）・レイヤー・材料・検証プロパティ・
  ユーザー定義属性・ヘッダー（作成者・組織・作成システム）も残る（src/cad/step_xcaf.py）。スキーマは
  ``data["exportOptions"]["step_write_schema"]``（[cad_viewer] step_write_schema。auto は元と同じ、元が STEP でない・版が分からなければ AP214）。
- DXF → DXF（元のファイルの写しのレイヤーの色を変え、隠したレイヤーを非表示にする。面ごとの色は書けない）。
- STL → 色付きバイナリ STL（VisCAM / SolidView 方式。面＝平面領域ごとの色）。numpy だけで動く。
"""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

import numpy as np

# 元の形式 → 書き出す形式の拡張子（既定）。
OUTPUT_SUFFIX = {"STEP": ".step", "IGES": ".step", "BREP": ".step", "BIN": ".step", "CADQUERY": ".step", "DXF": ".dxf", "STL": ".stl"}
# B-rep（STEP・IGES に書ける）の元の形式。
BREP_FORMATS = ("STEP", "IGES", "BREP", "BIN", "CADQUERY")
# 書き出す形式 → 拡張子。
FORMAT_SUFFIX = {"step": ".step", "iges": ".igs", "stl": ".stl", "dxf": ".dxf"}


class ExportError(ValueError):
    """書き出せない（元のファイルが無い・形が変わった等）。"""


def export_formats(data: dict[str, Any]) -> list[str]:
    """このビューア用データから書き出せる形式（"step" / "iges" / "stl" / "dxf"。先頭が既定）。"""
    fmt = str((data.get("source") or {}).get("format") or "")
    has_mesh = bool((data.get("mesh") or {}).get("indices"))
    if fmt in BREP_FORMATS:
        return ["step", "iges", *(["stl"] if has_mesh else [])]
    if fmt == "DXF":
        return ["dxf", *(["stl"] if has_mesh else [])]
    if fmt == "STL" or has_mesh:
        return ["stl"]
    return []


def output_suffix(data: dict[str, Any], fmt: str | None = None) -> str | None:
    """このビューア用データを fmt（省くと既定の形式）で書き出すファイルの拡張子（書き出せなければ None）。"""
    formats = export_formats(data)
    if fmt is None:
        return OUTPUT_SUFFIX.get(str((data.get("source") or {}).get("format") or "")) if formats else None
    return FORMAT_SUFFIX.get(fmt) if fmt in formats else None


def export_model(data: dict[str, Any], out_path: str | Path) -> list[str]:
    """変更を反映したビューア用データ data から 3D モデルを out_path に書く。戻り値は LLM・利用者へ伝える注意。

    Raises:
        ExportError: 書き出せない場合。
    """
    fmt = str((data.get("source") or {}).get("format") or "")
    opts = data.get("exportOptions") or {}
    want = opts.get("format")
    transform = _transform(opts.get("transform"))
    if want is None:
        want = {".step": "step", ".dxf": "dxf", ".stl": "stl"}.get(OUTPUT_SUFFIX.get(fmt, ""), "")
    formats = export_formats(data)
    if want not in formats:
        if want in ("step", "iges") and fmt not in BREP_FORMATS:
            raise ExportError(
                f"A {fmt or 'mesh'} model has no exact surfaces (B-rep), so it cannot be written as {want.upper()}. Save it as STL."
            )
        raise ExportError(f"Models from {fmt or 'this source'} cannot be exported as {want or 'a file'}.")
    if want == "stl":
        return _export_stl(data, Path(out_path), transform)
    if want == "dxf":
        if transform is not None:
            raise ExportError("A DXF cannot be written at the aligned position. Save it as STL.")
        return _export_dxf(data, Path(out_path))
    return _export_step(data, Path(out_path), want, transform)


def _transform(raw: Any) -> np.ndarray | None:
    """4×4 の変換（単位行列・無効な値なら None）。"""
    if raw is None:
        return None
    try:
        T = np.asarray(raw, dtype=np.float64)
    except (TypeError, ValueError) as e:
        raise ExportError("The transform must be a 4x4 matrix of numbers.") from e
    if T.shape != (4, 4) or not np.isfinite(T).all():
        raise ExportError("The transform must be a 4x4 matrix of numbers.")
    return None if np.allclose(T, np.eye(4)) else T


def _hidden_parts(data: dict[str, Any]) -> set[int]:
    return {p for p in ((data.get("viewState") or {}).get("hiddenParts") or []) if isinstance(p, int) and not isinstance(p, bool)}


def _rgb(hex_color: str) -> tuple[int, int, int]:
    return tuple(int(hex_color[k : k + 2], 16) for k in (1, 3, 5))  # type: ignore[return-value]


# ---------------------------------------------------------------------------
# STL
# ---------------------------------------------------------------------------


def _export_stl(data: dict[str, Any], out: Path, transform: np.ndarray | None = None) -> list[str]:
    mesh = data.get("mesh") or {}
    positions = np.frombuffer(base64.b64decode(mesh.get("positions") or ""), dtype="<f4").reshape(-1, 3)
    indices = np.frombuffer(base64.b64decode(mesh.get("indices") or ""), dtype="<u4").reshape(-1, 3)
    if not len(indices):
        raise ExportError("The model has no triangles to write.")
    if transform is not None:
        positions = (positions.astype(np.float64) @ transform[:3, :3].T + transform[:3, 3]).astype(np.float32)
    # 隠した部品の面の三角形は書かない。
    hidden = _hidden_parts(data)
    keep = np.ones(len(indices), dtype=bool)
    faces_info = data.get("faces") or []
    if hidden:
        for fi, (start, count) in enumerate(mesh.get("faceRanges") or []):
            part = (faces_info[fi] or {}).get("part") if fi < len(faces_info) else None
            if isinstance(part, int) and part in hidden:
                keep[start : start + count] = False
        if not keep.any():
            raise ExportError("Every part is hidden, so there is nothing to write.")
    tris = positions[indices].astype(np.float32)
    normals = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
    lengths = np.linalg.norm(normals, axis=1, keepdims=True)
    normals = np.divide(normals, lengths, out=np.zeros_like(normals), where=lengths > 0)
    attr = np.zeros(len(tris), dtype="<u2")
    colored = False
    for fi, (start, count) in enumerate(mesh.get("faceRanges") or []):
        color = (data["faces"][fi] or {}).get("color") if fi < len(data.get("faces") or []) else None
        if not color or not count:
            continue
        r, g, b = _rgb(color)
        attr[start : start + count] = 0x8000 | ((r >> 3) << 10) | ((g >> 3) << 5) | (b >> 3)
        colored = True
    tris, normals, attr = tris[keep], normals[keep], attr[keep]
    colored = colored and bool(attr.any())
    rec = np.zeros(len(tris), dtype=[("normal", "<f4", (3,)), ("v", "<f4", (3, 3)), ("attr", "<u2")])
    rec["normal"], rec["v"], rec["attr"] = normals, tris, attr
    header = b"Locohane 3D viewer export".ljust(80, b" ")
    with out.open("wb") as f:
        f.write(header)
        f.write(np.array([len(tris)], dtype="<u4").tobytes())
        f.write(rec.tobytes())
    notes = [] if colored else ["The model has no colors, so the STL has none."]
    if transform is not None:
        notes.append("Written at the position aligned to ①.")
    if not keep.all():
        notes.append(f"{len(hidden)} hidden part(s) are not in the file.")
    return notes


# ---------------------------------------------------------------------------
# DXF
# ---------------------------------------------------------------------------


def _export_dxf(data: dict[str, Any], out: Path) -> list[str]:
    import ezdxf

    src = Path((data.get("source") or {}).get("path") or "")
    if not src.is_file():
        raise ExportError(f"The original DXF file is not found: {src}")
    doc = ezdxf.readfile(str(src))
    hidden = _hidden_parts(data)
    notes: list[str] = []
    for index, part in enumerate(data.get("parts") or []):
        if not isinstance(part, dict):
            continue
        name = part.get("name")
        if not name or not doc.layers.has_entry(name):
            continue
        layer = doc.layers.get(name)
        before = (part.get("layer") or {}).get("color")
        color = part.get("color")
        if color and (before or "").lower() != color.lower():
            layer.rgb = _rgb(color)
        elif not color and before:
            # 色を外した（「色なし」に戻した）レイヤーは、元の色を残さず既定の色（ACI 7）にする。
            layer.dxf.discard("true_color")
            layer.color = 7
            notes.append(f"Layer {name!r} had its color removed, so it was set to the default color (ACI 7).")
        pid = part.get("id")
        if (pid if isinstance(pid, int) and not isinstance(pid, bool) else index) in hidden:
            layer.off()
        else:
            layer.on()
            layer.thaw()
    doc.saveas(str(out))
    changes = (data.get("edits") or {}).get("color_changes") or []
    if any(c.get("kind") == "face" for c in changes):
        notes.append("DXF has no per-face colors, so only layer colors were written (face color changes are not in the file).")
    return notes


# ---------------------------------------------------------------------------
# STEP
# ---------------------------------------------------------------------------


def _load_parts(data: dict[str, Any]):
    from .export_mesh import Part, load_cad_file

    src = data.get("source") or {}
    fmt = str(src.get("format") or "")
    if fmt == "CADQUERY":
        brep = Path(src.get("brep") or "")
        if not brep.is_file():
            raise ExportError("The shape made by the CadQuery code is no longer available. Show the code again and save.")
        import cadquery as cq

        return [Part("result", "result", cq.importers.importBrep(str(brep)).val().wrapped)]
    path = Path(src.get("path") or "")
    if not path.is_file():
        raise ExportError(f"The original {fmt} file is not found: {path}")
    parts, _units = load_cad_file(path, fmt)
    return parts


def _normal_flips(data: dict[str, Any], n_faces: int) -> set[int]:
    """ビューアで表裏を反転した面（edits.normal_flips。src/cad/normals.py）のうち、このモデルにあるもの。"""
    from .normals import normal_flips

    return {f for f in normal_flips(data) if f < n_faces}


def reverse_faces(shape: Any, faces: list[Any]) -> Any:
    """shape の中の面 faces（shape の中に出てくる面。向き・配置は問わない）の向きを逆にした形。

    BRepTools_ReShape は向きだけの置き換えを無視するので、面を含む殻・立体・複合を作り直し、その面だけを
    逆向きにして入れる（面・エッジの TShape はそのまま = 面に付いた色・PMI のラベルは同じ面として残る）。
    """
    from OCP.BRep import BRep_Builder
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopoDS import TopoDS_Iterator

    targets = {f.TShape() for f in faces}
    if not targets:
        return shape
    builder = BRep_Builder()

    def contains(s: Any) -> bool:
        from OCP.TopExp import TopExp_Explorer

        e = TopExp_Explorer(s, TopAbs_FACE)
        while e.More():
            if e.Current().TShape() in targets:
                return True
            e.Next()
        return False

    def rebuild(s: Any) -> Any:
        if s.ShapeType() == TopAbs_FACE:
            return s.Reversed() if s.TShape() in targets else s
        if not contains(s):
            return s
        # 子は親からの相対の向き・配置のまま（cumOri・cumLoc = False）取り出し、親の空の写しに入れ直す。
        copy = s.EmptyCopied()
        it = TopoDS_Iterator(s, False, False)
        while it.More():
            builder.Add(copy, rebuild(it.Value()))
            it.Next()
        copy.Closed(s.Closed())
        copy.Orientable(s.Orientable())
        return copy

    return rebuild(shape)


def _location(transform: np.ndarray):
    """4×4 の剛体変換 → cadquery の Location（部品の配置として書く）。"""
    import cadquery as cq
    from OCP.gp import gp_Trsf

    trsf = gp_Trsf()
    m = transform
    trsf.SetValues(m[0, 0], m[0, 1], m[0, 2], m[0, 3], m[1, 0], m[1, 1], m[1, 2], m[1, 3], m[2, 0], m[2, 1], m[2, 2], m[2, 3])
    return cq.Location(trsf)


def _write_iges(doc: Any, out: Path, units: str) -> None:
    """XCAF の文書を IGES に書く（色・名前付き。面は B-rep のまま = IGES の 186 番の立体）。"""
    from OCP.IGESCAFControl import IGESCAFControl_Writer
    from OCP.Interface import Interface_Static

    unit = {"mm": "MM", "cm": "CM", "m": "M", "in": "IN", "inch": "IN", "ft": "FT", "um": "UM"}.get(str(units).lower(), "MM")
    Interface_Static.SetCVal_s("write.iges.unit", unit)
    Interface_Static.SetIVal_s("write.iges.brep.mode", 1)
    writer = IGESCAFControl_Writer()
    writer.SetColorMode(True)
    writer.SetNameMode(True)
    if not writer.Transfer(doc):
        raise ExportError("Could not convert the model to IGES.")
    if not writer.Write(str(out)):
        raise ExportError(f"Could not write the IGES file {out}.")


def _export_step(data: dict[str, Any], out: Path, fmt: str = "step", transform: np.ndarray | None = None) -> list[str]:
    import cadquery as cq
    from OCP.TopAbs import TopAbs_FACE

    from .export_mesh import _ids_in, _index_map

    parts = _load_parts(data)
    compound = cq.Compound.makeCompound([cq.Shape.cast(p.shape) for p in parts]).wrapped
    face_map = _index_map(compound, TopAbs_FACE)
    faces = data.get("faces") or []
    if face_map.Extent() != len(faces):
        raise ExportError("The original file has changed since it was shown (the number of faces differs). Show it again and save.")
    part_info = data.get("parts") or []
    hidden = _hidden_parts(data)
    if part_info and len(part_info) != len(parts):
        raise ExportError("The original file has changed since it was shown (the number of parts differs). Show it again and save.")
    schema = str((data.get("exportOptions") or {}).get("step_write_schema") or "auto")
    flips = _normal_flips(data, len(faces))
    if fmt == "step" and transform is None and (data.get("source") or {}).get("format") == "STEP" and parts and parts[0].label is not None:
        # 元が STEP なら、読み直した XCAF の文書に変更を当てて書く（PMI・レイヤー・材料・属性・ヘッダーを残す）。
        from .step_xcaf import export_step_xcaf

        try:
            return export_step_xcaf(data, parts, face_map, out, schema)
        except ValueError as e:
            raise ExportError(str(e)) from e

    if flips:
        # ビューアで表裏を反転した面（edits.normal_flips）は、面の向きを逆にして書く。
        for part in parts:
            ids = [fi for fi in _ids_in(part.shape, TopAbs_FACE, face_map) if fi in flips]
            if ids:
                part.shape = reverse_faces(part.shape, [face_map.FindKey(fi + 1) for fi in ids])

    stem = Path((data.get("source") or {}).get("path") or "model").stem or "model"
    # 位置合わせした位置で書くときは、全体を 1 つの配置で動かす（面は元のまま = 面の色を当てられる）。
    root = cq.Assembly(name=stem)
    assy = cq.Assembly(name=f"{stem}_parts") if transform is not None else root
    used: set[str] = {stem}
    written = 0
    for pi, part in enumerate(parts):
        if pi in hidden:
            continue
        info = part_info[pi] if part_info else {}
        name = str(info.get("name") or (stem if len(parts) == 1 else part.name) or f"part{pi + 1}")
        unique, n = name, 2
        while unique in used:
            unique, n = f"{name}_{n}", n + 1
        used.add(unique)
        part_color = info.get("color")
        color = cq.Color(*(c / 255 for c in _rgb(part_color)), 1) if part_color else None
        assy.add(cq.Shape.cast(part.shape), name=unique, color=color)
        child = assy.objects[unique]
        for fi in _ids_in(part.shape, TopAbs_FACE, face_map):
            fc = faces[fi].get("color")
            if fc and (part_color or "").lower() != fc.lower():
                child.addSubshape(cq.Shape.cast(face_map.FindKey(fi + 1)), color=cq.Color(*(c / 255 for c in _rgb(fc)), 1))
        written += 1
    if not written:
        raise ExportError("Every part is hidden, so there is nothing to write.")
    if transform is not None:
        root.add(assy, name=assy.name, loc=_location(transform))
    from cadquery.occ_impl.assembly import toCAF

    from . import step_p21
    from .step_xcaf import fix_names, write_schema_id, write_xcaf

    _top, doc = toCAF(root, coloredSTEP=True)
    fix_names(doc)
    if fmt == "iges":
        _write_iges(doc, out, str(data.get("units") or "mm"))
        notes = ["Written as IGES (exact surfaces with colors and names; PMI is not written)."]
        if flips:
            notes.append(f"{len(flips)} face(s) are written with their normals reversed.")
        if transform is not None:
            notes.append("Written at the position aligned to ①.")
        if hidden:
            notes.append(f"{len(hidden)} hidden part(s) are not in the file.")
        return notes
    schema_id = write_schema_id(schema, None)
    try:
        write_xcaf(doc, out, schema_id)
    except ValueError as e:
        raise ExportError(str(e)) from e
    text, _enc = step_p21.read_text(out)
    out.write_bytes(step_p21.escape_non_ascii(text).encode("ascii", "replace"))
    notes = [f"Written as STEP {({3: 'AP203', 4: 'AP214', 5: 'AP242'})[schema_id]}."]
    if flips:
        notes.append(f"{len(flips)} face(s) are written with their normals reversed.")
    if transform is not None:
        notes.append("Written at the position aligned to ①.")
    if hidden:
        notes.append(f"{len(hidden)} hidden part(s) are not in the file.")
    return notes
