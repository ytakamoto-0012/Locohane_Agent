"""ビューア用データを、ブラウザへ送る形（パッケージ）にする・読み戻す。

ビューア用データ（src/cad/mesh_data.py）をそのまま 1 本の JSON で送ると、曲面の多い STL では
三角形 100 万個で 500MB を超え、ブラウザが 1 本の文字列として扱える長さ（約 5.4 億文字）に届く。
そこで、ブラウザへは次の形のファイルを HTTP（app.py の GET /locohane/cad/data/{id}）で渡す。

    b"LCVD" | u32 版 | u32 ヘッダーの長さ | ヘッダー（UTF-8 の JSON） | 塊…

- ヘッダー: {"data": 大きな項目を除いたビューア用データ, "blobs": [{"path", "type", "offset", "length"}, ...]}
- type "bytes": base64 だった配列（三角形の座標・番号・色、エッジ・頂点・穴の縁の座標、比較の重ね表示）を
  復号したそのままのバイト列（比較モデルは path に並びの番号が入る。例 ["comparisons", 0, "positions"]）。offset は 8 の倍数（ブラウザで Float32Array 等として直接見るため）。
- type "json": 要素の一覧（faces・edgeList・vertexList・parts・holeList・outerList）を JSON_CHUNK_ITEMS 件ずつに分けた JSON の配列。
  同じ path の塊を順につなげると元の一覧になる。

圧縮（write_package の compress。[cad_viewer] package_compression）するときは版を 2 にし、ヘッダーを zlib（deflate）で
縮めて書く（ヘッダーの長さは縮めた後の長さ）。塊も縮めて小さくなるものは縮め、その塊に "encoding": "deflate" と
"rawLength"（元の長さ）を付ける。ブラウザは DecompressionStream("deflate") で戻す。面・エッジの一覧（JSON）は 1/4 ほどに
なるので、別の PC から LAN 越しに開くときの転送が短くなる。縮めるのは塊ごとに並列に行う（zlib は GIL を外して動く）。

LLM が読む viewer_data（`json_query` で読む JSON ファイル）はこれまでどおりで、このパッケージは
ブラウザへ送るためだけに作る（frontend/src/components/cad/cadData.ts の parseCadPackage が読む）。
数値はすべてリトルエンディアン。
"""

from __future__ import annotations

import base64
import json
import os
import struct
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from . import fastjson

MAGIC = b"LCVD"
VERSION = 1
# 圧縮したパッケージの版（ヘッダーが deflate。塊は "encoding" があるものだけ deflate）。
VERSION_COMPRESSED = 2
# これより小さい塊は縮めない（縮めても転送はほとんど変わらず、ブラウザで戻す手間だけ増える）。
COMPRESS_MIN_BYTES = 64 * 1024
# zlib の圧縮の強さ。1（最も速い）でも JSON は 1/4 ほどになり、強くしても数 % しか縮まらず数倍遅くなる。
COMPRESS_LEVEL = 1
_ALIGN = 8
# 1 つの JSON の塊に入れる要素の数（1 要素は数百バイト〜数 KB なので、塊は数 MB〜数十 MB に収まる）。
JSON_CHUNK_ITEMS = 20000
# 一覧（JSON の塊に分ける）のキー。
LIST_KEYS = ("faces", "edgeList", "vertexList", "parts", "holeList", "outerList")
# base64 の配列（バイト列にする）の場所。
BYTES_PATHS = (
    ("mesh", "positions"),
    ("mesh", "indices"),
    ("mesh", "colors"),
    ("edges", "positions"),
    ("vertices", "positions"),
    ("holes", "positions"),
    ("outers", "positions"),
    ("diff", "added", "positions"),
    ("diff", "added", "indices"),
    ("diff", "removed", "positions"),
    ("diff", "removed", "indices"),
    # ゼブラ・曲率の表示（src/cad/analysis.py）と、基準モデル・偏差（src/cad/align.py）。
    ("analysis", "normals"),
    ("analysis", "k1"),
    ("analysis", "k2"),
)
# 比較モデル ② ③ ④（comparisons の i 番目。① と同じ形のビューア用データ）でバイト列にする項目（BYTES_PATHS に加えて）。
COMPARISON_BYTES_KEYS = (("deviation", "values"),)
# ブラウザでは使わない項目（偏差を測る ① の細かい三角形。大きいので送らない）と、前の版の基準モデル・偏差
# （① の頂点の偏差。今は比較モデルの側に持つ）。
DROP_KEYS = ("baseSurface", "reference", "deviation")


