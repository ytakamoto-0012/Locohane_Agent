"""3 点ゲージ・砥石（CAD ビューアの面ひずみ解析）を試すためのサンプル STL を作る。numpy だけで動く。

ドアアウター風の外板（600 × 400 mm、二方向に曲がった面に小径 R のキャラクターラインが 1 本）を、車両座標
（外板の外向き = −Y）に置いて、次の 3 つを書き出す。面の外側（車外側）が表（三角形の巻き方向・ファイルの法線とも）。

- panel_nominal.stl         … ① 公称形状。2 mm の一様なメッシュ。
- panel_springback_fem.stl  … ② スプリングバック後の FEM の結果（AutoForm・PAM-STAMP の出力のつもり）。
    1〜8 mm の適応細分化（細分化の境目にぶら下がり節点がある、つなぎ目の合わないメッシュ）、節点ごとの細かい凹凸、
    キャラクターライン付近のメッシュエラー（節点の尖り・潰れた三角形）、全体のゆるいねじれと、下の面ひずみ。
- panel_scan.stl            … ② と同じ形をスキャン（ATOS 等）したつもり。0.8 mm の不規則な格子、ノイズ、
    欠け（穴）、外れ点。

面ひずみ（② と スキャンに入れる。高さは外向きが正、mm）:
    D1 キャラクターラインのすぐ下の面落ち  −0.040（ラインに沿って長い）
    D2 中央付近のヒケ                      −0.025（丸い）
    D3 キャラクターラインの上の波打ち      ±0.012（波長 90 mm）
    D4 下の方の凸                          +0.020（丸い）
位置と大きさは出力先の README.txt に書く。

使い方:
    python tools/make_panel_samples.py <出力フォルダ>
"""

from __future__ import annotations

import argparse
import math
import struct
import sys
from pathlib import Path

import numpy as np

# 外板の大きさ（u: 車の前後 = X、v: 上下 = Z）と、車両座標での置き場所。
SIZE_U = 600.0
SIZE_V = 400.0
ORIGIN = np.array([2800.0, -800.0, 500.0])

# 形: 二方向の曲がり（半径）とキャラクターライン（v = LINE_V で外側へ折れる。折れの角度の正接 LINE_K、丸みの幅 LINE_RHO）。
R_U = 8000.0
R_V = 2500.0
LINE_V = 280.0
LINE_K = 0.18
LINE_RHO = 0.25  # 折れ目の最小の曲率半径 ≒ 4·ρ/k ≒ 5.6 mm

# 面ひずみ（中心 u, v、大きさ、広がり）
DEFECTS = {
    "D1": dict(kind="キャラクターラインのすぐ下の面落ち", u=200.0, v=LINE_V - 12.0, amp=-0.040, su=25.0, sv=8.0),
    "D2": dict(kind="中央付近のヒケ", u=330.0, v=170.0, amp=-0.025, su=12.0, sv=12.0),
    "D3": dict(kind="キャラクターラインの上の波打ち（u = 380〜560 で ±、波長 90 mm）", u=470.0, v=LINE_V + 25.0, amp=0.012, su=90.0, sv=10.0),
    "D4": dict(kind="下の方の凸", u=140.0, v=90.0, amp=0.020, su=10.0, sv=10.0),
}
# 全体のゆるいスプリングバック（ねじれ。端で 0.6 mm 程度。3 点ゲージにはほとんど出ない）
TWIST = 0.6


def nominal_w(u: np.ndarray, v: np.ndarray) -> np.ndarray:
    """公称形状の外向きの高さ。"""
    w = -((u - SIZE_U / 2) ** 2) / (2 * R_U) - ((v - SIZE_V / 2) ** 2) / (2 * R_V)
    x = (v - LINE_V) / LINE_RHO
    softplus = np.where(x > 30, x, np.log1p(np.exp(np.minimum(x, 30))))
    return w - LINE_K * LINE_RHO * softplus


