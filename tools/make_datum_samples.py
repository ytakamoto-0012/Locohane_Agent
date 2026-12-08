"""基準穴を使ったデータム位置合わせ（CAD ビューアの「位置合わせ」→「データム」）を試すためのサンプルを作る。

板金のハット（コの字）断面のブラケット（長さ 300 × 幅 200、側壁の高さ 40 mm と 25 mm、板厚 1.2 mm、曲げ R 5）に、
基準穴 2 つ（丸穴と長穴）と、それと取り違えやすい穴（おとり穴）を開けたものを、次の 3 つで書き出す。

- datum_nominal.step       … ① 公称形状（CadQuery で作るソリッド。上面 z = 0 が外側の面）
- datum_springback_fem.stl … ② スプリングバック後の FEM の結果のつもり（外側の面のシェル。2 mm・穴と曲げの近くは 1 mm、
                               穴の縁はメッシュが縁に沿う。節点ごとの細かい凹凸）。FEM の自由スプリングバックで部品全体が少し動いた
                               つもりの剛体移動を足す。
- datum_scan.stl           … ② と同じ形をスキャン（ATOS 等）したつもり（外側の面。0.6 mm の不規則な点、ノイズ、外れ点、
                               穴の縁のガタガタ、欠け）。スキャナーの座標のつもりの剛体移動を足す。

正解が一意に決まるように、スプリングバックの変形は「データムの線（y = 100。基準穴 2 つと当て面 A・B・C が載る）の上で
値も傾きも 0」にしてある。したがって正しいデータム合わせの結果は、各ファイルに足した剛体移動の逆と一致し、
合わせた後の基準穴の中心のずれ・当て面の偏差は 0 になる。正解の変換・穴の中心・データムの点は truth.json と README.txt に書く。

使い方:
    python tools/make_datum_samples.py <出力フォルダ> [--seed 1]
"""

from __future__ import annotations

import argparse
import json
import math
import struct
import sys
from pathlib import Path

import numpy as np

# ---- 形（mm）。x: 長さ方向、y: 幅方向、z: 上。外側の面 = 上面 z = 0 と側壁の外側 y = 0 / y = WIDTH。
LENGTH = 300.0
WIDTH = 200.0
HEIGHT = 40.0  # 左（y = 0）の側壁の高さ
HEIGHT_R = 25.0  # 右（y = WIDTH）の側壁の高さ（左右を非対称にして、ベストフィットが 180° 裏返った位置に落ちないように）
THICK = 1.2
BEND_R = 5.0  # 外側の曲げ R
DATUM_Y = 100.0  # データムの線

# 穴（上面の (x, y)。形はすべて角 R の四角で表す: 半幅 hx, hy、角 R rc。丸は hx = hy = rc = r、長穴は rc = 短い辺の半分）
HOLES = [
    dict(name="H1", role="基準穴 1（丸 ⌀10）", x=30.0, y=100.0, hx=5.0, hy=5.0, rc=5.0),
    dict(name="H2", role="基準穴 2（長穴 16×10、長い向き = x。H1 の方を向く）", x=270.0, y=100.0, hx=8.0, hy=5.0, rc=5.0),
    dict(name="N1", role="おとり（H1 から 16 mm、丸 ⌀6）", x=30.0, y=116.0, hx=3.0, hy=3.0, rc=3.0),
    dict(name="N2", role="おとり（H1 から 28 mm、H1 と同じ丸 ⌀10）", x=30.0, y=72.0, hx=5.0, hy=5.0, rc=5.0),
    dict(name="N3", role="おとり（H2 から 24 mm、丸 ⌀10）", x=270.0, y=124.0, hx=5.0, hy=5.0, rc=5.0),
    dict(name="N4", role="角穴 14×14（角 R 1）", x=150.0, y=60.0, hx=7.0, hy=7.0, rc=1.0),
    dict(name="N5", role="丸 ⌀20", x=150.0, y=140.0, hx=10.0, hy=10.0, rc=10.0),
    dict(name="N6", role="長穴 20×8（長い向き = y）", x=100.0, y=40.0, hx=4.0, hy=10.0, rc=4.0),
]

# 当て面（上面の点。データムの線の上）
PADS = {"A": (150.0, DATUM_Y), "B": (90.0, DATUM_Y), "C": (210.0, DATUM_Y)}