class PackageError(ValueError):
    """パッケージとして読めない。"""


def _get(data: dict, path: tuple[str | int, ...]) -> Any:
    node: Any = data
    for key in path:
        if isinstance(key, int):
            if not isinstance(node, list) or not 0 <= key < len(node):
                return None
        elif not isinstance(node, dict) or key not in node:
            return None
        node = node[key]
    return node


def _bytes_paths(data: dict) -> list[tuple[str | int, ...]]:
    """data の中の、バイト列にする base64 の配列の場所（比較モデルは並びの番号を含む）。"""
    paths: list[tuple[str | int, ...]] = list(BYTES_PATHS)
    comparisons = data.get("comparisons")
    if isinstance(comparisons, list):
        for i in range(len(comparisons)):
            paths += [("comparisons", i, *keys) for keys in (*BYTES_PATHS, *COMPARISON_BYTES_KEYS)]
    return paths


def _list_paths(data: dict) -> list[tuple[str | int, ...]]:
    """JSON の塊に分ける一覧の場所（比較モデルの一覧は並びの番号を含む）。"""
    paths: list[tuple[str | int, ...]] = [(k,) for k in LIST_KEYS]
    comparisons = data.get("comparisons")
    if isinstance(comparisons, list):
        for i in range(len(comparisons)):
            paths += [("comparisons", i, k) for k in LIST_KEYS]
    return paths


def _copy_without(data: dict) -> dict:
    """大きな項目（塊にするもの）を除いた浅いコピー（入れ子の dict・list は、除く項目がある分だけコピーする）。"""
    out = {k: v for k, v in data.items() if k not in LIST_KEYS and k not in DROP_KEYS}
    copied: set[tuple[str | int, ...]] = set()

    def parent(path: tuple[str | int, ...]) -> Any:
        node: Any = out
        for depth, key in enumerate(path[:-1]):
            sub = path[: depth + 1]
            if sub not in copied:
                node[key] = list(node[key]) if isinstance(node[key], list) else dict(node[key])
                copied.add(sub)
            node = node[key]
        return node

    for path in _bytes_paths(data):
        if isinstance(_get(data, path), str):
            parent(path)[path[-1]] = None
    for path in _list_paths(data):
        if len(path) > 1 and isinstance(_get(data, path), list):
            parent(path).pop(path[-1], None)
    return out