def defects_w(u: np.ndarray, v: np.ndarray) -> np.ndarray:
    """面ひずみとスプリングバックの高さ（公称形状に足す）。"""
    w = TWIST * (u / SIZE_U - 0.5) * (v / SIZE_V - 0.5) * 4
    for name, d in DEFECTS.items():
        if name == "D3":
            band = np.exp(-(((v - d["v"]) / d["sv"]) ** 2)) * ((u > 380) & (u < 560))
            w = w + d["amp"] * np.sin(2 * math.pi * (u - 380) / d["su"]) * band
        else:
            w = w + d["amp"] * np.exp(-(((u - d["u"]) / d["su"]) ** 2) / 2 - (((v - d["v"]) / d["sv"]) ** 2) / 2)
    return w


def to_world(u: np.ndarray, v: np.ndarray, w: np.ndarray) -> np.ndarray:
    """(u, v, 外向きの高さ) → 車両座標（外向き = −Y）。"""
    return np.stack([ORIGIN[0] + u, ORIGIN[1] - w, ORIGIN[2] + v], axis=-1)


def write_stl(path: Path, tris: np.ndarray, header: str) -> None:
    """バイナリ STL（tris: (n, 3, 3)）。外向き（−Y 側）が表になるよう巻き方向をそろえ、法線も書く。"""
    tris = tris.astype(np.float64)
    n = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
    flip = n[:, 1] > 0  # 外向きは −Y
    tris[flip] = tris[flip][:, [0, 2, 1]]
    n[flip] = -n[flip]
    length = np.linalg.norm(n, axis=1, keepdims=True)
    n = np.where(length > 0, n / np.where(length > 0, length, 1), 0.0)
    rec = np.zeros(len(tris), dtype=[("n", "<f4", (3,)), ("v", "<f4", (9,)), ("a", "<u2")])
    rec["n"] = n
    rec["v"] = tris.reshape(-1, 9)
    with path.open("wb") as f:
        f.write(header.encode("ascii", "replace")[:80].ljust(80, b" "))
        f.write(struct.pack("<I", len(tris)))
        f.write(rec.tobytes())


def grid_tris(nu: int, nv: int, pos: np.ndarray) -> np.ndarray:
    """(nu+1)×(nv+1) の格子の点 pos (.., 3) から三角形 (n, 3, 3)。"""
    i, j = np.meshgrid(np.arange(nu), np.arange(nv), indexing="ij")
    a = pos[i, j]
    b = pos[i + 1, j]
    c = pos[i + 1, j + 1]
    d = pos[i, j + 1]
    t1 = np.stack([a, b, c], axis=-2).reshape(-1, 3, 3)
    t2 = np.stack([a, c, d], axis=-2).reshape(-1, 3, 3)
    return np.concatenate([t1, t2])


def make_nominal(h: float = 2.0) -> np.ndarray:
    nu, nv = int(SIZE_U / h), int(SIZE_V / h)
    u, v = np.meshgrid(np.linspace(0, SIZE_U, nu + 1), np.linspace(0, SIZE_V, nv + 1), indexing="ij")
    return grid_tris(nu, nv, to_world(u, v, nominal_w(u, v)))


def fem_size(cu: float, cv: float) -> float:
    """セルの中心での要素の大きさ（キャラクターライン・面ひずみの近くほど細かい。AutoForm の適応細分化のつもり）。"""
    d = abs(cv - LINE_V)
    for name, df in DEFECTS.items():
        if name == "D3":
            continue
        d = min(d, math.hypot((cu - df["u"]) / 2, cv - df["v"]))
    if d < 12:
        return 1.0
    if d < 24:
        return 2.0
    if d < 40:
        return 4.0
    return 8.0