# ---- スプリングバック（データムの線 y = 100 の上では値も傾きも 0）
CURL_K = 1.2 / (DATUM_Y - BEND_R) ** 2  # 幅方向の反り: 曲げの際で +1.2 mm（上へ）
TWIST = 0.7  # ねじれ: 四隅で ±0.6 程度
FLANGE_DEG0 = 2.0  # 側壁の開き（x = 0 で 2°、x = 300 で 3.5°。外へ開く）
FLANGE_DEG1 = 1.5

# ---- 剛体移動（ファイルの座標 = T · 変形後の公称の座標）
FEM_RIGID = dict(axis=(1.0, 1.0, 0.2), deg=0.6, center=(150.0, 100.0, 0.0), shift=(0.8, -0.5, 1.5))
SCAN_RIGID = dict(axis=(0.2, -0.3, 1.0), deg=4.0, center=(150.0, 100.0, 0.0), shift=(12.0, -7.0, 5.0))

# ---- 外側の面の断面を弧長 s で表す（左の側壁の下端 → 左の曲げ → 上面 → 右の曲げ → 右の側壁の下端）
L_WALL = HEIGHT - BEND_R
L_WALL_R = HEIGHT_R - BEND_R
L_ARC = math.pi * BEND_R / 2
L_BASE = WIDTH - 2 * BEND_R
S0_ARC = L_WALL
S0_BASE = L_WALL + L_ARC
S0_ARC2 = S0_BASE + L_BASE
S0_WALL2 = S0_ARC2 + L_ARC
S_TOTAL = S0_WALL2 + L_WALL_R


