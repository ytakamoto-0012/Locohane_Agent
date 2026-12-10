"""面の法線（表裏）の反転とそろえ（3D ビューアの「法線を反転」「法線をそろえる」）。numpy だけで動く（cadquery 不要）。

B-rep（STEP・IGES・BREP・DXF・CadQuery コード）も STL も、ビューア用データ（src/cad/mesh_data.py）の面
（B-rep の面、STL の平面領域）を単位に扱う。

- 反転（``flip_viewer_faces``）: 面の三角形の回り方を逆にし、頂点の法線・主曲率（src/cad/analysis.py）・面の情報の
  法線（``normal``・``normalAtCenter``）・円柱面の ``concave`` を裏返す。反転した面は ``edits.normal_flips``
  （元のファイルに対して反転している面の ID。もう一度反転すると外れる）に残し、保存（src/cad/export_model.py）は
  B-rep の面の向き（TopAbs_Orientation）を逆にして書く。STL は三角形の回り方のまま書く。
- そろえ（``unify_flips``）: 隣り合う面の境目の辺（src/cad/topology.py の _Boundary と同じ組。トポロジー
  トレランス・縫合トレランス以内の隙間の辺どうしも組にする）を、両側の三角形がどちら向きに回るかで比べる。
  表裏がそろっていれば共有する辺を逆向きに回る。辺の長さで重みを付けた投票で面の組ごとに「同じ／逆」を決め、
  確かな組から順に（重みの差の大きい順の最大全域木）面のまとまりの中の向きを決める。まとまりごとの向きは、
  基準の面（ビューアで選んだ面）があればその面に合わせ、無ければ閉じた形は外向き（符号付き体積が正）、
  開いた形は面積の多い側に合わせる。基準の面を渡したときは、基準の面を含むまとまりだけを変える。
"""

from __future__ import annotations

import base64
from typing import Any, Iterable, Sequence

import numpy as np

from .mesh_data import b64
from .topology import DEFAULT_HOLE_TOLERANCE, _Boundary, _decode, _triangle_faces

# 法線・向きを持つ面の情報のキー（反転で符号を変える）。
_FACE_VECTOR_KEYS = ("normal", "normalAtCenter")


def normal_flips(data: dict[str, Any]) -> set[int]:
    """元のファイルに対して反転している面の ID（edits.normal_flips）。"""
    raw = (data.get("edits") or {}).get("normal_flips") if isinstance(data.get("edits"), dict) else None
    out: set[int] = set()
    for v in raw if isinstance(raw, list) else []:
        if isinstance(v, int) and not isinstance(v, bool) and v >= 0:
            out.add(v)
    return out


def valid_face_ids(data: dict[str, Any], raw: Any, limit: int = 1_000_000) -> list[int]:
    """ブラウザから来た面の ID の並びのうち、このデータにあるもの（重複は除く。並びが壊れていれば空）。"""
    n = len((data.get("mesh") or {}).get("faceRanges") or [])
    if not isinstance(raw, list):
        return []
    out: list[int] = []
    seen: set[int] = set()
    for v in raw[:limit]:
        if isinstance(v, int) and not isinstance(v, bool) and 0 <= v < n and v not in seen:
            seen.add(v)
            out.append(v)
    return out