def make_fem(rng: np.random.Generator) -> np.ndarray:
    """適応細分化（つなぎ目の合わないぶら下がり節点のある）メッシュ。"""
    cells: list[tuple[float, float, float]] = []

    def rec(u: float, v: float, s: float) -> None:
        if s > 1.0 and fem_size(u + s / 2, v + s / 2) < s:
            h = s / 2
            for du in (0, h):
                for dv in (0, h):
                    rec(u + du, v + dv, h)
            return
        cells.append((u, v, s))

    for u0 in np.arange(0, SIZE_U, 8.0):
        for v0 in np.arange(0, SIZE_V, 8.0):
            rec(float(u0), float(v0), 8.0)
    c = np.array(cells)
    u, v, s = c[:, 0], c[:, 1], c[:, 2]
    corners_u = np.stack([u, u + s, u + s, u], axis=1)
    corners_v = np.stack([v, v, v + s, v + s], axis=1)
    # 節点ごとの細かい凹凸（同じ位置の節点は同じ値。±0.008 mm）
    keys = np.round(corners_u * 8).astype(np.int64) * 100000 + np.round(corners_v * 8).astype(np.int64)
    uniq, inv = np.unique(keys, return_inverse=True)
    rough = rng.uniform(-0.008, 0.008, len(uniq))
    # メッシュエラー: キャラクターラインの近くの節点に尖り（±0.06 mm）
    uk = (uniq // 100000) / 8.0
    vk = (uniq % 100000) / 8.0
    near_line = np.flatnonzero(np.abs(vk - LINE_V) < 2.0)
    spikes = rng.choice(near_line, size=min(25, len(near_line)), replace=False)
    rough[spikes] += rng.choice([-0.06, 0.06], size=len(spikes))
    del uk
    w = nominal_w(corners_u, corners_v) + defects_w(corners_u, corners_v) + rough[inv.reshape(corners_u.shape)]
    p = to_world(corners_u, corners_v, w)  # (cells, 4, 3)
    t1 = p[:, [0, 1, 2]]
    t2 = p[:, [0, 2, 3]]
    tris = np.concatenate([t1, t2])
    # メッシュエラー: キャラクターラインの上に潰れた三角形（3 点がほぼ一直線）を足す
    su = rng.uniform(20, SIZE_U - 20, 30)
    a = np.stack([su, np.full_like(su, LINE_V)], axis=1)
    bad = []
    for uu, vv in a:
        us = np.array([uu, uu + 0.5, uu + 1.0])
        vs = np.array([vv, vv + 1e-4, vv])
        bad.append(to_world(us, vs, nominal_w(us, vs) + defects_w(us, vs)))
    return np.concatenate([tris, np.array(bad)])


def make_scan(rng: np.random.Generator, h: float = 0.8) -> np.ndarray:
    nu, nv = int(SIZE_U / h), int(SIZE_V / h)
    u, v = np.meshgrid(np.linspace(0, SIZE_U, nu + 1), np.linspace(0, SIZE_V, nv + 1), indexing="ij")
    inner = np.zeros_like(u, dtype=bool)
    inner[1:-1, 1:-1] = True
    u = u + np.where(inner, rng.uniform(-0.25 * h, 0.25 * h, u.shape), 0)
    v = v + np.where(inner, rng.uniform(-0.25 * h, 0.25 * h, v.shape), 0)
    w = nominal_w(u, v) + defects_w(u, v) + rng.normal(0, 0.008, u.shape)
    # 外れ点（±0.1 mm）
    idx = rng.choice(u.size, size=300, replace=False)
    w.flat[idx] += rng.choice([-0.1, 0.1], size=len(idx))
    tris = grid_tris(nu, nv, to_world(u, v, w))
    # 欠け（スキャンの穴）: 丸い穴 4 つ
    cu = (tris[:, :, 0].mean(axis=1)) - ORIGIN[0]
    cv = (tris[:, :, 2].mean(axis=1)) - ORIGIN[2]
    keep = np.ones(len(tris), dtype=bool)
    for hu, hv, hr in [(90.0, 330.0, 6.0), (420.0, 120.0, 4.0), (520.0, 60.0, 8.0), (260.0, 200.0, 3.0)]:
        keep &= (cu - hu) ** 2 + (cv - hv) ** 2 > hr * hr
    return tris[keep]


README = """3 点ゲージ・砥石のサンプル（tools/make_panel_samples.py で生成）

ドアアウター風の外板 600 x 400 mm。車両座標で X = 2800〜3400（前後 = u）、Z = 500〜900（上下 = v）、
外側（車外）= -Y。面の外側が表。単位は mm。

ファイル
  panel_nominal.stl         ① 公称形状（2 mm の一様メッシュ）
  panel_springback_fem.stl  ② スプリングバック後の FEM の結果のつもり
                              1〜8 mm の適応細分化（ぶら下がり節点）、節点ごとの凹凸 ±0.008、
                              キャラクターライン付近の尖り（±0.06 の節点 25 個）と潰れた三角形 30 個、
                              全体のねじれ（端で 0.6 程度）、下の面ひずみ
  panel_scan.stl            ② と同じ形をスキャンしたつもり（0.8 mm の不規則な格子、ノイズ σ 0.008、
                              外れ点 ±0.1 を 300 個、穴 4 つ）

形
  二方向に曲がった面（前後 R {r_u:.0f}、上下 R {r_v:.0f}）と、v = {line_v:.0f}（Z = {line_z:.0f}）の
  キャラクターライン（外側へ約 {line_deg:.0f}° 折れる。最小の曲率半径 約 {line_r:.1f} mm）

面ひずみ（② とスキャンに入れたもの。高さは外向きが正）
{defects}

見方の例
  - ① を開いて ② を比較に足し、3 点ゲージ（ピッチ 100、① との差）。D1〜D4 が出て、ほかは緑（±0.01）になるはず。
  - ② だけで 3 点ゲージ（単体）。形の曲率の分（ピッチ 100 で上下方向に約 0.5、前後方向に約 0.16）が全体に乗る。
    向き x（前後）にすると曲率の小さい向きになり、面ひずみが見やすい。
  - 平滑化半径を 0（自動）と小さい値（例 0.5）で比べると、節点の凹凸・スキャンのノイズの拾い方の違いが分かる。
"""


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("out", type=Path, help="出力フォルダ")
    ap.add_argument("--seed", type=int, default=1)
    args = ap.parse_args()
    out: Path = args.out
    out.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(args.seed)

    nominal = make_nominal()
    write_stl(out / "panel_nominal.stl", nominal, "Locohane sample: panel nominal")
    fem = make_fem(rng)
    write_stl(out / "panel_springback_fem.stl", fem, "Locohane sample: panel springback FEM")
    scan = make_scan(rng)
    write_stl(out / "panel_scan.stl", scan, "Locohane sample: panel scan")

    lines = []
    for name, d in DEFECTS.items():
        x = ORIGIN[0] + d["u"]
        z = ORIGIN[2] + d["v"]
        lines.append(f"  {name} {d['kind']}: 高さ {d['amp']:+.3f}、中心 X = {x:.0f}、Z = {z:.0f}（u = {d['u']:.0f}、v = {d['v']:.0f}）")
    (out / "README.txt").write_text(
        README.format(
            r_u=R_U,
            r_v=R_V,
            line_v=LINE_V,
            line_z=ORIGIN[2] + LINE_V,
            line_deg=math.degrees(math.atan(LINE_K)),
            line_r=4 * LINE_RHO / LINE_K,
            defects="\n".join(lines),
        ),
        encoding="utf-8",
    )
    for name, t in [("panel_nominal.stl", nominal), ("panel_springback_fem.stl", fem), ("panel_scan.stl", scan)]:
        print(f"{out / name}: {len(t)} triangles")
    return 0


if __name__ == "__main__":
    sys.exit(main())