def profile(s: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """弧長 s → 公称の (y, z) と外向きの法線 (ny, nz)。"""
    s = np.asarray(s, dtype=float)
    y = np.zeros_like(s)
    z = np.zeros_like(s)
    ny = np.zeros_like(s)
    nz = np.zeros_like(s)
    m = s < S0_ARC
    y[m], z[m], ny[m], nz[m] = 0.0, -HEIGHT + s[m], -1.0, 0.0
    m = (s >= S0_ARC) & (s < S0_BASE)
    t = (s[m] - S0_ARC) / BEND_R
    y[m], z[m] = BEND_R - BEND_R * np.cos(t), -BEND_R + BEND_R * np.sin(t)
    ny[m], nz[m] = -np.cos(t), np.sin(t)
    m = (s >= S0_BASE) & (s < S0_ARC2)
    y[m], z[m], ny[m], nz[m] = BEND_R + (s[m] - S0_BASE), 0.0, 0.0, 1.0
    m = (s >= S0_ARC2) & (s < S0_WALL2)
    t = (s[m] - S0_ARC2) / BEND_R
    y[m], z[m] = WIDTH - BEND_R + BEND_R * np.sin(t), -BEND_R + BEND_R * np.cos(t)
    ny[m], nz[m] = np.sin(t), np.cos(t)
    m = s >= S0_WALL2
    y[m], z[m], ny[m], nz[m] = WIDTH, -BEND_R - (s[m] - S0_WALL2), 1.0, 0.0
    return y, z, ny, nz


def base_s(y: float) -> float:
    """上面の y → 弧長 s。"""
    return S0_BASE + (y - BEND_R)


def springback(x: np.ndarray, s: np.ndarray) -> np.ndarray:
    """(x, s) → スプリングバック後の点（公称と同じ座標。剛体移動の前）。"""
    y, z, _, _ = profile(s)
    # 側壁の開き: 曲げの中心の軸のまわりに回す（曲げの弧の中で 0 → 全量に増やす）
    theta = np.radians(FLANGE_DEG0 + FLANGE_DEG1 * x / LENGTH)
    left = np.clip((S0_BASE - s) / L_ARC, 0.0, 1.0)
    right = np.clip((s - S0_ARC2) / L_ARC, 0.0, 1.0)
    alpha = -theta * left + theta * right
    cy = np.where(s < (S0_BASE + S0_ARC2) / 2, BEND_R, WIDTH - BEND_R)
    cz = -BEND_R
    vy, vz = y - cy, z - cz
    ca, sa = np.cos(alpha), np.sin(alpha)
    y2 = cy + vy * ca - vz * sa
    z2 = cz + vy * sa + vz * ca
    # 上面の反りとねじれ（側壁は曲げの際の値でそのまま動く）
    yc = np.clip(y, BEND_R, WIDTH - BEND_R) - DATUM_Y
    dz = CURL_K * yc**2 + TWIST * ((x - LENGTH / 2) / (LENGTH / 2)) * yc * np.abs(yc) / DATUM_Y**2
    return np.stack([x, y2, z2 + dz], axis=-1)


def rigid(spec: dict) -> np.ndarray:
    """回転（軸・角度・中心）と平行移動の 4×4。"""
    a = np.array(spec["axis"], dtype=float)
    a /= np.linalg.norm(a)
    t = math.radians(spec["deg"])
    K = np.array([[0, -a[2], a[1]], [a[2], 0, -a[0]], [-a[1], a[0], 0]])
    R = np.eye(3) + math.sin(t) * K + (1 - math.cos(t)) * K @ K
    c = np.array(spec["center"], dtype=float)
    T = np.eye(4)
    T[:3, :3] = R
    T[:3, 3] = c - R @ c + np.array(spec["shift"], dtype=float)
    return T


def apply(T: np.ndarray, p: np.ndarray) -> np.ndarray:
    return p @ T[:3, :3].T + T[:3, 3]


# ---- 穴（角 R の四角の符号付き距離。負が穴の中）
def hole_sdf(h: dict, x: np.ndarray, y: np.ndarray) -> np.ndarray:
    qx = np.abs(x - h["x"]) - (h["hx"] - h["rc"])
    qy = np.abs(y - h["y"]) - (h["hy"] - h["rc"])
    out = np.hypot(np.maximum(qx, 0), np.maximum(qy, 0))
    return out + np.minimum(np.maximum(qx, qy), 0) - h["rc"]


def min_sdf(x: np.ndarray, y: np.ndarray) -> np.ndarray:
    d = np.full(np.shape(x), np.inf)
    for h in HOLES:
        d = np.minimum(d, hole_sdf(h, x, y))
    return d


def hole_boundary(h: dict, step: float) -> np.ndarray:
    """穴の縁の点（上面の (x, y)）。中心からの放射の向きに縁を二分法で求め、弧長でほぼ等間隔に取り直す。"""
    t = np.linspace(0, 2 * math.pi, 2048, endpoint=False)
    dx, dy = np.cos(t), np.sin(t)
    lo, hi = np.zeros_like(t), np.full_like(t, max(h["hx"], h["hy"]) * 2)
    for _ in range(50):
        mid = (lo + hi) / 2
        inside = hole_sdf(h, h["x"] + mid * dx, h["y"] + mid * dy) < 0
        lo, hi = np.where(inside, mid, lo), np.where(inside, hi, mid)
    p = np.stack([h["x"] + lo * dx, h["y"] + lo * dy], axis=1)
    seg = np.linalg.norm(np.roll(p, -1, axis=0) - p, axis=1)
    acc = np.concatenate([[0.0], np.cumsum(seg)[:-1]])
    n = max(8, int(round(seg.sum() / step)))
    idx = np.searchsorted(acc, np.arange(n) * seg.sum() / n)
    return p[np.clip(idx, 0, len(p) - 1)]


# ---- 三角形化（(x, s) の平面で Delaunay し、穴の中の三角形を除く）
def triangulate(xs: np.ndarray, keep_fn) -> np.ndarray:
    from scipy.spatial import Delaunay

    tri = Delaunay(xs).simplices
    a, b, c = xs[tri[:, 0]], xs[tri[:, 1]], xs[tri[:, 2]]
    area = (b[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1]) - (b[:, 1] - a[:, 1]) * (c[:, 0] - a[:, 0])
    tri[area < 0] = tri[area < 0][:, [0, 2, 1]]  # (x, s) で反時計回り = 外向きの法線
    tri = tri[np.abs(area) > 1e-9]
    cen = xs[tri].mean(axis=1)
    return tri[keep_fn(cen)]


def centroid_on_base(cen: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    on_base = (cen[:, 1] > S0_BASE) & (cen[:, 1] < S0_ARC2)
    y = BEND_R + (cen[:, 1] - S0_BASE)
    return on_base, y


def grid(x0, x1, s0, s1, h):
    gx = np.arange(x0, x1 + 1e-9, h)
    gs = np.arange(s0, s1 + 1e-9, h)
    X, S = np.meshgrid(gx, gs, indexing="ij")
    return np.stack([X.ravel(), S.ravel()], axis=1)


def make_fem(rng: np.random.Generator) -> np.ndarray:
    pts = [grid(0, LENGTH, 0, S_TOTAL, 2.0)]
    # 曲げの近くは 1 mm
    pts.append(grid(0, LENGTH, S0_ARC - 3, S0_BASE + 3, 1.0))
    pts.append(grid(0, LENGTH, S0_ARC2 - 3, S0_WALL2 + 3, 1.0))
    # 穴の近くは 1 mm
    for h in HOLES:
        r = max(h["hx"], h["hy"]) + 8
        pts.append(grid(max(0, h["x"] - r), min(LENGTH, h["x"] + r), base_s(h["y"] - r), base_s(h["y"] + r), 1.0))
    p = np.unique(np.round(np.concatenate(pts), 6), axis=0)
    on_base = (p[:, 1] > S0_BASE) & (p[:, 1] < S0_ARC2)
    d = np.where(on_base, min_sdf(p[:, 0], BEND_R + p[:, 1] - S0_BASE), np.inf)
    p = p[d > 0.45]
    # 穴の縁の節点（メッシュが縁に沿う）
    edge = [hole_boundary(h, 0.8) for h in HOLES]
    e = np.concatenate(edge)
    e = np.stack([e[:, 0], base_s(0) + e[:, 1]], axis=1)
    xs = np.concatenate([p, e])

    def keep(cen):
        on, y = centroid_on_base(cen)
        return ~on | (min_sdf(cen[:, 0], y) > 0)

    tri = triangulate(xs, keep)
    P = springback(xs[:, 0], xs[:, 1])
    _, _, ny, nz = profile(xs[:, 1])
    # 節点ごとの細かい凹凸（±0.005、外向きの法線の向き）
    rough = rng.uniform(-0.005, 0.005, len(xs))
    P[:, 1] += rough * ny
    P[:, 2] += rough * nz
    return apply(rigid(FEM_RIGID), P)[tri]


def make_scan(rng: np.random.Generator, h: float = 0.6) -> np.ndarray:
    p = grid(0, LENGTH, 0, S_TOTAL, h)
    inner = (p[:, 0] > 0) & (p[:, 0] < LENGTH) & (p[:, 1] > 0) & (p[:, 1] < S_TOTAL)
    p[inner] += rng.uniform(-0.3 * h, 0.3 * h, (int(inner.sum()), 2))
    # 穴の縁はガタガタ（三角形の重心で ±0.25 mm 揺らして切る）、欠け（スキャンの穴）を 3 つ
    missing = [(55.0, base_s(100.0), 3.0), (200.0, base_s(150.0), 6.0), (120.0, S0_ARC + 2.0, 4.0)]

    def keep(cen):
        on, y = centroid_on_base(cen)
        jag = rng.uniform(-0.25, 0.25, len(cen))
        ok = ~on | (min_sdf(cen[:, 0], y) > jag)
        for mx, ms, mr in missing:
            ok &= (cen[:, 0] - mx) ** 2 + (cen[:, 1] - ms) ** 2 > mr * mr
        return ok

    tri = triangulate(p, keep)
    # 外周の点は乱していないので、外周に沿った細長い三角形ができる。スキャンには無いので除く。
    e = np.linalg.norm(p[tri] - p[np.roll(tri, 1, axis=1)], axis=2).max(axis=1)
    tri = tri[e < 3 * h]
    P = springback(p[:, 0], p[:, 1])
    _, _, ny, nz = profile(p[:, 1])
    noise = rng.normal(0, 0.01, len(p))
    idx = rng.choice(len(p), size=300, replace=False)
    noise[idx] += rng.choice([-0.15, 0.15], size=len(idx))
    P[:, 1] += noise * ny
    P[:, 2] += noise * nz
    return apply(rigid(SCAN_RIGID), P)[tri]


def write_stl(path: Path, tris: np.ndarray, header: str) -> None:
    n = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
    ln = np.linalg.norm(n, axis=1, keepdims=True)
    n = np.where(ln > 0, n / np.where(ln > 0, ln, 1), 0.0)
    rec = np.zeros(len(tris), dtype=[("n", "<f4", (3,)), ("v", "<f4", (9,)), ("a", "<u2")])
    rec["n"] = n
    rec["v"] = tris.reshape(-1, 9)
    with path.open("wb") as f:
        f.write(header.encode("ascii", "replace")[:80].ljust(80, b" "))
        f.write(struct.pack("<I", len(tris)))
        f.write(rec.tobytes())


def make_step(path: Path) -> None:
    import cadquery as cq

    outer = cq.Workplane("YZ").center(WIDTH / 2, -HEIGHT / 2).rect(WIDTH, HEIGHT).extrude(LENGTH)
    outer = outer.edges("|X and >Z").fillet(BEND_R)
    inner_h = HEIGHT - THICK + 2
    inner = (
        cq.Workplane("YZ")
        .center(WIDTH / 2, -THICK - inner_h / 2)
        .rect(WIDTH - 2 * THICK, inner_h)
        .extrude(LENGTH)
        .edges("|X and >Z")
        .fillet(BEND_R - THICK)
    )
    body = outer.cut(inner)
    # 右の側壁を HEIGHT_R で切る
    body = body.cut(cq.Workplane("XY").box(LENGTH + 2, WIDTH / 2 + 2, HEIGHT, centered=(False, False, False)).translate((-1, WIDTH / 2, -HEIGHT - HEIGHT_R)))
    for h in HOLES:
        w, d = 2 * h["hx"], 2 * h["hy"]
        sk = cq.Workplane("XY").workplane(offset=1).center(h["x"], h["y"])
        if h["rc"] >= min(h["hx"], h["hy"]) - 1e-9:
            if abs(h["hx"] - h["hy"]) < 1e-9:
                cutter = sk.circle(h["rc"]).extrude(-(THICK + 2))
            else:
                angle = 0 if h["hx"] > h["hy"] else 90
                cutter = sk.slot2D(max(w, d), min(w, d), angle).extrude(-(THICK + 2))
        else:
            cutter = sk.rect(w, d).extrude(-(THICK + 2)).edges("|Z").fillet(h["rc"])
        body = body.cut(cutter)
    cq.exporters.export(body, str(path))


def describe(T: np.ndarray) -> dict:
    R = T[:3, :3]
    ang = math.degrees(math.acos(max(-1.0, min(1.0, (np.trace(R) - 1) / 2))))
    return {"matrix": np.round(T, 9).tolist(), "rotation_deg": round(ang, 6), "translation": np.round(T[:3, 3], 6).tolist()}


def truth(name: str, T: np.ndarray) -> dict:
    holes = {}
    for h in HOLES[:2]:
        c = np.array([[h["x"], h["y"], 0.0]])
        holes[h["name"]] = {
            "center_in_file": np.round(apply(T, c)[0], 4).tolist(),
            "axis_in_file": np.round(T[:3, :3] @ np.array([0, 0, 1.0]), 6).tolist(),
        }
    return {
        "file": name,
        "file_from_nominal": describe(T),
        "expected_alignment_file_to_nominal": describe(np.linalg.inv(T)),
        "datum_holes": holes,
    }


README = """データム（基準穴）位置合わせのサンプル（tools/make_datum_samples.py で生成）

板金のハット断面のブラケット（長さ {L:.0f} × 幅 {W:.0f}、側壁の高さ y = 0 側 {H:.0f} mm・y = {W:.0f} 側 {HR:.0f} mm、板厚 {t}、
外側の曲げ R {R:.0f}）。単位 mm。公称の座標: x = 0〜{L:.0f}（長さ）、y = 0〜{W:.0f}（幅）、上面（外側）z = 0、側壁は下。

ファイル
  datum_nominal.step        ① 公称形状のソリッド。上面 z = 0 が外側、穴は z 方向に貫通。
  datum_springback_fem.stl  ② スプリングバック後の FEM のつもり。外側の面（上面・曲げ・側壁の外側）だけのシェル。
                               2 mm（穴と曲げの近くは 1 mm）、穴の縁にメッシュが沿う、節点の凹凸 ±0.005。
  datum_scan.stl            ② と同じ形をスキャンしたつもり。外側の面だけ。0.6 mm の不規則な点、ノイズ σ 0.01、
                               外れ点 ±0.15 を 300 個、穴の縁のガタガタ ±0.25、欠け 3 つ（1 つは H1 から 25 mm）。
  truth.json                正解（下と同じ内容を機械で読める形で）

穴（上面の (x, y)）
{holes}

当て面（データムの点。上面 z = 0）
{pads}

スプリングバック（② とスキャン共通。データムの線 y = {DY:.0f} の上では値も傾きも 0）
  - 幅方向の反り: 上面の曲げの際（y = {R:.0f}, {W2:.0f}）で +1.2（上へ）。y = {DY:.0f} からの距離の 2 乗。
  - ねじれ: 上面の四隅で約 ±0.6（x = 0 側と x = {L:.0f} 側で逆向き）。
  - 側壁の開き: x = 0 で {F0}°、x = {L:.0f} で {F1}°（外へ開く。y = 0 側の側壁の下端で外へ 1.2〜2.1、y = {W:.0f} 側で 0.7〜1.3 ほど）。

剛体移動（ファイルの座標 = T · 変形後の座標。正しいデータム合わせはこの逆）
  FEM : 回転 {fem_deg}°（軸 {fem_axis}、中心 {fem_c}）＋ 平行移動 {fem_t}
  スキャン: 回転 {scan_deg}°（軸 {scan_axis}、中心 {scan_c}）＋ 平行移動 {scan_t}

正しく合ったときの期待値
  - 基準穴 H1・H2 のピンの軸からの穴の中心のずれ: 0（ピン径 = 穴径なら隙間 0）。
  - 当て面 A・B・C の偏差: ほぼ 0（ノイズの分だけ）。
  - データムの線 y = {DY:.0f} に沿って偏差 0、上面の縁（y = {R:.0f}, {W2:.0f}）で約 +1.2 ± 0.6（ねじれ）、
    y = 0 側の側壁の下端で外へ 1.2〜2.1（y = {W:.0f} 側は 0.7〜1.3）。
  - 合わせた変換は truth.json の expected_alignment_file_to_nominal（回転・平行移動とも）と一致する。
  ※ ベストフィットだけだと変形が全体にならされ、データムの線の上でも偏差が出る（こちらが正しい挙動）。

試し方
  1. ① datum_nominal.step を開き、② datum_springback_fem.stl（とスキャン）を比較モデルに足す。
  2. 位置合わせ → ベストフィット（大まかに合わせる）。
  3. データム: 穴1 = H1 の縁（x = 30, y = 100、⌀10）、穴2 = H2 の縁（x = 270, y = 100、長穴）、A = (150, 100, 0)。
     必要なら B = (90, 100, 0)、C = (210, 100, 0)。「優先」で「適用」。
  4. 結果の穴の中心のずれ・変換を上の期待値と比べる。
"""


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("out", type=Path, help="出力フォルダ")
    ap.add_argument("--seed", type=int, default=1)
    args = ap.parse_args()
    out: Path = args.out
    out.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(args.seed)

    make_step(out / "datum_nominal.step")
    fem = make_fem(rng)
    write_stl(out / "datum_springback_fem.stl", fem, "Locohane sample: datum springback FEM")
    scan = make_scan(rng)
    write_stl(out / "datum_scan.stl", scan, "Locohane sample: datum scan")

    T_fem, T_scan = rigid(FEM_RIGID), rigid(SCAN_RIGID)
    data = {
        "units": "mm",
        "holes": HOLES,
        "pads": {k: [v[0], v[1], 0.0] for k, v in PADS.items()},
        "springback": {"curl_at_bend_edge": 1.2, "twist": TWIST, "flange_deg": [FLANGE_DEG0, FLANGE_DEG0 + FLANGE_DEG1]},
        "fem": truth("datum_springback_fem.stl", T_fem),
        "scan": truth("datum_scan.stl", T_scan),
    }
    (out / "truth.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def fmt(v):
        return "(" + ", ".join(f"{x:g}" for x in v) + ")"

    holes = "\n".join(
        f"  {h['name']} {h['role']}: 中心 ({h['x']:.0f}, {h['y']:.0f})、外形 {2 * h['hx']:.0f} × {2 * h['hy']:.0f}" for h in HOLES
    )
    pads = "\n".join(f"  {k}: ({v[0]:.0f}, {v[1]:.0f}, 0)" for k, v in PADS.items())
    (out / "README.txt").write_text(
        README.format(
            L=LENGTH, W=WIDTH, H=HEIGHT, HR=HEIGHT_R, t=THICK, R=BEND_R, W2=WIDTH - BEND_R, DY=DATUM_Y,
            holes=holes, pads=pads, F0=FLANGE_DEG0, F1=FLANGE_DEG0 + FLANGE_DEG1,
            fem_deg=FEM_RIGID["deg"], fem_axis=fmt(FEM_RIGID["axis"]), fem_c=fmt(FEM_RIGID["center"]), fem_t=fmt(FEM_RIGID["shift"]),
            scan_deg=SCAN_RIGID["deg"], scan_axis=fmt(SCAN_RIGID["axis"]), scan_c=fmt(SCAN_RIGID["center"]), scan_t=fmt(SCAN_RIGID["shift"]),
        ),
        encoding="utf-8",
    )
    print(f"{out / 'datum_nominal.step'}")
    for name, t in [("datum_springback_fem.stl", fem), ("datum_scan.stl", scan)]:
        print(f"{out / name}: {len(t)} triangles")
    return 0


if __name__ == "__main__":
    sys.exit(main())