def write_package(data: dict, path: Path, *, compress: bool = False) -> int:
    """data をパッケージにして path へ書く（同じフォルダの一時ファイルに書いてから置き換える）。書いた大きさを返す。

    compress=True なら版 2（ヘッダーと大きな塊を deflate で縮める）で書く。
    """
    blobs: list[dict[str, Any]] = []
    payloads: list[bytes] = []
    for bpath in _bytes_paths(data):
        value = _get(data, bpath)
        if isinstance(value, str):
            blobs.append({"path": list(bpath), "type": "bytes"})
            payloads.append(base64.b64decode(value))
    for lpath in _list_paths(data):
        items = _get(data, lpath)
        if not isinstance(items, list):
            continue
        for start in range(0, max(len(items), 1), JSON_CHUNK_ITEMS):
            blobs.append({"path": list(lpath), "type": "json"})
            payloads.append(fastjson.dumps(items[start : start + JSON_CHUNK_ITEMS]))
    if compress:
        payloads = _compress_blobs(blobs, payloads)

    base = _copy_without(data)
    # ヘッダーの長さで塊の位置が変わるので、ヘッダーの場所（reserved バイト）に収まるまで組み直す。収まった
    # ヘッダーの後ろの余りは 0 で埋める（ヘッダーの長さの欄には実際の長さを書く）。場所は広げる一方なので数回で収まる
    # （縮めたヘッダーは位置の桁で長さが増えたり減ったりするので、長さが一致するまでは待たない）。
    reserved = 0
    for _ in range(10):
        offset = _pad(12 + reserved)
        for blob, payload in zip(blobs, payloads):
            blob["offset"], blob["length"] = offset, len(payload)
            offset = _pad(offset + len(payload))
        header = fastjson.dumps({"data": base, "blobs": blobs})
        if compress:
            header = zlib.compress(header, COMPRESS_LEVEL)
        if len(header) <= reserved:
            break
        reserved = len(header) + (64 if compress else 0)
    else:  # pragma: no cover - 桁が増えるのは高々数回
        raise PackageError("could not lay out the package header")

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.part")
    try:
        with tmp.open("wb") as f:
            f.write(MAGIC + struct.pack("<II", VERSION_COMPRESSED if compress else VERSION, len(header)) + header)
            pos = 12 + len(header)
            for blob, payload in zip(blobs, payloads):
                f.write(b"\0" * (blob["offset"] - pos))
                f.write(payload)
                pos = blob["offset"] + len(payload)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    return path.stat().st_size


def _compress_blobs(blobs: list[dict[str, Any]], payloads: list[bytes]) -> list[bytes]:
    """大きな塊を deflate で縮める（縮んだものだけ。blobs に encoding・rawLength を付ける）。塊ごとに並列に縮める。"""
    targets = [i for i, p in enumerate(payloads) if len(p) >= COMPRESS_MIN_BYTES]
    if not targets:
        return payloads
    workers = max(1, min(len(targets), os.cpu_count() or 1, 16))
    if workers == 1:
        packed = [zlib.compress(payloads[i], COMPRESS_LEVEL) for i in targets]
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            packed = list(pool.map(lambda i: zlib.compress(payloads[i], COMPRESS_LEVEL), targets))
    out = list(payloads)
    for i, small in zip(targets, packed):
        if len(small) < len(out[i]):
            blobs[i]["encoding"] = "deflate"
            blobs[i]["rawLength"] = len(out[i])
            out[i] = small
    return out


def _pad(n: int) -> int:
    return (n + _ALIGN - 1) // _ALIGN * _ALIGN


def read_package(path: Path) -> dict:
    """パッケージを元のビューア用データ（base64 の配列を含む dict）に戻す（テスト・確認用）。"""
    raw = Path(path).read_bytes()
    if len(raw) < 12 or raw[:4] != MAGIC:
        raise PackageError("not a 3D viewer package")
    version, header_len = struct.unpack_from("<II", raw, 4)
    if version not in (VERSION, VERSION_COMPRESSED):
        raise PackageError(f"unsupported package version {version}")
    header_raw = raw[12 : 12 + header_len]
    if version == VERSION_COMPRESSED:
        header_raw = zlib.decompress(header_raw)
    header = json.loads(header_raw.decode("utf-8"))
    data = header["data"]
    for blob in header["blobs"]:
        chunk = raw[blob["offset"] : blob["offset"] + blob["length"]]
        if blob.get("encoding") == "deflate":
            chunk = zlib.decompress(chunk)
        keys = blob["path"]
        node = data
        for key in keys[:-1]:
            node = node[key] if isinstance(key, int) else node.setdefault(key, {})
        if blob["type"] == "bytes":
            node[keys[-1]] = base64.b64encode(chunk).decode("ascii")
        else:
            node.setdefault(keys[-1], []).extend(json.loads(chunk.decode("utf-8")))
    return data