def flip_viewer_faces(data: dict[str, Any], face_ids: Iterable[int]) -> list[int]:
    """data（ビューア用データ。base64 の配列）の面 face_ids の表裏を反転する（data を書き換える）。反転した面の ID を返す。"""
    mesh = data.get("mesh") or {}
    ranges = mesh.get("faceRanges") or []
    ids = sorted({int(f) for f in face_ids if 0 <= int(f) < len(ranges)})
    if not ids or not mesh.get("indices"):
        return []
    indices = _decode(mesh["indices"], "u4", 3).copy()
    tri_mask = np.zeros(len(indices), dtype=bool)
    for fi in ids:
        start, count = (int(x) for x in ranges[fi])
        tri_mask[start : start + count] = True
    indices[tri_mask] = indices[tri_mask][:, [0, 2, 1]]
    mesh["indices"] = b64(indices.astype(np.uint32), "u4")

    # 頂点ごとの法線・主曲率（面ごとに頂点を持つので、反転した面の三角形が使う頂点だけを裏返す）。
    verts = np.unique(indices[tri_mask].ravel())
    analysis = data.get("analysis")
    if isinstance(analysis, dict) and len(verts):
        if analysis.get("normals"):
            normals = _decode(analysis["normals"], "i2", 3).astype(np.int32)
            if int(verts.max()) < len(normals):
                normals[verts] = -normals[verts]
                analysis["normals"] = b64(np.clip(normals, -32767, 32767).astype(np.int16), "i2")
        if analysis.get("k1") and analysis.get("k2"):
            k1 = np.frombuffer(base64.b64decode(analysis["k1"]), dtype="<f4").copy()
            k2 = np.frombuffer(base64.b64decode(analysis["k2"]), dtype="<f4").copy()
            if len(k1) == len(k2) and int(verts.max()) < len(k1):
                # 表裏を逆にすると曲率の符号が逆になり、大小も入れ替わる（k1 ≥ k2 を保つ）。
                a, b = -k2[verts], -k1[verts]
                k1[verts], k2[verts] = a, b
                analysis["k1"] = b64(k1, "f4")
                analysis["k2"] = b64(k2, "f4")

    faces = data.get("faces") or []
    for fi in ids:
        if fi >= len(faces) or not isinstance(faces[fi], dict):
            continue
        face = faces[fi]
        for key in _FACE_VECTOR_KEYS:
            v = face.get(key)
            if isinstance(v, list) and len(v) == 3 and all(isinstance(x, (int, float)) for x in v):
                face[key] = [-float(x) + 0.0 for x in v]
        if isinstance(face.get("planeOffset"), (int, float)):
            face["planeOffset"] = -float(face["planeOffset"]) + 0.0
        if isinstance(face.get("concave"), bool):
            face["concave"] = not face["concave"]

    edits = data.get("edits") if isinstance(data.get("edits"), dict) else {}
    flips = normal_flips(data) ^ set(ids)
    edits["normal_flips"] = sorted(flips)
    data["edits"] = edits
    return ids


def unify_flips(
    data: dict[str, Any],
    reference: Sequence[int] = (),
    tolerance: float = DEFAULT_HOLE_TOLERANCE,
    sew_tolerance: float = 0.0,
) -> list[int]:
    """面の表裏をそろえるために反転する面の ID（data は変えない）。reference は向きを変えない基準の面。"""
    mesh = data.get("mesh") or {}
    positions = _decode(mesh.get("positions"), "f4", 3).astype(np.float64)
    indices = _decode(mesh.get("indices"), "u4", 3).astype(np.int64)
    ranges = mesh.get("faceRanges") or []
    n_faces = len(ranges)
    if not len(indices) or n_faces < 1:
        return []
    faces = data.get("faces") or []
    tri_face = _triangle_faces(ranges, len(indices))
    face_part = np.array(
        [f.get("part") if isinstance(f, dict) and isinstance(f.get("part"), int) else -1 for f in faces], dtype=np.int64
    )
    tol = tolerance if tolerance > 0 else DEFAULT_HOLE_TOLERANCE
    tris = _Boundary(positions, indices, tol, max(float(sew_tolerance), 0.0), tri_face, face_part)
    tris.match_within_tolerance()

    # 面をまたぐ辺の組（元の辺の番号）。
    pairs = list(tris.cross_edges)
    for i in np.flatnonzero(tris.partner >= 0).tolist():
        pairs.append((int(tris.boundary_index[i]), int(tris.boundary_index[tris.partner[i]])))

    tri_area = np.linalg.norm(np.cross(positions[indices[:, 1]] - positions[indices[:, 0]], positions[indices[:, 2]] - positions[indices[:, 0]]), axis=1) / 2
    face_area = np.zeros(n_faces)
    known = tri_face >= 0
    np.add.at(face_area, tri_face[known], tri_area[known])

    edges: list[tuple[float, int, int, int]] = []
    if pairs:
        xy = np.asarray(pairs, dtype=np.int64)
        x, y = xy[:, 0], xy[:, 1]
        fa = tri_face[tris._eowner[x]]
        fb = tri_face[tris._eowner[y]]
        keep = (fa >= 0) & (fb >= 0) & (fa != fb)
        x, y, fa, fb = x[keep], y[keep], fa[keep], fb[keep]
        if len(x):
            dx = tris.points[tris._eb[x]] - tris.points[tris._ea[x]]
            dy = tris.points[tris._eb[y]] - tris.points[tris._ea[y]]
            # そろっていれば両側の三角形は共有する辺を逆向きに回る。
            same = np.einsum("ij,ij->i", dx, dy) < 0
            weight = np.linalg.norm(dx, axis=1)
            lo, hi = np.minimum(fa, fb), np.maximum(fa, fb)
            key = lo * n_faces + hi
            uniq, inv = np.unique(key, return_inverse=True)
            w_same = np.bincount(inv, weights=np.where(same, weight, 0.0), minlength=len(uniq))
            w_diff = np.bincount(inv, weights=np.where(same, 0.0, weight), minlength=len(uniq))
            for k, ws, wd in zip(uniq.tolist(), w_same.tolist(), w_diff.tolist()):
                if ws == wd:
                    continue
                edges.append((abs(ws - wd), k // n_faces, k % n_faces, 0 if ws > wd else 1))
    edges.sort(key=lambda e: -e[0])

    # パリティ付きの Union-Find（rel[f] = 根に対して逆向きか）。
    parent = list(range(n_faces))
    rel = [0] * n_faces

    def find(f: int) -> tuple[int, int]:
        path = []
        while parent[f] != f:
            path.append(f)
            f = parent[f]
        root = f
        # 経路を縮める（根までのパリティを足し合わせる）。
        acc = 0
        for node in reversed(path):
            acc ^= rel[node]
            rel[node] = acc
            parent[node] = root
        return root, (rel[path[0]] if path else 0)

    for _w, a, b, parity in edges:
        ra, pa = find(a)
        rb, pb = find(b)
        if ra == rb:
            continue
        parent[rb] = ra
        rel[rb] = pa ^ pb ^ parity

    comp_of = np.empty(n_faces, dtype=np.int64)
    flip = np.zeros(n_faces, dtype=np.int64)
    for f in range(n_faces):
        r, p = find(f)
        comp_of[f] = r
        flip[f] = p

    refs = [int(f) for f in reference if 0 <= int(f) < n_faces]
    out: list[int] = []
    if refs:
        ref_of: dict[int, int] = {}
        for f in refs:
            ref_of.setdefault(int(comp_of[f]), f)
        for f in range(n_faces):
            ref = ref_of.get(int(comp_of[f]))
            if ref is not None and flip[f] != flip[ref]:
                out.append(f)
        return out

    # 閉じたまとまり（縁の辺が残らない）は外向き、開いたまとまりは面積の多い側に合わせる。
    open_comps = set()
    live = np.flatnonzero(tris.alive)
    if len(live):
        bf = tri_face[tris.tri[live]]
        open_comps = {int(comp_of[f]) for f in np.unique(bf[bf >= 0]).tolist()}
    p = positions[indices]
    tri_vol = np.einsum("ij,ij->i", p[:, 0], np.cross(p[:, 1], p[:, 2])) / 6.0
    face_vol = np.zeros(n_faces)
    np.add.at(face_vol, tri_face[known], tri_vol[known])
    for root in np.unique(comp_of).tolist():
        members = np.flatnonzero(comp_of == root)
        rel_flip = flip[members]
        if root in open_comps:
            # 反転する面積が少ない方を選ぶ。
            area_flip = float(face_area[members][rel_flip == 1].sum())
            area_keep = float(face_area[members][rel_flip == 0].sum())
            invert = area_flip > area_keep
        else:
            signed = float(np.where(rel_flip == 1, -face_vol[members], face_vol[members]).sum())
            invert = signed < 0
        target = rel_flip ^ int(invert)
        out += members[target == 1].tolist()
    return sorted(out)
