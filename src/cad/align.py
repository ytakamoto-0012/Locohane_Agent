"""2 つのモデルの位置合わせと偏差（符号付き距離）。numpy と scipy（cKDTree）で動く（cadquery は要らない）。

show_cad_viewer の reference（基準モデル）で使う。ビューアに出しているモデル（対象。スキャンした STL 等）を
基準モデル（CAD の公称形状等）へ合わせる剛体の変換 T（4×4、対象の座標 → 基準の座標）を求め、対象の各頂点
p について、T·p から基準モデルの表面までの符号付き距離（基準の外向きの法線の側が正 = 肉が多い）を求める。

位置合わせのしかた:

- ``bestfit``: 対象全体を基準へ最小二乗で合わせる（point-to-plane の ICP。初めの位置は今の位置と、重心と主軸を
  合わせた 4 通りを試して、合いの良いものから詰める）。
- ``faces``: 選んだ面だけを使って合わせる（部分ベストフィット）。今の位置から詰める。
- ``datum``: 点のデータム A・B・C（と任意の D）と、それとは別の枠の基準穴 H1・H2（任意）で合わせる:

  - 点（A〜D）: クリックした点の周り（半径 ``pad_radius``、つながった表面だけ）を基準の表面に当てる（検査具の当て面）。
  - 基準穴（H1・H2。1 本か 2 本）: 穴（対象の穴の中心・軸・実測の径）に、基準モデルの同じ穴の軸に立てた丸ピン（直径を指定）を
    通す。穴とピンの隙間（(穴径 − ピン径) / 2）の中では動けて、はみ出す分だけ穴の縁をピンに当てて押し戻す。
    比較モデルの穴の一覧（穴検知の結果。``hole_loops``）があれば、対応穴はその中から選び、ピンの軸から穴の縁の線までの
    距離で当たりを測る（変形した穴でも実際に縁の当たるところで止まる）。一覧に無いときは表面の点から穴を探して円を当てはめる。
    四角・角 R の四角・正多角形の穴（``profile``。src/cad/profile_holes.py）は、穴の形をピンの半径だけ内側へ縮めた形の中で
    ピンが動けるとし（隙間は向きごとに違う）、基準モデルの穴の中心はその形を壁の点に当てはめて求める。

  ``datum_mode="priority"``（既定）は H1 → H2 → A → B → C の順に、各段で決める自由度の数を H1=2・H2=1・A=3・B=2・C=1
  に限って合わせ（穴が無ければ 3-2-1 の位置決め）、先の段が決めた向きは後の段で動かさない（優先度付きの最小二乗）。
  D は最後の段に低い重み（``d_weight``）で加わり、先の段を優先したまま残りの向きにだけ効く。``"average"`` は全データムを同じ重みで
  1 段（6 自由度）の最小二乗にする（平均化）。
- ``none``: 合わせない（今の位置のまま偏差だけ求める）。

ビューアは座標を動かさずに基準モデルの方を T⁻¹ で動かして重ねる（選択・計測の座標が変わらないように）。
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import math
import os
import threading
from dataclasses import dataclass
from typing import Any, Callable, Sequence

import numpy as np

from .mesh_data import rnd
from .profile_holes import SDF_SHAPES, profile_circumradius, profile_inradius, profile_sdf

# 基準モデルの表面に置く見本の点の間隔（基準の対角線に対する割合）と、見本の点の数の上限。
SAMPLE_SPACING_RATIO = 1 / 400
MAX_SAMPLES = 4_000_000
# 最近点の候補にする見本の点の数（その点が載る三角形を候補にして、正確な距離を比べる）。
NEIGHBOURS = 8
# 一度に最近点を求める点の数（メモリーを抑える）。
QUERY_CHUNK = 200_000
# 最近点をスレッドで分けて求めるときの 1 区切りの点の数（これの 2 倍より少なければ分けない）。numpy・scipy の重い計算は
# GIL を外すので、偏差（全頂点）・ICP の最近点がコアの数に近い倍率で速くなる（3D ビューアの位置合わせ）。
PARALLEL_CHUNK = 20_000
# ICP に使う対象の点の数（面積に比例してランダムに取る）。
ICP_POINTS = 20_000
COARSE_POINTS = 2_000
COARSE_ITERATIONS = 15
ICP_ITERATIONS = 60
# データムの名前。A〜D は点のデータム（D は任意）、H1・H2 は基準穴（A〜D とは別の枠。2 本まで）。
POINT_DATUMS = ("A", "B", "C", "D")
HOLE_DATUMS = ("H1", "H2")
DATUM_NAMES = POINT_DATUMS + HOLE_DATUMS
# 優先のときの段の順と、各段で決める自由度の既定。丸ピン H1（2）→ 2 本目のピン H2（1）→ 当て面 A（3）→ B（2）→ C（1）。
# 実際の検査具と同じく、まず穴をピンに通して面内の位置と向きを決め、それから当て面に載せる（穴を後にすると、当て面で
# 決めた向きのまま穴を合わせることになり、現実の治具ではありえない合わせ方になる）。
# 先の段で 6 自由度が決まれば後の段は効かない（穴 2 本と A で決まれば B・C は使わない。穴が無ければ A・B・C の 3-2-1）。
# D は最後の段に低い重みで加わり、平均のときは全データムで 6。
PRIORITY_ORDER = ("H1", "H2", "A", "B", "C")
DATUM_DOF = {"A": 3, "H1": 2, "H2": 1, "B": 2, "C": 1}
DATUM_MODES = ("priority", "average")
# 優先のときの D の重み（A・B・C を 1 として）。
DATUM_D_WEIGHT = 0.3
# 点のデータムの当て面の半径の既定（基準の対角線に対する割合。pad_radius が 0 以下のとき）。
PAD_RADIUS_RATIO = 1 / 50
PAD_POINTS = 4000
# 比較モデルに基準穴に当たる穴が見つからないとき（ピンを立てる位置から探す範囲の中に、同じ大きさ・形の穴が無い）。
# その穴は使わずに残りのデータムで合わせる（GOM Inspect と同じく、優先順にできる限り合わせる）。どのデータムも使えないときだけ
# このエラーにする。
_NO_HOLE = (
    "datum hole {name}: no hole of the same size and shape was found on the compared model within {search:.3g} of where "
    "the hole should be (run best fit first so that the models overlap within that distance, or check that the hole "
    "exists on the compared model)"
)
# 優先のとき、段ごとに使う向きの下限（その段の行だけで見た一番強い向きに対する、先の段で決めた向きを除いた後の強さの比）。
# 先の段で決まった向きにほとんど重なる行（穴 2 本と A で決まった後の B、長穴の長い向きにピンが当たった行等）の残りかすを
# 「決める向き」と取り違えると、ほぼ 0 の固有値で割って大きく回り、穴が探す範囲から外れていた。
PRIORITY_MIN_SHARE = 1e-2
# データムで合わせるときの 1 回の繰り返しで動かす量の上限（回転 rad と、基準の対角線に対する移動の割合）。線形化した一歩が
# 大きく外れて穴が探す範囲から出ないように。
DATUM_MAX_STEP_ROT = 0.05
DATUM_MAX_STEP_MOVE = 0.02
# ベストフィット（ICP）の減衰（一番強い向きの強さに対する割合）。
ICP_DAMPING = 1e-4
# ベストフィットで使う ① の面（bestfit_side）。"auto": 比較モデルの面と向きの合う ① の面だけに当てる（板厚のある ① の
# 裏の面にスキャン・FEM の表の面が吸い付かないように）。"both": 向きを見ずにいちばん近い面に当てる（以前と同じ）。
BESTFIT_SIDES = ("auto", "both")
# 向きの合う面とみなす法線の内積の下限（60°）。
ORIENT_MIN_DOT = 0.5
# 向きも含めた最近点の検索で、法線の差に掛ける長さ（形の対角線に対する割合）。板厚より十分大きく、裏の面（法線が逆）は
# 位置が近くても候補に入らない。
ORIENT_NORMAL_SCALE = 0.01
# 向きの合う対応がこの割合より少なければ（① の三角形の向きがそろっていない STL 等）、両面に戻す。
ORIENT_MIN_INLIERS = 0.3
# 比較モデルの表裏を今の位置で決めるとき: 近い点（形の対角線の ORIENT_NEAR 以内）がこの割合以上あり、そのうち
# ORIENT_MAJORITY 以上が一方の向きなら、その向き。決まらなければファイルの向き（三角形の巻き方向）。
ORIENT_NEAR = 0.01
ORIENT_NEAR_SHARE = 0.2
ORIENT_MAJORITY = 0.7
# 初めの位置の候補の点数（ずれの絶対値を形の対角線の SCORE_CAP 倍で頭打ちにした平均）。中央値だと半分近くの点が
# 合っていない裏返し（180°）でも良い点数になっていた。今の位置から詰めた結果が最良とこの割合以内の差なら、今の位置を採る。
SCORE_CAP = 0.02
CURRENT_POSE_MARGIN = 0.1
# 基準穴は 2 本まで（H1・H2）。
MAX_HOLES = len(HOLE_DATUMS)
METHODS = ("none", "bestfit", "faces", "datum")


# 進み具合を知らせる関数（0〜1）。止めたいときは AlignCancelled を投げる。
Progress = Callable[[float], None]

_POOL: ThreadPoolExecutor | None = None
_POOL_LOCK = threading.Lock()
_ORIENT_LOCK = threading.Lock()


def _workers() -> int:
    return max(2, min(16, os.cpu_count() or 2))


def _pool() -> ThreadPoolExecutor:
    """最近点・初めの位置の候補を並べて求めるスレッド（プロセスで 1 つを共有）。"""
    global _POOL
    with _POOL_LOCK:
        if _POOL is None:
            _POOL = ThreadPoolExecutor(max_workers=_workers(), thread_name_prefix="cad-align")
        return _POOL


def _wait_all(futures: list, progress: Progress | None, lo: float = 0.0, hi: float = 1.0) -> list:
    """futures の結果を順に待つ（1 つ終わるごとに progress を lo〜hi で呼ぶ）。途中で止めたら残りを取り消す。"""
    out = []
    try:
        for done, f in enumerate(futures, 1):
            out.append(f.result())
            if progress is not None:
                progress(lo + (hi - lo) * done / len(futures))
    except BaseException:
        for f in futures:
            f.cancel()
        raise
    return out


class AlignCancelled(Exception):
    """位置合わせを途中で止めた（ビューアの「キャンセル」）。"""


class AlignError(ValueError):
    """位置合わせができない（点が足りない・基準モデルが空など）。"""


# ---------------------------------------------------------------------------
# 三角形への最近点
# ---------------------------------------------------------------------------


def closest_on_triangles(p: np.ndarray, a: np.ndarray, b: np.ndarray, c: np.ndarray) -> np.ndarray:
    """点 p (q,3) から三角形 (a,b,c)（それぞれ (q,3)）への最近点 (q,3)（Ericson, Real-Time Collision Detection 5.1.5）。"""
    ab, ac, ap = b - a, c - a, p - a
    d1 = np.einsum("ij,ij->i", ab, ap)
    d2 = np.einsum("ij,ij->i", ac, ap)
    bp = p - b
    d3 = np.einsum("ij,ij->i", ab, bp)
    d4 = np.einsum("ij,ij->i", ac, bp)
    cp = p - c
    d5 = np.einsum("ij,ij->i", ab, cp)
    d6 = np.einsum("ij,ij->i", ac, cp)
    vc = d1 * d4 - d3 * d2
    vb = d5 * d2 - d1 * d6
    va = d3 * d6 - d5 * d4
    with np.errstate(divide="ignore", invalid="ignore"):
        t_ab = d1 / (d1 - d3)
        t_ac = d2 / (d2 - d6)
        t_bc = (d4 - d3) / ((d4 - d3) + (d5 - d6))
        denom = 1.0 / (va + vb + vc)
        v_in = vb * denom
        w_in = vc * denom
    conds = [
        (d1 <= 0) & (d2 <= 0),
        (d3 >= 0) & (d4 <= d3),
        (vc <= 0) & (d1 >= 0) & (d3 <= 0),
        (d6 >= 0) & (d5 <= d6),
        (vb <= 0) & (d2 >= 0) & (d6 <= 0),
        (va <= 0) & ((d4 - d3) >= 0) & ((d5 - d6) >= 0),
    ]
    choices = [
        a,
        b,
        a + np.nan_to_num(t_ab)[:, None] * ab,
        c,
        a + np.nan_to_num(t_ac)[:, None] * ac,
        b + np.nan_to_num(t_bc)[:, None] * (c - b),
    ]
    inside = a + np.nan_to_num(v_in)[:, None] * ab + np.nan_to_num(w_in)[:, None] * ac
    out = inside.copy()
    # 先の条件ほど優先（np.select と同じ）。後ろから上書きする。
    for cond, choice in reversed(list(zip(conds, choices))):
        out = np.where(cond[:, None], choice, out)
    return out


class SurfaceIndex:
    """三角形のメッシュ（基準モデル）の表面への最近点を引く索引。"""

    def __init__(self, positions: np.ndarray, triangles: np.ndarray):
        from scipy.spatial import cKDTree

        pos = np.asarray(positions, dtype=np.float64).reshape(-1, 3)
        tris = np.asarray(triangles, dtype=np.int64).reshape(-1, 3)
        if not len(tris) or not len(pos):
            raise AlignError("the reference model has no triangles")
        p = pos[tris]
        cross = np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0])
        area2 = np.linalg.norm(cross, axis=1)
        keep = area2 > 0
        if not keep.any():
            raise AlignError("the reference model has only degenerate triangles")
        self.a, self.b, self.c = p[keep, 0], p[keep, 1], p[keep, 2]
        # 残した三角形の、元の並び（triangles）での番号（nearest_triangles で返す）。
        self.triangle_ids = np.flatnonzero(keep)
        self.normals = cross[keep] / area2[keep, None]
        self.areas = area2[keep] / 2
        # 角の頂点の擬似法線（同じ位置の頂点をまとめ、つながる三角形の法線を面積で平均）。最近点が稜線・角の上にあって
        # 三角形の法線では符号が決まらないときに使う。
        from .analysis import vertex_normals, weld

        upos, inv = weld(pos.astype(np.float32))
        corner = inv[tris[keep]]
        vn = vertex_normals(upos.astype(np.float64), corner)
        self.corner_normals = vn[corner]  # (t,3,3)
        # 境界（開いた縁）の点は基準穴を探すときにだけ要るので、初めて使うときに作る（boundary_near）。
        self._weld = (upos, corner)
        self._boundary: tuple[np.ndarray, np.ndarray, Any] | None = None
        self._boundary_groups: tuple[np.ndarray, np.ndarray] = (np.zeros(0, dtype=np.int64), np.zeros(1, dtype=np.int64))
        lo, hi = pos.min(axis=0), pos.max(axis=0)
        self.diag = float(np.linalg.norm(hi - lo)) or 1.0
        self.bbox = (lo, hi)
        samples, owner = self._samples()
        self.samples = samples
        self.owner = owner
        self.tree = cKDTree(samples)
        # 向きも含めた最近点の索引（closest_oriented。ベストフィットで片面だけ当てるときに作る）。
        self._otree: Any = None

    def _samples(self) -> tuple[np.ndarray, np.ndarray]:
        """三角形の上の見本の点（大きな三角形ほど多く）と、その点が載る三角形の番号。"""
        edge = np.max(
            np.stack(
                [
                    np.linalg.norm(self.b - self.a, axis=1),
                    np.linalg.norm(self.c - self.b, axis=1),
                    np.linalg.norm(self.a - self.c, axis=1),
                ]
            ),
            axis=0,
        )
        spacing = self.diag * SAMPLE_SPACING_RATIO
        for _ in range(8):
            n_sub = np.clip(np.ceil(edge / spacing), 1, 48).astype(np.int64)
            count = int(np.sum(np.where(n_sub == 1, 4, (n_sub + 1) * (n_sub + 2) // 2)))
            if count <= MAX_SAMPLES:
                break
            spacing *= 1.6
        pts: list[np.ndarray] = []
        own: list[np.ndarray] = []
        ids = np.arange(len(self.a))
        for n in np.unique(n_sub):
            sel = ids[n_sub == n]
            if n == 1:
                bary = np.array([[1, 0, 0], [0, 1, 0], [0, 0, 1], [1 / 3, 1 / 3, 1 / 3]])
            else:
                ii, jj = np.meshgrid(np.arange(n + 1), np.arange(n + 1), indexing="ij")
                m = (ii + jj) <= n
                u, v = ii[m] / n, jj[m] / n
                bary = np.stack([1 - u - v, u, v], axis=1)
            a, b, c = self.a[sel], self.b[sel], self.c[sel]
            block = bary[None, :, 0, None] * a[:, None] + bary[None, :, 1, None] * b[:, None] + bary[None, :, 2, None] * c[:, None]
            pts.append(block.reshape(-1, 3))
            own.append(np.repeat(sel, len(bary)))
        return np.concatenate(pts), np.concatenate(own)

    def closest(self, points: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """点 (q,3) の (符号付き距離 (q,), 最近点 (q,3), 最近点の三角形の外向きの法線 (q,3))。"""
        return self._closest(points, None)

    def nearest_triangles(self, points: np.ndarray) -> np.ndarray:
        """点 (q,3) の最近点が載る三角形の、元の並び（作ったときの triangles）での番号 (q,)。"""
        out = np.empty(len(np.asarray(points).reshape(-1, 3)), dtype=np.int64)
        self._closest(points, out)
        return out

    def _closest(
        self, points: np.ndarray, tri_out: np.ndarray | None, progress: Progress | None = None
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        pts = np.asarray(points, dtype=np.float64).reshape(-1, 3)
        dist = np.empty(len(pts))
        near = np.empty((len(pts), 3))
        normal = np.empty((len(pts), 3))
        # 共有のスレッドの中から呼ばれたとき（初めの位置の候補を並べて詰めている等）は分けない（空きを待ち合って止まらないよう）。
        if len(pts) < 2 * PARALLEL_CHUNK or threading.current_thread().name.startswith("cad-align"):
            self._closest_range(pts, 0, len(pts), dist, near, normal, tri_out, -1)
            if progress is not None:
                progress(1.0)
            return dist, near, normal
        # 区切りごとにスレッドで求める（区切りの中の KD 木の問い合わせは 1 スレッド。全体でコアの数だけ並ぶ）。
        step = min(max(PARALLEL_CHUNK, -(-len(pts) // (_workers() * 4))), QUERY_CHUNK)
        futures = [
            _pool().submit(self._closest_range, pts, s, min(len(pts), s + step), dist, near, normal, tri_out, 1)
            for s in range(0, len(pts), step)
        ]
        _wait_all(futures, progress)
        return dist, near, normal

    def _closest_range(
        self,
        pts: np.ndarray,
        start: int,
        end: int,
        dist: np.ndarray,
        near: np.ndarray,
        normal: np.ndarray,
        tri_out: np.ndarray | None,
        workers: int,
    ) -> None:
        """pts[start:end] の最近点を dist・near・normal（・tri_out）の同じ位置に書く。"""
        k = min(NEIGHBOURS, len(self.samples))
        for s in range(start, end, QUERY_CHUNK):
            q = pts[s : min(end, s + QUERY_CHUNK)]
            _, idx = self.tree.query(q, k=k, workers=workers)
            idx = idx.reshape(len(q), k)
            cand = self.owner[idx]  # (m,k)
            flat = cand.ravel()
            qq = np.repeat(q, k, axis=0)
            cp = closest_on_triangles(qq, self.a[flat], self.b[flat], self.c[flat])
            diff_all = (qq - cp).reshape(len(q), k, 3)
            d2 = np.sum(diff_all**2, axis=2)
            dmin = d2.min(axis=1, keepdims=True)
            # 最近点が稜線・角の上にあると、同じ距離の三角形が複数ある。そのうち、ずれの向きと法線が最もそろうもの
            # （稜線の隣の面は向きが直交して符号が決まらない）を選ぶ。
            tie = d2 <= dmin * (1 + 1e-6) + (self.diag * 1e-9) ** 2
            align_score = np.abs(np.einsum("mkj,mkj->mk", diff_all, self.normals[cand])) / np.sqrt(np.maximum(d2, 1e-300))
            best = np.argmax(np.where(tie, align_score + 1.0, -1.0), axis=1)
            rows = np.arange(len(q))
            tri = cand[rows, best]
            cpb = cp.reshape(len(q), k, 3)[rows, best]
            n = self.normals[tri]
            diff = q - cpb
            d = np.sqrt(d2[rows, best])
            dot = np.einsum("ij,ij->i", diff, n)
            sign = np.sign(dot)
            # ずれの向きが三角形の面に沿う（最近点が稜線・角で、隣の面の三角形が候補に入らなかった）ときは、
            # 最近点に一番近い角の擬似法線で符号を決める。
            vague = np.abs(dot) < 0.3 * d
            if vague.any():
                vi = np.flatnonzero(vague)
                t_v = tri[vi]
                corners = np.stack([self.a[t_v], self.b[t_v], self.c[t_v]], axis=1)
                nearest = np.argmin(np.sum((corners - cpb[vi, None]) ** 2, axis=2), axis=1)
                pn = self.corner_normals[t_v, nearest]
                sign[vi] = np.sign(np.einsum("ij,ij->i", diff[vi], pn))
            # 面の上にほぼ載る点は符号を付けない（0）。
            dist[s : s + len(q)] = np.where(d > self.diag * 1e-12, sign * d, 0.0)
            near[s : s + len(q)] = cpb
            normal[s : s + len(q)] = n
            if tri_out is not None:
                tri_out[s : s + len(q)] = self.triangle_ids[tri]

    def _oriented_tree(self) -> Any:
        """見本の点の位置と、その三角形の法線 × (対角線 × ORIENT_NORMAL_SCALE) を並べた 6 次元の KD 木（初めて使うときに作る）。"""
        with _ORIENT_LOCK:
            if self._otree is None:
                from scipy.spatial import cKDTree

                lam = self.diag * ORIENT_NORMAL_SCALE
                self._otree = cKDTree(np.hstack([self.samples, lam * self.normals[self.owner]]))
            return self._otree

    def closest_oriented(
        self, points: np.ndarray, normals: np.ndarray, min_dot: float = ORIENT_MIN_DOT
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        """点 (q,3) と、その点の面の法線 (q,3) の、向きの合う面（法線の内積 ≥ min_dot）の上の最近点。

        戻り値は (符号付き距離, 最近点, 最近点の三角形の外向きの法線, 見つかったか (q,) bool)。見つからない点の距離・最近点は
        向きを見ない最近点。板厚のある ① で、比較モデルの表の面を ① の表の面にだけ当てるため（裏の面は法線が逆）。
        """
        pts = np.asarray(points, dtype=np.float64).reshape(-1, 3)
        nq = np.asarray(normals, dtype=np.float64).reshape(-1, 3)
        ln = np.linalg.norm(nq, axis=1, keepdims=True)
        nq = np.where(ln > 0, nq / np.where(ln > 0, ln, 1), 0.0)
        tree = self._oriented_tree()
        lam = self.diag * ORIENT_NORMAL_SCALE
        k = min(NEIGHBOURS, len(self.samples))
        dist = np.empty(len(pts))
        near = np.empty((len(pts), 3))
        normal = np.empty((len(pts), 3))
        ok = np.zeros(len(pts), dtype=bool)
        for s in range(0, len(pts), QUERY_CHUNK):
            q = pts[s : s + QUERY_CHUNK]
            n_q = nq[s : s + QUERY_CHUNK]
            _, idx = tree.query(np.hstack([q, lam * n_q]), k=k)
            cand = self.owner[idx.reshape(len(q), k)]
            flat = cand.ravel()
            qq = np.repeat(q, k, axis=0)
            cp = closest_on_triangles(qq, self.a[flat], self.b[flat], self.c[flat]).reshape(len(q), k, 3)
            d2 = np.sum((q[:, None] - cp) ** 2, axis=2)
            good = np.einsum("mkj,mj->mk", self.normals[cand], n_q) >= min_dot
            best = np.argmin(np.where(good, d2, np.inf), axis=1)
            rows = np.arange(len(q))
            found = good[rows, best]
            tri = cand[rows, best]
            cpb = cp[rows, best]
            n = self.normals[tri]
            diff = q - cpb
            d = np.sqrt(d2[rows, best]) * np.sign(np.einsum("ij,ij->i", diff, n))
            dist[s : s + len(q)] = d
            near[s : s + len(q)] = cpb
            normal[s : s + len(q)] = n
            ok[s : s + len(q)] = found
        if not ok.all():
            # 向きの合う面が見つからない点は、向きを見ない最近点を返す（重みは呼ぶ側が ok で 0 にする）。
            miss = np.flatnonzero(~ok)
            d0, p0, n0 = self.closest(pts[miss])
            dist[miss], near[miss], normal[miss] = d0, p0, n0
        return dist, near, normal, ok

    def boundary_near(self, center: np.ndarray, radius: float) -> np.ndarray:
        """center から radius 以内の、表面の境界（1 つの三角形にしか属さない辺＝開いた縁）の上の点 (k,3)。

        板金のサーフェース・スキャンの STL では、穴に壁が無く開口（境界）だけがあるため、基準穴はこの点からも探す。
        """
        pts, _labels, tree = self._boundary_get()
        if tree is None:
            return np.zeros((0, 3))
        ids = np.asarray(tree.query_ball_point(center, r=radius), dtype=np.int64)
        return pts[ids]

    def boundary_loops_near(self, center: np.ndarray, radius: float) -> list[np.ndarray]:
        """center から radius 以内に点がある境界のまとまり（つながった開いた縁＝穴の口・外周）ごとの点 (k,3) の並び。

        まとまりの点は radius の外の分も含めて返す（穴の口の全周で円を当てはめるため）。
        """
        pts, labels, tree = self._boundary_get()
        if tree is None:
            return []
        ids = np.asarray(tree.query_ball_point(center, r=radius), dtype=np.int64)
        if not len(ids):
            return []
        order, starts = self._boundary_groups
        out = []
        for lab in np.unique(labels[ids]):
            out.append(pts[order[starts[lab] : starts[lab + 1]]])
        return out

    def _boundary_get(self) -> tuple[np.ndarray, np.ndarray, Any]:
        if self._boundary is None:
            self._boundary = self._boundary_points()
        return self._boundary

    def _boundary_points(self) -> tuple[np.ndarray, np.ndarray, Any]:
        """境界の辺の上の見本の点、点ごとのまとまり（つながった境界の辺）の番号、点の KD 木。"""
        from scipy.sparse import coo_matrix
        from scipy.sparse.csgraph import connected_components
        from scipy.spatial import cKDTree

        upos, corner = self._weld
        e = np.concatenate([corner[:, [0, 1]], corner[:, [1, 2]], corner[:, [2, 0]]])
        e.sort(axis=1)
        e = e[e[:, 0] != e[:, 1]]
        m = np.int64(len(upos) + 1)
        keys, counts = np.unique(e[:, 0] * m + e[:, 1], return_counts=True)
        edge = keys[counts == 1]
        if not len(edge):
            self._boundary_groups = (np.zeros(0, dtype=np.int64), np.zeros(1, dtype=np.int64))
            return np.zeros((0, 3)), np.zeros(0, dtype=np.int64), None
        v0, v1 = edge // m, edge % m
        p0 = upos[v0].astype(np.float64)
        p1 = upos[v1].astype(np.float64)
        # 頂点を共有する境界の辺を 1 つのまとまり（穴の口・外周のループ）にする。
        nv = int(len(upos))
        graph = coo_matrix((np.ones(len(edge)), (v0, v1)), shape=(nv, nv))
        _n, vlab = connected_components(graph, directed=False)
        edge_label = vlab[v0]
        length = np.linalg.norm(p1 - p0, axis=1)
        spacing = self.diag * SAMPLE_SPACING_RATIO
        for _ in range(8):
            k = np.clip(np.ceil(length / spacing), 1, 64).astype(np.int64)
            if int((k + 1).sum()) <= MAX_SAMPLES:
                break
            spacing *= 1.6
        seg = np.repeat(np.arange(len(k)), k + 1)
        start = np.concatenate([[0], np.cumsum(k + 1)[:-1]])
        t = (np.arange(len(seg)) - start[seg]) / k[seg]
        pts = p0[seg] + t[:, None] * (p1[seg] - p0[seg])
        _u, labels = np.unique(edge_label[seg], return_inverse=True)
        labels = labels.reshape(-1).astype(np.int64)
        order = np.argsort(labels, kind="stable")
        starts = np.searchsorted(labels[order], np.arange(int(labels.max()) + 2))
        self._boundary_groups = (order, starts)
        return pts, labels, cKDTree(pts)

    def sample_points(self, n: int, rng: np.random.Generator) -> np.ndarray:
        """表面から面積に比例してランダムに取った点（主軸を求めるため）。"""
        return sample_triangles(self.a, self.b, self.c, self.areas, n, rng)


def sample_triangles(a: np.ndarray, b: np.ndarray, c: np.ndarray, areas: np.ndarray, n: int, rng: np.random.Generator) -> np.ndarray:
    """三角形 (a,b,c) の上に、面積に比例して一様に n 点取る。"""
    total = float(areas.sum())
    if n <= 0 or total <= 0:
        return np.zeros((0, 3))
    tri = rng.choice(len(areas), size=n, p=areas / total)
    r1 = np.sqrt(rng.random(n))
    r2 = rng.random(n)
    return (1 - r1)[:, None] * a[tri] + (r1 * (1 - r2))[:, None] * b[tri] + (r1 * r2)[:, None] * c[tri]


# ---------------------------------------------------------------------------
# 対象のメッシュ
# ---------------------------------------------------------------------------


@dataclass
class TargetMesh:
    """位置合わせする側（ビューアに出しているモデル）の三角形と、面ごとの三角形の範囲。"""

    positions: np.ndarray  # (n,3) ビューア用データの頂点の並び
    triangles: np.ndarray  # (t,3)
    face_ranges: Sequence[Sequence[int]]

    def __post_init__(self) -> None:
        self.positions = np.asarray(self.positions, dtype=np.float64).reshape(-1, 3)
        self.triangles = np.asarray(self.triangles, dtype=np.int64).reshape(-1, 3)
        p = self.positions[self.triangles]
        self.areas = np.linalg.norm(np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0]), axis=1) / 2

    def triangles_of_faces(self, faces: Sequence[int]) -> np.ndarray:
        out: list[np.ndarray] = []
        for f in faces:
            if 0 <= f < len(self.face_ranges):
                s, c = int(self.face_ranges[f][0]), int(self.face_ranges[f][1])
                if c > 0:
                    out.append(np.arange(s, s + c))
        return np.concatenate(out) if out else np.zeros(0, dtype=np.int64)

    def sample(self, n: int, rng: np.random.Generator, triangles: np.ndarray | None = None) -> np.ndarray:
        tris = np.arange(len(self.triangles)) if triangles is None else triangles
        if not len(tris):
            return np.zeros((0, 3))
        p = self.positions[self.triangles[tris]]
        return sample_triangles(p[:, 0], p[:, 1], p[:, 2], self.areas[tris], n, rng)

    def sample_with_normals(self, n: int, rng: np.random.Generator) -> tuple[np.ndarray, np.ndarray]:
        """面積に比例して取った点 (n,3) と、その点が載る三角形の法線（巻き方向の向き、単位ベクトル）(n,3)。"""
        p = self.positions[self.triangles]
        total = float(self.areas.sum())
        if n <= 0 or total <= 0:
            return np.zeros((0, 3)), np.zeros((0, 3))
        tri = rng.choice(len(self.areas), size=n, p=self.areas / total)
        a, b, c = p[tri, 0], p[tri, 1], p[tri, 2]
        r1 = np.sqrt(rng.random(n))
        r2 = rng.random(n)
        pts = (1 - r1)[:, None] * a + (r1 * (1 - r2))[:, None] * b + (r1 * r2)[:, None] * c
        nrm = np.cross(b - a, c - a)
        nrm /= np.maximum(np.linalg.norm(nrm, axis=1, keepdims=True), 1e-300)
        return pts, nrm

    def vertex_weights(self) -> np.ndarray:
        """頂点ごとの重み（つながる三角形の面積の 1/3 の和）。偏差の統計を面積で重み付けするため。"""
        w = np.repeat(self.areas / 3, 3)
        return np.bincount(self.triangles.ravel(), weights=w, minlength=len(self.positions))

    def pad_points(self, point: np.ndarray, radius: float, n: int, rng: np.random.Generator) -> np.ndarray:
        """点 point の周り（半径 radius）の、point が載る三角形とつながった表面の上の点（面積に比例して n 点ほど）。

        つながりで限るので、薄い板の裏側・近くの別の壁は入らない。点のデータム（当て面）に使う。
        """
        from scipy.sparse import coo_matrix
        from scipy.sparse.csgraph import connected_components

        from .analysis import weld

        p = self.positions[self.triangles]  # (t,3,3)
        cen = p.mean(axis=1)
        reach = np.max(np.linalg.norm(p - cen[:, None], axis=2), axis=1)
        near = np.flatnonzero(np.linalg.norm(cen - point, axis=1) - reach <= radius)
        if not len(near):
            return np.zeros((0, 3))
        q = np.repeat(point[None], len(near), axis=0)
        d = np.linalg.norm(closest_on_triangles(q, p[near, 0], p[near, 1], p[near, 2]) - q, axis=1)
        keep = d <= radius
        near, d = near[keep], d[keep]
        if not len(near):
            return np.zeros((0, 3))
        seed = int(np.argmin(d))
        # 頂点を共有する三角形どうしをつなぐ（STL は三角形ごとに頂点を持つので、同じ位置の頂点をまとめてから）。
        _upos, inv = weld(self.positions[self.triangles[near]].reshape(-1, 3).astype(np.float32))
        rows = np.repeat(np.arange(len(near)), 3)
        inc = coo_matrix((np.ones(len(rows)), (rows, inv)), shape=(len(near), int(inv.max()) + 1)).tocsr()
        _n, label = connected_components(inc @ inc.T, directed=False)
        tris = near[label == label[seed]]
        # 三角形の上に取って半径の外を捨てる。三角形が半径より大きい（CAD の平面等）と多くを捨てるので、残った割合に合わせて取り直す。
        out = np.zeros((0, 3))
        m = n
        for _ in range(4):
            pts = self.sample(m, rng, tris)
            pts = pts[np.linalg.norm(pts - point, axis=1) <= radius]
            out = np.concatenate([out, pts])
            if len(out) >= n // 2:
                break
            rate = max(len(pts) / max(m, 1), 1e-4)
            m = int(min((n - len(out)) / rate * 1.2, 400_000))
        return out[:n]


# ---------------------------------------------------------------------------
# 変換
# ---------------------------------------------------------------------------


def apply(T: np.ndarray, pts: np.ndarray) -> np.ndarray:
    return pts @ T[:3, :3].T + T[:3, 3]


def rotation(omega: np.ndarray) -> np.ndarray:
    """回転ベクトル omega（向き = 軸、長さ = 角度 rad）の回転行列（Rodrigues）。"""
    theta = float(np.linalg.norm(omega))
    if theta < 1e-15:
        return np.eye(3)
    k = omega / theta
    K = np.array([[0, -k[2], k[1]], [k[2], 0, -k[0]], [-k[1], k[0], 0]])
    return np.eye(3) + math.sin(theta) * K + (1 - math.cos(theta)) * (K @ K)


def _increment(omega: np.ndarray, t: np.ndarray, center: np.ndarray) -> np.ndarray:
    """点 q を R(q − center) + center + t に動かす 4×4。"""
    R = rotation(omega)
    M = np.eye(4)
    M[:3, :3] = R
    M[:3, 3] = center - R @ center + t
    return M


def as_matrix(raw: Any) -> np.ndarray | None:
    """4×4 の変換（入れ子のリスト）を検査して返す。壊れていれば None。"""
    try:
        T = np.array(raw, dtype=np.float64).reshape(4, 4)
    except (TypeError, ValueError):
        return None
    if not np.all(np.isfinite(T)) or not np.allclose(T[3], [0, 0, 0, 1], atol=1e-9):
        return None
    R = T[:3, :3]
    if not np.allclose(R @ R.T, np.eye(3), atol=1e-5) or np.linalg.det(R) < 0:
        return None
    return T


def describe_transform(T: np.ndarray) -> dict[str, Any]:
    """変換の要約（移動量と回転角・回転軸。LLM・ビューアに見せる）。"""
    R = T[:3, :3]
    angle = math.degrees(math.acos(max(-1.0, min(1.0, (np.trace(R) - 1) / 2))))
    axis = np.array([R[2, 1] - R[1, 2], R[0, 2] - R[2, 0], R[1, 0] - R[0, 1]])
    n = float(np.linalg.norm(axis))
    out: dict[str, Any] = {
        "matrix": [[rnd(v, 9) for v in row] for row in T],
        "translation": [rnd(v, 6) for v in T[:3, 3]],
        "rotation_deg": rnd(angle, 6),
    }
    if n > 1e-12:
        out["rotation_axis"] = [rnd(v, 6) for v in axis / n]
    return out


# ---------------------------------------------------------------------------
# ICP（point-to-plane、優先度付き）
# ---------------------------------------------------------------------------


def _solve_prioritized(
    rows: list[tuple[np.ndarray, np.ndarray, int]], scale: float, min_share: float = 0.0, damping: float = 0.0
) -> np.ndarray:
    """優先度付きの最小二乗。rows は段ごとの (ヤコビアン (n,6), 残差 (n,), 決める自由度の上限)。

    先の段で決めた向き（6 次元の変化の向き）は後の段で動かさない。戻り値は [ω (rad), t]（6,）。
    ヤコビアンの回転の列は scale（モデルの大きさ）で割って単位をそろえてある（未知数は ω·scale）。
    min_share > 0 なら、段の行だけで見た一番強い向きの強さ（JᵀJ の最大固有値）の min_share 倍に満たない向きは決めない
    （先の段で決まった向きに重なる行の残りかすで動かさない）。damping > 0 なら、各段の一番強い向きの強さの damping 倍を
    固有値に足す（Levenberg-Marquardt。決まりにくい向きはゆっくりしか動かさない）。
    """
    Q = np.eye(6)
    x = np.zeros(6)
    for J, r, cap in rows:
        if Q.shape[1] == 0 or not len(r):
            continue
        res = r - J @ x
        M = J @ Q
        H = M.T @ M
        lam, V = np.linalg.eigh(H)
        order = np.argsort(lam)[::-1]
        lam, V = lam[order], V[:, order]
        if lam[0] <= 0:
            continue
        floor = lam[0] * 1e-6
        if min_share > 0:
            floor = max(floor, float(np.linalg.eigvalsh(J.T @ J)[-1]) * min_share)
        k = int(min(cap, Q.shape[1], np.sum(lam > floor)))
        if k <= 0:
            continue
        Vk = V[:, :k]
        y = Vk @ ((Vk.T @ (M.T @ res)) / (lam[:k] + damping * lam[0]))
        x = x + Q @ y
        Q = Q @ V[:, k:]
    omega = x[:3] / scale
    return np.concatenate([omega, x[3:]])


def _clamp_step(step: np.ndarray, diag: float) -> np.ndarray:
    """1 回の繰り返しで動かす量（回転 DATUM_MAX_STEP_ROT rad・移動 diag·DATUM_MAX_STEP_MOVE）を超えないよう縮めた step。"""
    rot, move = float(np.linalg.norm(step[:3])), float(np.linalg.norm(step[3:]))
    f = min(1.0, DATUM_MAX_STEP_ROT / rot if rot > 0 else 1.0, diag * DATUM_MAX_STEP_MOVE / move if move > 0 else 1.0)
    return step * f


def _trim(d: np.ndarray, floor: float) -> np.ndarray:
    """外れた対応（測定の抜け・治具の写り込み等）を外す重み（0 か 1）。"""
    med = float(np.median(np.abs(d))) if len(d) else 0.0
    limit = max(3.0 * 1.4826 * med, floor)
    return (np.abs(d) <= limit).astype(np.float64)


def _matches(
    index: SurfaceIndex, q: np.ndarray, normals: np.ndarray | None, T: np.ndarray, orient: float
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """変換後の点 q の (符号付き距離, 最近点の法線, 使える対応か)。orient が ±1 で normals（変換前の法線）があれば、
    法線に orient を掛けた向きと合う ① の面にだけ当てる（片面）。0 なら向きを見ない最近点（すべて使える）。"""
    if orient and normals is not None:
        d, _near, n, ok = index.closest_oriented(q, (normals @ T[:3, :3].T) * orient)
        return d, n, ok
    d, _near, n = index.closest(q)
    return d, n, np.ones(len(d), dtype=bool)


def _weights(d: np.ndarray, ok: np.ndarray, floor: float) -> np.ndarray:
    w = np.zeros(len(d))
    if ok.any():
        w[ok] = _trim(d[ok], floor)
    return w


def fit_score(index: SurfaceIndex, pts: np.ndarray, normals: np.ndarray | None, T: np.ndarray, orient: float) -> float:
    """初めの位置の候補の点数（小さいほど良い）: ずれの絶対値を対角線の SCORE_CAP 倍で頭打ちにした平均。
    向きの合う面が無い点は頭打ちの値。"""
    cap = index.diag * SCORE_CAP
    d, _n, ok = _matches(index, apply(T, pts), normals, T, orient)
    return float(np.mean(np.where(ok, np.minimum(np.abs(d), cap), cap)))


def surface_orientation(index: SurfaceIndex, pts: np.ndarray, normals: np.ndarray, T: np.ndarray) -> tuple[float, str]:
    """比較モデルの面の表裏（① の外向きに合わせるとき法線に掛ける ±1）と、その決め方（"current" / "file"）。

    今の位置で ① の表面の近くにある点の多くが、① の面と同じ向き（または逆向き）ならその向き。決まらなければ
    ファイルの向き（三角形の巻き方向をそのまま。スキャンは測った側が表）。
    """
    q = apply(T, pts)
    d, _near, n = index.closest(q)
    close = np.abs(d) < index.diag * ORIENT_NEAR
    if close.sum() >= ORIENT_NEAR_SHARE * len(pts):
        dots = np.einsum("ij,ij->i", n[close], normals[close] @ T[:3, :3].T)
        pos, neg = int((dots >= ORIENT_MIN_DOT).sum()), int((dots <= -ORIENT_MIN_DOT).sum())
        total = int(close.sum())
        if pos >= ORIENT_MAJORITY * total:
            return 1.0, "current"
        if neg >= ORIENT_MAJORITY * total:
            return -1.0, "current"
    return 1.0, "file"


def icp(
    index: SurfaceIndex,
    groups: list[tuple[np.ndarray, int]],
    T0: np.ndarray,
    iterations: int = ICP_ITERATIONS,
    progress: Progress | None = None,
    normals: list[np.ndarray | None] | None = None,
    orient: float = 0.0,
) -> tuple[np.ndarray, dict[str, Any]]:
    """groups（段ごとの (対象の点 (n,3)、決める自由度)）を基準の表面へ合わせる変換と、合いの指標。

    progress は繰り返しのたびに（回数 / iterations）で呼ぶ（収まれば途中で 1 になる）。
    normals（段ごとの点の面の法線）と orient（±1）を渡すと、向きの合う ① の面にだけ当てる（_matches）。
    """
    nrm = normals if normals is not None else [None] * len(groups)
    T = T0.copy()
    scale = index.diag / 2
    floor = index.diag * 1e-4
    it = 0
    for it in range(1, iterations + 1):
        if progress is not None:
            progress((it - 1) / iterations)
        rows = []
        all_q = [apply(T, pts) for pts, _ in groups]
        center = np.concatenate(all_q).mean(axis=0)
        for q, (_pts, cap), gn in zip(all_q, groups, nrm):
            d, n, ok = _matches(index, q, gn, T, orient)
            w = _weights(d, ok, floor)
            if w.sum() < 3:
                continue
            # 未知数は [ω·scale, t]（回転と移動の単位をそろえる）。n·(ω × a) = (a × n)·(ω·scale) / scale。
            arm = np.cross(q - center, n) / scale
            J = np.hstack([arm, n]) * w[:, None]
            rows.append((J, -d * w, cap))
        if not rows:
            raise AlignError("too few points correspond to the reference surface")
        # 形によっては決まりにくい向き（断面が一定の部品の長さの向き等）があり、そのほぼ 0 の固有値で割ると桁違いに飛んでいた。
        # 減衰を入れ、1 回に動かす量にも上限を付ける（決まりにくい向きは今の位置の近くに留まる）。
        step = _clamp_step(_solve_prioritized(rows, scale, damping=ICP_DAMPING), index.diag)
        T = _increment(step[:3], step[3:], center) @ T
        if float(np.linalg.norm(step[:3])) * scale + float(np.linalg.norm(step[3:])) < index.diag * 1e-8:
            break
    got = [_matches(index, apply(T, p), gn, T, orient) for (p, _cap), gn in zip(groups, nrm)]
    d = np.concatenate([g[0] for g in got])
    ok = np.concatenate([g[2] for g in got])
    inl = _weights(d, ok, floor) > 0
    if progress is not None:
        progress(1.0)
    return T, {
        "iterations": it,
        "rms": rnd(float(np.sqrt(np.mean(d[inl] ** 2))) if inl.any() else float("nan"), 6),
        "inlier_ratio": rnd(float(inl.mean()), 4),
        "points": int(len(d)),
    }


# ---------------------------------------------------------------------------
# データム（点の当て面・基準穴の丸ピン）
# ---------------------------------------------------------------------------


@dataclass
class PadDatum:
    """点のデータム: クリックした点の周りの表面（対象の座標）を基準の表面に当てる。"""

    name: str
    point: np.ndarray
    radius: float
    points: np.ndarray


@dataclass
class HoleDatum:
    """基準穴: 対象の穴（中心・軸・実測の径）に、基準モデルの同じ穴の軸に立てた丸ピン（直径 pin）を通す。"""

    name: str
    center: np.ndarray
    axis: np.ndarray
    diameter: float
    pin: float
    # 丸以外の穴（四角・角 R の四角・正多角形。src/cad/profile_holes.py の profile_sdf の形）と、その x の向き。
    # このとき diameter は中心に置ける一番大きい円の直径。
    profile: dict[str, Any] | None = None
    xdir: np.ndarray | None = None

    @property
    def clearance(self) -> float:
        """穴とピンの隙間（半径の差。丸以外の穴は一番狭い向きの隙間）。ピンが穴より太ければ 0（隙間なしで中心を合わせる）。"""
        return max(0.0, (self.diameter - self.pin) / 2)

    def frame(self, T: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        """変換 T の後の (中心, 軸, 形の x の向き, y の向き)。"""
        q = apply(T, self.center[None])[0]
        a = T[:3, :3] @ self.axis
        a = a / np.linalg.norm(a)
        x = T[:3, :3] @ (self.xdir if self.xdir is not None else _plane_basis(self.axis)[0])
        x = x - (x @ a) * a
        x = x / np.linalg.norm(x)
        return q, a, x, np.cross(a, x)


def _plane_basis(a: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """a に直交する 2 本の単位ベクトル。"""
    h = np.array([1.0, 0, 0]) if abs(a[0]) < 0.9 else np.array([0, 1.0, 0])
    u = np.cross(a, h)
    u /= np.linalg.norm(u)
    return u, np.cross(a, u)


def _hole_points(index: SurfaceIndex, center: np.ndarray, axis: np.ndarray, radius: float) -> np.ndarray:
    """center から radius 以内の、穴の輪郭の手がかりになる点: 軸に平行な壁（法線が軸にほぼ直交する表面）の見本の点と、
    表面の開いた縁の点（板金のサーフェース・スキャンの STL の、壁の無い穴の開口）。"""
    ids = np.asarray(index.tree.query_ball_point(center, r=radius), dtype=np.int64)
    wall = index.samples[ids][np.abs(index.normals[index.owner[ids]] @ axis) < 0.5] if len(ids) else np.zeros((0, 3))
    return np.concatenate([wall, index.boundary_near(center, radius)])


# 対応穴の候補の条件: 径の違い（呼び径に対する割合）の上限、円の当てはめの残差（半径に対する割合）の上限、
# 円を囲む向き（8 つに分けた向きのうち、点のある数）の下限、外れ値を除いた後の点の割合の下限。
HOLE_SIZE_TOLERANCE = 0.25
HOLE_FIT_RESIDUAL = 0.12
HOLE_MIN_SECTORS = 6
HOLE_MIN_INLIERS = 0.6
# 対応穴を探す範囲（予想の中心からの、軸に直交する向きの距離）: 呼び径の HOLE_SEARCH_RADII 倍と、モデルの大きさの
# HOLE_SEARCH_DIAG 倍の大きい方。
HOLE_SEARCH_RADII = 3.0
HOLE_SEARCH_DIAG = 0.02
# 円の当てはめの外れ値の尺度の下限（半径に対する割合）。
HOLE_SCALE_FLOOR = 0.01


def _robust_circle(xy: np.ndarray) -> tuple[np.ndarray, float, np.ndarray] | None:
    """平面の点 (k,2) に、外れ値に強い円を当てはめる（中心 (2,), 半径, 外れ値でない点の印 (k,)）。

    Kåsa 法で始め、円までの距離（幾何の残差）に Tukey の重みを付けたガウス・ニュートン法で詰める。尺度は残差の
    MAD から求めるので、スキャン（ATOS 等）のガタガタな縁や、穴の縁につながった別の縁・壁の点が混ざっても円に引っ張られない。
    """
    if len(xy) < 6:
        return None
    x, y = xy[:, 0], xy[:, 1]
    M = np.stack([x, y, np.ones_like(x)], axis=1)
    sol, *_ = np.linalg.lstsq(M, -(x**2 + y**2), rcond=None)
    c = np.array([-sol[0] / 2, -sol[1] / 2])
    r2 = float(c @ c - sol[2])
    if not np.isfinite(r2) or r2 <= 0:
        return None
    r = math.sqrt(r2)
    w = np.ones(len(xy))
    scale = r
    for _it in range(30):
        d = xy - c
        dist = np.linalg.norm(d, axis=1)
        dist = np.where(dist > 1e-12, dist, 1e-12)
        res = dist - r
        med = float(np.median(res))
        mad = 1.4826 * float(np.median(np.abs(res - med)))
        # 尺度は大きい方から縮めるだけにする（初めの当てはめが外れ値に引かれていても、正しい円の点を捨てないように）。
        # 下限は半径の 1%（多角形で近似した穴の弦のたわみ・境界の辺の上の見本の点のずれを外れ値にしない）。
        scale = max(min(scale, 4.685 * mad), r * HOLE_SCALE_FLOOR)
        u = res / scale
        w = np.where(np.abs(u) < 1, (1 - u**2) ** 2, 0.0)
        if w.sum() < 6:
            return None
        J = np.stack([-d[:, 0] / dist, -d[:, 1] / dist, -np.ones(len(xy))], axis=1)
        sw = np.sqrt(w)
        step, *_ = np.linalg.lstsq(J * sw[:, None], -res * sw, rcond=None)
        c = c + step[:2]
        r = r + float(step[2])
        if not (np.all(np.isfinite(c)) and math.isfinite(r) and r > 0):
            return None
        if float(np.abs(step).max()) < r * 1e-7 and scale <= max(4.685 * mad, r * HOLE_SCALE_FLOOR) * 1.0001:
            break
    res = np.linalg.norm(xy - c, axis=1) - r
    return c, r, np.abs(res) < scale


def _hole_candidate(xy: np.ndarray, r_nom: float) -> tuple[np.ndarray, float] | None:
    """平面へ写した 1 つの穴の候補の点 (k,2) から、穴として使える円（中心, 半径）。径・当てはめ・囲み方の条件を満たさなければ None。"""
    fit = _robust_circle(xy)
    if fit is None:
        return None
    c, r, inl = fit
    if abs(r - r_nom) > HOLE_SIZE_TOLERANCE * r_nom:
        return None
    if inl.sum() < max(12, HOLE_MIN_INLIERS * len(xy)):
        return None
    rel = xy[inl] - c
    res = np.linalg.norm(rel, axis=1) - r
    if float(np.sqrt(np.mean(res**2))) > HOLE_FIT_RESIDUAL * r:
        return None
    sectors = np.unique(((np.arctan2(rel[:, 1], rel[:, 0]) + math.pi) / (2 * math.pi) * 8).astype(int) % 8)
    if len(sectors) < HOLE_MIN_SECTORS:
        return None
    return c, r


def _hole_point_groups(index: SurfaceIndex, center: np.ndarray, axis: np.ndarray, size: float, reach: float) -> list[np.ndarray]:
    """center の周り（軸に直交する向きに reach 以内）の、穴 1 つずつの手がかりの点のまとまり（3 次元の点 (k,3) の一覧）。

    - 開いた縁（板金のサーフェース・スキャンの STL の、壁の無い穴の口）: つながった境界の辺のまとまりごと。
    - 壁（ソリッド・壁まで測ったスキャン）: 軸に平行な向きの表面（法線が軸にほぼ直交する）の見本の点を、
      近い点どうしでつないだまとまりごと。
    size は穴の大きさの目安（内接円の半径）で、点をつなぐ距離と軸の向きに見る深さを決める。
    """
    from scipy.sparse.csgraph import connected_components
    from scipy.spatial import cKDTree

    a = axis / np.linalg.norm(axis)
    c = center.astype(np.float64)
    depth = max(reach, 3 * size)
    groups: list[np.ndarray] = []
    for loop in index.boundary_loops_near(c, reach):
        rel = loop - c
        # 軸の向きに大きく広がるまとまり（外周・大きな開口）は、穴の口ではない。
        if float(np.ptp(rel @ a)) > max(2 * size, index.diag * 1e-3) and len(loop) > 2000:
            continue
        inplane = rel - np.outer(rel @ a, a)
        near = np.linalg.norm(inplane, axis=1) <= reach + 2 * size
        if near.sum() >= 12:
            groups.append(loop[near])
    ids = np.asarray(index.tree.query_ball_point(c, r=math.hypot(reach, depth)), dtype=np.int64)
    if len(ids):
        pts = index.samples[ids]
        rel = pts - c
        wall = (np.abs(index.normals[index.owner[ids]] @ a) < 0.5) & (np.abs(rel @ a) <= depth)
        pts = pts[wall]
        if len(pts) >= 12:
            # 近い点どうしをつなぐ（穴の壁の 1 周は 1 つ、隣の穴・別の壁とは分ける）。点は多いので、link の半分の格子で
            # 間引いた代表の点どうしをつなぎ、格子ごとにまとまりの番号を戻す。
            link = max(0.4 * size, index.diag * SAMPLE_SPACING_RATIO * 1.5)
            keys = np.floor(pts / (link / 2)).astype(np.int64)
            _uk, first, inv = np.unique(keys, axis=0, return_index=True, return_inverse=True)
            inv = inv.reshape(-1)
            reps = pts[first]
            pairs = cKDTree(reps).query_pairs(link, output_type="ndarray") if len(reps) > 1 else np.zeros((0, 2), dtype=np.int64)
            if len(pairs):
                from scipy.sparse import coo_matrix

                g = coo_matrix((np.ones(len(pairs)), (pairs[:, 0], pairs[:, 1])), shape=(len(reps), len(reps)))
                _n, rep_label = connected_components(g, directed=False)
            else:
                rep_label = np.arange(len(reps))
            labels = rep_label[inv]
            order = np.argsort(labels, kind="stable")
            bounds = np.searchsorted(labels[order], np.arange(int(labels.max()) + 2))
            for lab in range(len(bounds) - 1):
                sel = order[bounds[lab] : bounds[lab + 1]]
                if len(sel) >= 12:
                    groups.append(pts[sel])
    return groups


def find_hole_candidates(index: SurfaceIndex, center: np.ndarray, axis: np.ndarray, radius: float, search: float) -> list[tuple[np.ndarray, float]]:
    """基準モデル（index）の center の周り（軸に直交する向きに search 以内）にある、呼び半径 radius に近い穴の一覧
    （中心は center を通り軸に直交する平面の上、半径）。

    穴の選択（ビューアの穴の一覧）と同じく、穴を 1 つずつ見つけてから（_hole_point_groups）比べる。
    それぞれ軸に直交する平面へ写して外れ値に強い円を当てはめ（_robust_circle）、径が近く、円に乗り、半周より広く
    囲むものだけを候補にする。
    """
    a = axis / np.linalg.norm(axis)
    u, v = _plane_basis(a)
    c = center.astype(np.float64)
    r_nom = max(radius, index.diag * 1e-4)
    groups = [np.stack([(g - c) @ u, (g - c) @ v], axis=1) for g in _hole_point_groups(index, c, a, r_nom, search + 1.5 * r_nom)]
    out: list[tuple[np.ndarray, float]] = []
    for xy in groups:
        got = _hole_candidate(xy, r_nom)
        if got is None:
            continue
        cxy, r = got
        if float(np.linalg.norm(cxy)) > search:
            continue
        out.append((c + cxy[0] * u + cxy[1] * v, r))
    return out


def fit_reference_hole(index: SurfaceIndex, center: np.ndarray, axis: np.ndarray, radius: float) -> tuple[np.ndarray, float] | None:
    """基準モデルの、center（基準の座標に移した対象の穴の中心）に対応する穴の中心（center を通り軸に直交する平面の上）と半径。

    周りの穴を 1 つずつ見つけ（find_hole_candidates）、径が近いもののうち中心がいちばん近い穴を対応穴にする。
    以前は center から 2.5 × 半径以内の壁・縁の点をまとめて 1 つの円を当てはめていたため、近くの別の穴・開口・板の縁の点が
    混ざって中心が数 mm ずれ（ピンとの隙間より大きい）、位置合わせが大きく外れることがあった。見つからなければ None。
    """
    a = axis / np.linalg.norm(axis)
    r_nom = max(radius, index.diag * 1e-4)
    search = max(HOLE_SEARCH_RADII * r_nom, index.diag * HOLE_SEARCH_DIAG)
    cands = find_hole_candidates(index, center, a, r_nom, search)
    if not cands:
        return None

    def off(c: np.ndarray) -> float:
        e = c - center
        return float(np.linalg.norm(e - (e @ a) * a))

    return min(cands, key=lambda cr: (off(cr[0]), abs(cr[1] - r_nom)))


def _sdf_grad(profile: dict[str, Any], xy: np.ndarray, h: float) -> tuple[np.ndarray, np.ndarray]:
    """形の符号付き距離 (k,) とその勾配 (k,2)（中心差分）。"""
    d = profile_sdf(profile, xy)
    gx = (profile_sdf(profile, xy + [h, 0]) - profile_sdf(profile, xy - [h, 0])) / (2 * h)
    gy = (profile_sdf(profile, xy + [0, h]) - profile_sdf(profile, xy - [0, h])) / (2 * h)
    return d, np.stack([gx, gy], axis=1)


def _robust_profile_center(xy: np.ndarray, profile: dict[str, Any], t0: np.ndarray) -> tuple[np.ndarray, np.ndarray, float] | None:
    """平面の点 (k,2)（形の x の向きを x 軸にした座標）に、形 profile（大きさ・向きは固定）の中心だけを外れ値に強く当てはめる
    （中心 (2,), 外れ値でない点の印 (k,), 尺度）。_robust_circle と同じく、Tukey の重みのガウス・ニュートン法で、尺度は残差の MAD。"""
    inr = profile_inradius(profile)
    if len(xy) < 12 or inr <= 0:
        return None
    h = inr * 1e-4
    t = t0.astype(np.float64)
    scale = inr
    for _it in range(40):
        res, g = _sdf_grad(profile, xy - t, h)
        med = float(np.median(res))
        mad = 1.4826 * float(np.median(np.abs(res - med)))
        scale = max(min(scale, 4.685 * mad), inr * HOLE_SCALE_FLOOR)
        u = res / scale
        w = np.where(np.abs(u) < 1, (1 - u**2) ** 2, 0.0)
        if w.sum() < 6:
            return None
        sw = np.sqrt(w)
        # 残差 sdf(xy − t) の t についての勾配は −g。
        step, *_ = np.linalg.lstsq(-g * sw[:, None], -res * sw, rcond=None)
        t = t + step
        if not np.all(np.isfinite(t)):
            return None
        if float(np.abs(step).max()) < inr * 1e-7 and scale <= max(4.685 * mad, inr * HOLE_SCALE_FLOOR) * 1.0001:
            break
    # 仕上げ: 外れ値でない点を同じ重みにした最小二乗。長穴の長い向きの位置は両端の弧の点だけで決まり、スキャンの縁の
    # 乱れ（内側へ寄る片寄り）に Tukey の重みが片側だけ効くと 0.1〜0.3 mm ずれるので、残った点で平均する。
    for _it in range(10):
        res, g = _sdf_grad(profile, xy - t, h)
        keep = np.abs(res - float(np.median(res))) < scale
        if keep.sum() < 6:
            return None
        step, *_ = np.linalg.lstsq(-g[keep], -res[keep], rcond=None)
        t = t + step
        if not np.all(np.isfinite(t)):
            return None
        if float(np.abs(step).max()) < inr * 1e-7:
            break
    res = profile_sdf(profile, xy - t)
    return t, np.abs(res - float(np.median(res))) < scale, scale


def _profile_candidate(xy: np.ndarray, profile: dict[str, Any]) -> np.ndarray | None:
    """平面へ写した 1 つの穴の候補の点 (k,2) が、形 profile の穴（大きさが近く、輪郭に乗り、周りを囲む）なら、その中心 (2,)。"""
    inr = profile_inradius(profile)
    t0 = (xy.min(axis=0) + xy.max(axis=0)) / 2
    fit = _robust_profile_center(xy, profile, t0)
    if fit is None:
        return None
    t, inl, _scale = fit
    if inl.sum() < max(12, HOLE_MIN_INLIERS * len(xy)):
        return None
    rel = xy[inl] - t
    res = profile_sdf(profile, rel)
    if float(np.sqrt(np.mean(res**2))) > HOLE_FIT_RESIDUAL * inr:
        return None
    sectors = np.unique(((np.arctan2(rel[:, 1], rel[:, 0]) + math.pi) / (2 * math.pi) * 8).astype(int) % 8)
    if len(sectors) < HOLE_MIN_SECTORS:
        return None
    return t


def fit_reference_profile(
    index: SurfaceIndex, center: np.ndarray, axis: np.ndarray, xdir: np.ndarray, profile: dict[str, Any]
) -> np.ndarray | None:
    """基準モデルの、center の近くにある丸以外の穴（profile の形・大きさ・向き。長穴は角 R が幅の半分の角 R の四角）の中心
    （center を通り軸に直交する平面の上）。

    fit_reference_hole と同じく、周りの穴を 1 つずつ見つけ（_hole_point_groups）、形の輪郭までの距離に外れ値に強い
    当てはめをして（_robust_profile_center。形の向きは対象の穴の向き）、形が合うもののうち中心がいちばん近い穴にする。
    近くの別の開口の点が混ざって中心が引っ張られず、スキャン（ATOS 等）のガタガタな縁でも中心が決まる。
    1 つも見つからなければ、まわりの点をまとめた当てはめ（_fit_profile_pooled）に戻る。
    """
    a = axis / np.linalg.norm(axis)
    x = xdir - (xdir @ a) * a
    x = x / np.linalg.norm(x)
    y = np.cross(a, x)
    c = center.astype(np.float64)
    inr = max(profile_inradius(profile), index.diag * 1e-4)
    reach = max(profile_circumradius(profile), inr)
    search = max(HOLE_SEARCH_RADII * inr, reach, index.diag * HOLE_SEARCH_DIAG)
    best: tuple[float, np.ndarray] | None = None
    for g in _hole_point_groups(index, c, a, inr, search + 1.5 * reach):
        rel = g - c
        xy = np.stack([rel @ x, rel @ y], axis=1)
        t = _profile_candidate(xy, profile)
        if t is None:
            continue
        off = float(np.linalg.norm(t))
        if off <= search and (best is None or off < best[0]):
            best = (off, t)
    if best is not None:
        return c + best[1][0] * x + best[1][1] * y
    return _fit_profile_pooled(index, center, axis, xdir, profile)


def _fit_profile_pooled(
    index: SurfaceIndex, center: np.ndarray, axis: np.ndarray, xdir: np.ndarray, profile: dict[str, Any]
) -> np.ndarray | None:
    """fit_reference_profile で穴が 1 つずつ見つからなかったときの代わり: center の周りの壁・縁の点をまとめて平面へ写し、形の輪郭までの距離が最小になるよう中心だけを動かす
    （ガウス・ニュートン法。形の向きは対象の穴の向き）。点が半周に満たない・足りないときは None。
    """
    a = axis / np.linalg.norm(axis)
    x = xdir - (xdir @ a) * a
    x = x / np.linalg.norm(x)
    y = np.cross(a, x)
    inr = max(profile_inradius(profile), index.diag * 1e-4)
    reach = max(profile_circumradius(profile), inr)
    h = inr * 1e-4
    c = center.astype(np.float64)
    for _pass in range(2):
        pts = _hole_points(index, c, a, 2.5 * reach)
        if len(pts) < 12:
            return None
        rel = pts - c
        xy = np.stack([rel @ x, rel @ y], axis=1)
        d = profile_sdf(profile, xy)
        keep = np.abs(rel @ a) <= 2.5 * reach
        keep &= ((d > -0.7 * inr) & (d < inr)) if _pass == 0 else (np.abs(d) < 0.3 * inr)
        if keep.sum() < 12:
            return None
        xy = xy[keep]
        t = np.zeros(2)
        for _it in range(10):
            r, g = _sdf_grad(profile, xy - t, h)
            step, *_ = np.linalg.lstsq(-g, -r, rcond=None)
            t = t + step
            if float(np.linalg.norm(step)) < inr * 1e-7:
                break
        if not np.all(np.isfinite(t)):
            return None
        rel2 = xy - t
        sectors = np.unique(((np.arctan2(rel2[:, 1], rel2[:, 0]) + math.pi) / (2 * math.pi) * 8).astype(int) % 8)
        if len(sectors) < 5:
            return None
        c = c + t[0] * x + t[1] * y
    return c


def _profile_rows(datum: HoleDatum, T: np.ndarray, center: np.ndarray, scale: float, index: SurfaceIndex) -> tuple[np.ndarray, np.ndarray] | None:
    """丸以外の基準穴の行: 基準の穴の中心に立てた丸ピン（半径 s）が、対象の穴の形を s だけ内側へ縮めた形の外へ出る分を押し戻す。

    縮めた形は「形の符号付き距離 ≤ −s」の点なので、残差は max(距離 + s, 0)。縮めた形が空（ピンが一番狭い向きより太い）なら
    距離 + s が最小のところ（形の中心の近く）へ寄せる。
    """
    assert datum.profile is not None
    q, a, x, y = datum.frame(T)
    c0 = fit_reference_profile(index, q, a, x, datum.profile)
    if c0 is None:
        raise _HoleMissing(datum.name)
    p = c0 - q
    xy = np.array([[p @ x, p @ y]])
    inr = profile_inradius(datum.profile)
    d, g = _sdf_grad(datum.profile, xy, max(inr, index.diag * 1e-4) * 1e-4)
    val = float(d[0]) + datum.pin / 2
    band = max(max(inr - datum.pin / 2, 0.0) * 0.05, index.diag * 1e-6)
    if val <= -band:
        return None
    # val の q についての勾配（p = c0 − q なので符号が逆）。
    direction = -(g[0, 0] * x + g[0, 1] * y)
    norm = float(np.linalg.norm(direction))
    if norm < 1e-12:
        return None
    dirs = (direction / norm)[None]
    J = np.hstack([np.cross((q - center)[None], dirs) / scale, dirs])
    return J, -np.array([max(val, 0.0)])


class _HoleMissing(Exception):
    """比較モデルに基準穴に当たる穴が見つからない（その繰り返しではその穴を使わない）。"""


# 当て面の行の種類。"all": 当て面の点ごとの行（平均のとき・D）、"push": 当て面の中心を法線の向きに押す 1 行（1 自由度）、
# "tilt": 当て面の傾き（法線に直交する 2 つの軸まわりの回転。押す向きと切り離した行）。
PAD_PARTS = ("all", "push", "tilt")


def _pad_rows(
    datum: PadDatum, T: np.ndarray, center: np.ndarray, scale: float, index: SurfaceIndex, floor: float, part: str
) -> tuple[np.ndarray, np.ndarray] | None:
    q = apply(T, datum.points)
    d, _near, n = index.closest(q)
    w = _trim(d, floor)
    if w.sum() < 3:
        return None
    if part == "all":
        J = np.hstack([np.cross(q - center, n) / scale, n]) * w[:, None]
        return J, -d * w
    # 当て面を平面とみて、押す向き（中心・平均の法線・平均の距離）と傾き（中心からの距離の差）に分ける。
    # 検査具の当て面（クランプ）は 1 点で法線の向きに押すので、まず押す向きだけを決め、傾きは自由度が余ったときだけ使う。
    ws = float(w.sum())
    pc = (q * w[:, None]).sum(axis=0) / ws
    nm = (n * w[:, None]).sum(axis=0)
    ln = float(np.linalg.norm(nm))
    if ln < 1e-12:
        return None
    nm = nm / ln
    dm = float((d * w).sum() / ws)
    if part == "push":
        J = np.concatenate([np.cross(pc - center, nm) / scale, nm])[None]
        return J, np.array([-dm])
    J = np.hstack([np.cross(q - pc, nm) / scale, np.zeros((len(q), 3))]) * w[:, None]
    return J, -(d - dm) * w


def _datum_rows(
    datum: PadDatum | HoleDatum,
    T: np.ndarray,
    center: np.ndarray,
    scale: float,
    index: SurfaceIndex,
    floor: float,
    part: str = "all",
    loops: HoleLoopSet | None = None,
    lock: bool = False,
) -> tuple[np.ndarray, np.ndarray] | None:
    """データム 1 つの、今の変換 T での (ヤコビアン (n,6), 残差 (n,))。拘束しない（穴がピンとの隙間の中）なら None。
    lock は丸ピンが縁に当たっている間、縁に沿う向きにも動かさないか（_pin_lock_rows。優先のときの穴だけの段）。

    比較モデルに対応する穴が見つからなければ _HoleMissing を投げる。part は当て面の行の種類（PAD_PARTS）。
    loops（比較モデルの穴の一覧）があれば、基準穴はその中から対応穴を選び、穴の縁の線で測る（_loop_rows）。一覧に対応する
    穴が無い（縁が欠けて穴検知が穴にできなかった等）ときだけ、表面の点から穴を探す（従来の方法）。
    """
    if isinstance(datum, PadDatum):
        return _pad_rows(datum, T, center, scale, index, floor, part)
    got = loops.fit(datum, T, index) if loops is not None else None
    if got is not None:
        loop, fitted = got
        if fitted is not None:
            return _fitted_rows(datum, fitted, T, center, scale, index, lock)
        return _loop_rows(datum, loop, T, center, scale, index, lock and datum.profile is None)
    if datum.profile is not None:
        return _profile_rows(datum, T, center, scale, index)
    q = apply(T, datum.center[None])[0]
    a = T[:3, :3] @ datum.axis
    fit = fit_reference_hole(index, q, a, datum.diameter / 2)
    if fit is None:
        raise _HoleMissing(datum.name)
    c0, _r = fit
    a = a / np.linalg.norm(a)
    e = (q - c0) - ((q - c0) @ a) * a
    dist = float(np.linalg.norm(e))
    clear = datum.clearance
    band = max(clear * 0.05, index.diag * 1e-6)
    if clear <= index.diag * 1e-6:
        # 隙間なし: 穴の中心をピンの軸に合わせる（軸に直交する 2 つの向き）。
        dirs = np.stack(_plane_basis(a))
        res = dirs @ e
    elif dist > clear - band:
        # 穴の縁がピンに当たる（はみ出す）分だけ押し戻す。縁の近くでは、それ以上外へ出ないよう今の位置で止める。
        dirs, res = _pin_lock_rows(a, e / dist, max(dist - clear, 0.0), lock)
    else:
        return None
    J = np.hstack([np.cross(np.repeat((q - center)[None], len(dirs), axis=0), dirs) / scale, dirs])
    return J, -res


def hole_search_radius(datum: HoleDatum, index: SurfaceIndex) -> float:
    """比較モデルで基準穴に当たる穴を探す範囲（ピンを立てる位置からの距離。fit_reference_hole・fit_reference_profile と同じ）。"""
    if datum.profile is not None:
        inr = max(profile_inradius(datum.profile), index.diag * 1e-4)
        return max(HOLE_SEARCH_RADII * inr, profile_circumradius(datum.profile), inr, index.diag * HOLE_SEARCH_DIAG)
    return max(HOLE_SEARCH_RADII * max(datum.diameter / 2, index.diag * 1e-4), index.diag * HOLE_SEARCH_DIAG)


# ---------------------------------------------------------------------------
# 比較モデルの穴の一覧（穴検知の結果）の縁で測る基準穴
# ---------------------------------------------------------------------------

# 穴の一覧から対応穴を選ぶとき、穴の法線とピンの軸のなす角の上限。
LOOP_MAX_TILT_DEG = 30.0
# ピンが縁に当たっているとみなす縁の点を、ピンの周りの向き（この数に分けた向き）ごとに 1 つにまとめる（隣り合う線分が
# 同じ当たりを何重にも数えないように）。
LOOP_CONTACT_BINS = 36
# 穴の縁の点に形を当てはめるときの既定: 縁の位置の係数（0 = 内側へいちばん出た点〔先端。最大内接に相当〕、0.5 = 当てはめた形
# そのもの〔最小二乗〕、1 = いちばん奥〔最小外接に相当〕）と、当てはめに使う点（当てはめからのずれが標準偏差のこの倍以内。0 なら全点）。
HOLE_EDGE_FIT = 0.0
HOLE_EDGE_SIGMA = 3.0
# 縁の点を取る間隔（穴の内接半径に対する割合）。
HOLE_EDGE_SPACING = 0.02


@dataclass
class HoleLoop:
    """比較モデルの穴 1 つの縁（穴検知 src/cad/topology.py の holes の線分。比較モデルの座標）。"""

    segments: np.ndarray  # (k,2,3) 線分の両端
    center: np.ndarray
    normal: np.ndarray
    radius: float  # 中心から縁（線分の中点）までの、穴の面の中の平均の距離


def hole_loops_from_segments(loops: Sequence[np.ndarray]) -> list[HoleLoop]:
    """穴ごとの縁の線分 (k,2,3) の並びから HoleLoop の並び（線分が 3 本に満たない・面積の無いものは除く）。"""
    out: list[HoleLoop] = []
    for raw in loops:
        seg = np.asarray(raw, dtype=np.float64).reshape(-1, 2, 3)
        if len(seg) < 3 or not np.isfinite(seg).all():
            continue
        length = np.linalg.norm(seg[:, 1] - seg[:, 0], axis=1)
        per = float(length.sum())
        if per <= 0:
            continue
        mid = (seg[:, 0] + seg[:, 1]) / 2
        c = (mid * length[:, None]).sum(axis=0) / per
        area_vec = 0.5 * np.cross(seg[:, 0] - c, seg[:, 1] - c).sum(axis=0)
        area = float(np.linalg.norm(area_vec))
        if area <= 1e-12 * per * per:
            continue
        n = area_vec / area
        rel = mid - c
        rel = rel - np.outer(rel @ n, n)
        out.append(HoleLoop(seg, c, n, float(np.linalg.norm(rel, axis=1).mean())))
    return out


def _edge_in_pin_frame(loop: HoleLoop, q: np.ndarray, a: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """ピンの軸（q を通る向き a）に直交する平面へ写した縁の線分の、軸にいちばん近い点 (k,2) とその距離 (k,)、平面の 2 本の向き。"""
    u, v = _plane_basis(a)
    rel = loop.segments - q
    p0 = np.stack([rel[:, 0] @ u, rel[:, 0] @ v], axis=1)
    p1 = np.stack([rel[:, 1] @ u, rel[:, 1] @ v], axis=1)
    d = p1 - p0
    dd = np.einsum("ij,ij->i", d, d)
    t = np.clip(-np.einsum("ij,ij->i", p0, d) / np.where(dd > 0, dd, 1.0), 0.0, 1.0)
    c = p0 + t[:, None] * d
    return c, np.linalg.norm(c, axis=1), u, v


def _inside_loop(loop: HoleLoop, q: np.ndarray, a: np.ndarray) -> bool:
    """ピンの軸が穴の縁の内側を通るか（軸に直交する平面へ写した縁で、回転数が 0 でない）。"""
    u, v = _plane_basis(a)
    rel = loop.segments - q
    ang0 = np.arctan2(rel[:, 0] @ v, rel[:, 0] @ u)
    ang1 = np.arctan2(rel[:, 1] @ v, rel[:, 1] @ u)
    turn = (ang1 - ang0 + math.pi) % (2 * math.pi) - math.pi
    return abs(float(turn.sum())) > math.pi


def _loop_inradius(loop: HoleLoop, a: np.ndarray) -> float:
    """穴の中心から縁までのいちばん近い距離（ピンの軸の向きに写して。穴の中心に置ける一番大きい円の半径の目安）。"""
    _c, dist, _u, _v = _edge_in_pin_frame(loop, loop.center, a)
    return float(dist.min())


def _loop_points(loop: HoleLoop, spacing: float) -> np.ndarray:
    """穴の縁の線の上に spacing 以下の間隔で取った点 (k,3)。"""
    seg = loop.segments
    n = np.clip(np.ceil(np.linalg.norm(seg[:, 1] - seg[:, 0], axis=1) / max(spacing, 1e-12)), 1, 256).astype(np.int64)
    idx = np.repeat(np.arange(len(seg)), n)
    t = (np.arange(len(idx)) - np.repeat(np.cumsum(n) - n, n)) / n[idx]
    return seg[idx, 0] + t[:, None] * (seg[idx, 1] - seg[idx, 0])


def _rot2(xy: np.ndarray, angle: float) -> np.ndarray:
    c, s = math.cos(angle), math.sin(angle)
    return np.stack([c * xy[:, 0] + s * xy[:, 1], -s * xy[:, 0] + c * xy[:, 1]], axis=1)


def _shape_residuals(xy: np.ndarray, profile: dict[str, Any] | None, prm: np.ndarray) -> np.ndarray:
    """縁の点 (k,2) の、形の輪郭までの符号付き距離（穴の内側〔材料の外〕が負）。

    profile が None なら丸穴で prm = (中心 x, y, 半径)。それ以外は形の大きさ・形は固定で prm = (中心 x, y, 回転角)。"""
    if profile is None:
        return np.linalg.norm(xy - prm[:2], axis=1) - prm[2]
    return profile_sdf(profile, _rot2(xy - prm[:2], prm[2]))


def _fit_shape(xy: np.ndarray, profile: dict[str, Any] | None, prm: np.ndarray, size: float, keep: np.ndarray | None = None) -> np.ndarray | None:
    """形を縁の点に当てはめたパラメーター（_shape_residuals の prm）。keep が None なら外れ値に強く（Tukey の重み、尺度は MAD）、
    与えられればその点だけで最小二乗（Gauss）。size は形の大きさの目安（収束・数値微分の刻み）。"""
    prm = prm.astype(np.float64).copy()
    h = np.array([size * 1e-5, size * 1e-5, (size * 1e-5) if profile is None else 1e-5])
    scale = size
    for _it in range(40):
        res = _shape_residuals(xy, profile, prm)
        if keep is None:
            med = float(np.median(res))
            mad = 1.4826 * float(np.median(np.abs(res - med)))
            scale = max(min(scale, 4.685 * mad), size * HOLE_SCALE_FLOOR)
            u = res / scale
            w = np.where(np.abs(u) < 1, (1 - u**2) ** 2, 0.0)
        else:
            w = keep.astype(np.float64)
        if w.sum() < 6:
            return None
        J = np.stack([(_shape_residuals(xy, profile, prm + np.eye(3)[i] * h[i]) - _shape_residuals(xy, profile, prm - np.eye(3)[i] * h[i])) / (2 * h[i]) for i in range(3)], axis=1)
        sw = np.sqrt(w)
        step, *_ = np.linalg.lstsq(J * sw[:, None], -res * sw, rcond=None)
        if profile is not None:
            step[2] = float(np.clip(step[2], -0.1, 0.1))
        prm = prm + step
        if not np.all(np.isfinite(prm)) or (profile is None and prm[2] <= 0):
            return None
        if float(np.abs(step[:2]).max()) < size * 1e-7 and abs(float(step[2])) < (size * 1e-7 if profile is None else 1e-8):
            break
    return prm


@dataclass
class FittedHole:
    """比較モデルの穴の縁に当てはめた形（ピンの相手にする穴）。比較モデルの座標。

    形の中心 origin、形の x・y の向き x・y（回転を含む）、形 profile（丸穴は当てはめた径の "circle"）、縁の位置の係数で
    形の輪郭を外へずらす量 offset（負なら内側。輪郭は profile_sdf − offset = 0）、当てはめの残差の情報。"""

    origin: np.ndarray
    x: np.ndarray
    y: np.ndarray
    profile: dict[str, Any]
    offset: float
    fit_diameter: float | None
    residual_min: float
    residual_max: float
    rms: float
    used: int
    total: int
    angle: float

    def sdf(self, q: np.ndarray, h: float) -> tuple[float, np.ndarray]:
        """点 q（3 次元）での、ずらした形の符号付き距離（内側が負）と、その q についての勾配（3 次元、形の面の中）。"""
        p = q - self.origin
        d, g = _sdf_grad(self.profile, np.array([[p @ self.x, p @ self.y]]), h)
        return float(d[0]) - self.offset, g[0, 0] * self.x + g[0, 1] * self.y

    @property
    def inradius(self) -> float:
        return profile_inradius(self.profile) + self.offset


def fit_hole_edge(
    loop: HoleLoop, a: np.ndarray, xdir: np.ndarray, profile: dict[str, Any] | None, edge_fit: float = HOLE_EDGE_FIT, sigma: float = HOLE_EDGE_SIGMA
) -> FittedHole | None:
    """比較モデルの穴の縁（loop）に、基準穴の形を当てはめる（スキャンのガタガタな縁・CAE の多角形の縁をそのまま使わない）。

    縁の点をピンの軸 a に直交する平面へ写し、丸穴（profile が None）は円（中心・径）、それ以外は ① の形・大きさのまま中心と回転を、
    外れ値に強く当てはめてから、ずれが標準偏差の sigma 倍以内の点だけで最小二乗（Gauss）にし直す（GOM の「使う点 3σ」と同じ。
    sigma が 0 なら全点）。そのうえで、使った点の残差の範囲で輪郭をずらす: edge_fit 0 = 内側へいちばん出た点（先端）、
    0.5 = 当てはめた形、1 = いちばん奥（間は線形）。当てはめられなければ None。
    """
    a = a / np.linalg.norm(a)
    x = xdir - (xdir @ a) * a
    if float(np.linalg.norm(x)) < 1e-9:
        x = _plane_basis(a)[0]
    x = x / np.linalg.norm(x)
    y = np.cross(a, x)
    size = loop.radius if profile is None else max(profile_inradius(profile), 1e-9)
    pts = _loop_points(loop, max(size * HOLE_EDGE_SPACING, 1e-9))
    o = loop.center
    xy = np.stack([(pts - o) @ x, (pts - o) @ y], axis=1)
    if len(xy) < 12:
        return None
    prm0 = np.array([0.0, 0.0, loop.radius]) if profile is None else np.zeros(3)
    prm = _fit_shape(xy, profile, prm0, size)
    if prm is None:
        return None
    keep = np.ones(len(xy), dtype=bool)
    if sigma > 0:
        for _pass in range(3):
            res = _shape_residuals(xy, profile, prm)
            s = float(np.sqrt(np.mean(res[keep] ** 2)))
            nxt = np.abs(res) <= sigma * max(s, size * 1e-9)
            if nxt.sum() < 12:
                break
            keep = nxt
            got = _fit_shape(xy, profile, prm, size, keep)
            if got is None:
                break
            prm = got
    res = _shape_residuals(xy, profile, prm)[keep]
    lo, hi = float(res.min()), float(res.max())
    f = float(np.clip(edge_fit, 0.0, 1.0))
    offset = lo * (1 - 2 * f) if f < 0.5 else hi * (2 * f - 1)
    if profile is None:
        shape = {"shape": "circle", "diameter": 2 * float(prm[2])}
        angle = 0.0
    else:
        shape, angle = profile, float(prm[2])
    c, s_ = math.cos(angle), math.sin(angle)
    return FittedHole(
        origin=o + prm[0] * x + prm[1] * y,
        x=c * x + s_ * y,
        y=-s_ * x + c * y,
        profile=shape,
        offset=offset,
        fit_diameter=2 * float(prm[2]) if profile is None else None,
        residual_min=lo,
        residual_max=hi,
        rms=float(np.sqrt(np.mean(res**2))),
        used=int(keep.sum()),
        total=int(len(xy)),
        angle=angle,
    )


class HoleLoopSet:
    """比較モデルの穴の一覧と、基準穴ごとに選んだ対応穴（一度選んだら位置合わせの間は変えない）。"""

    def __init__(self, loops: Sequence[HoleLoop], edge_fit: float = HOLE_EDGE_FIT, edge_sigma: float = HOLE_EDGE_SIGMA):
        self.loops = list(loops)
        self.edge_fit = edge_fit
        self.edge_sigma = edge_sigma
        self.matched: dict[str, int] = {}
        # 基準穴ごとに、対応穴の縁に当てはめた形（当てはめられなければ None。縁の線をそのまま使う）。
        self.fitted: dict[str, FittedHole | None] = {}

    def fit(self, datum: HoleDatum, T: np.ndarray, index: SurfaceIndex) -> tuple[HoleLoop, FittedHole | None] | None:
        """datum の対応穴と、その縁に当てはめた形（対応穴を選んだときに 1 回だけ当てはめる）。対応穴が無ければ None。"""
        loop = self.match(datum, T, index)
        if loop is None:
            return None
        if datum.name not in self.fitted:
            _q, a, x, _y = datum.frame(T)
            prof = datum.profile if datum.profile is not None and datum.profile.get("shape") != "circle" else None
            self.fitted[datum.name] = fit_hole_edge(loop, a, x, prof, self.edge_fit, self.edge_sigma)
        return loop, self.fitted[datum.name]

    def match(self, datum: HoleDatum, T: np.ndarray, index: SurfaceIndex) -> HoleLoop | None:
        """datum（今の変換 T で比較モデルの座標に置いたピン）に対応する穴。ピンの近く（hole_search_radius 以内）にあり、
        向き・大きさが合うもののうち、ピンの軸からいちばん近い穴。見つからなければ None（次の繰り返しでまた探す）。"""
        if datum.name in self.matched:
            return self.loops[self.matched[datum.name]]
        q, a, _x, _y = datum.frame(T)
        search = hole_search_radius(datum, index)
        if datum.profile is not None:
            lo, hi = 0.75 * profile_inradius(datum.profile), 1.25 * profile_circumradius(datum.profile)
        else:
            r = datum.diameter / 2
            lo, hi = (1 - HOLE_SIZE_TOLERANCE) * r, (1 + HOLE_SIZE_TOLERANCE) * r
        min_dot = math.cos(math.radians(LOOP_MAX_TILT_DEG))
        best: tuple[float, int] | None = None
        for i, loop in enumerate(self.loops):
            if abs(float(loop.normal @ a)) < min_dot or not (lo <= loop.radius <= hi):
                continue
            e = loop.center - q
            along = float(e @ a)
            off = float(np.linalg.norm(e - along * a))
            if off > search or abs(along) > search:
                continue
            if best is None or off < best[0]:
                best = (off, i)
        if best is None:
            return None
        self.matched[datum.name] = best[1]
        return self.loops[best[1]]


def _loop_rows(
    datum: HoleDatum, loop: HoleLoop, T: np.ndarray, center: np.ndarray, scale: float, index: SurfaceIndex, lock: bool = False
) -> tuple[np.ndarray, np.ndarray] | None:
    """穴の縁で測る基準穴の行: ピン（半径 pin/2）の軸から縁の線までの距離が半径より小さい（縁がピンに食い込む）分を、
    当たっている縁の点ごとにその点から軸への向きへ押し戻す。縁の近く（半径 + 帯）の点は、それ以上食い込まないよう今の位置で止める。

    ピンの軸が穴の外にあるときは、穴の中心へ寄せる。丸以外の穴・変形した穴も、実際に縁の当たるところで止まる。
    lock なら、縁に当たっている間は縁に沿う向きにも動かさない（_pin_lock_rows）。
    """
    q, a, _x, _y = datum.frame(T)
    rp = datum.pin / 2
    if not _inside_loop(loop, q, a):
        e = q - loop.center
        e = e - (e @ a) * a
        dist = float(np.linalg.norm(e))
        if dist <= 0:
            return None
        dirs = (e / dist)[None]
        res = np.array([dist])
    else:
        c, dist, u, v = _edge_in_pin_frame(loop, q, a)
        clear = max(_loop_inradius(loop, a) - rp, 0.0)
        band = max(clear * 0.05, index.diag * 1e-6)
        near = np.flatnonzero((dist < rp + band) & (dist > 0))
        if not len(near):
            return None
        # 向きごとに一番食い込む点だけを使う。
        bins = ((np.arctan2(c[near, 1], c[near, 0]) + math.pi) / (2 * math.pi) * LOOP_CONTACT_BINS).astype(int) % LOOP_CONTACT_BINS
        keep: dict[int, int] = {}
        for k, b in zip(near, bins):
            if b not in keep or dist[k] < dist[keep[b]]:
                keep[b] = int(k)
        ids = np.array(sorted(keep.values()))
        # 縁の点から軸への向き（q を動かすとその点からの距離が増える向き）。
        dirs = -(c[ids, 0:1] * u + c[ids, 1:2] * v) / dist[ids, None]
        res = np.minimum(dist[ids] - rp, 0.0)
        if lock:
            mean = dirs.sum(axis=0)
            if float(np.linalg.norm(mean)) > 1e-9:
                t = np.cross(a, mean / np.linalg.norm(mean))
                dirs, res = np.vstack([dirs, t[None]]), np.append(res, 0.0)
    J = np.hstack([np.cross(np.repeat((q - center)[None], len(dirs), axis=0), dirs) / scale, dirs])
    return J, -res


def _loop_report(datum: HoleDatum, loop: HoleLoop, T: np.ndarray) -> dict[str, Any]:
    """穴の縁で測った基準穴の結果（ピンの軸からの穴の中心のずれ・穴の中心での隙間・縁の食い込み）。"""
    q, a, _x, _y = datum.frame(T)
    rp = datum.pin / 2
    e = q - loop.center
    along = float(e @ a)
    inplane = e - along * a
    _c, dist, _u, _v = _edge_in_pin_frame(loop, q, a)
    inside = _inside_loop(loop, q, a)
    out: dict[str, Any] = {
        "found": True,
        "matched_by": "hole_edge",
        # 穴の中心を、ピンの軸に直交して q を通る平面へ写したもの。
        "nominal_center": [rnd(v, 6) for v in loop.center + along * a],
        "offset": rnd(float(np.linalg.norm(inplane)), 6),
        "clearance": rnd(max(_loop_inradius(loop, a) - rp, 0.0), 6),
        # ピンが縁に食い込んでいる量（0 なら縁の内側に収まっている）。ピンの軸が穴の外なら、縁までの距離 + 半径。
        "interference": rnd(max(rp - float(dist.min()), 0.0) if inside else rp + float(dist.min()), 6),
    }
    if datum.profile is None:
        out["nominal_diameter"] = rnd(2 * loop.radius, 6)
    return out


def _fitted_rows(
    datum: HoleDatum, hole: FittedHole, T: np.ndarray, center: np.ndarray, scale: float, index: SurfaceIndex, lock: bool = False
) -> tuple[np.ndarray, np.ndarray] | None:
    """縁に当てはめた形で測る基準穴の行: ピン（半径 pin/2）の軸が、形の輪郭をピンの半径だけ内側へ縮めた範囲から出る分を押し戻す
    （残差は max(符号付き距離 + 半径, 0)）。縁の近く（帯の中）では、それ以上出ないよう今の位置で止める。丸穴で隙間が無い（ピンが
    穴と同じか太い）ときは、穴の中心をピンの軸に合わせる（軸に直交する 2 つの向き）。lock なら、丸穴の縁に当たっている間は
    縁に沿う向きにも動かさない（_pin_lock_rows）。"""
    q, a, _x, _y = datum.frame(T)
    rp = datum.pin / 2
    clear = hole.inradius - rp
    if hole.profile["shape"] == "circle" and clear <= index.diag * 1e-6:
        e = q - hole.origin
        e = e - (e @ a) * a
        dirs = np.stack(_plane_basis(a))
        res = dirs @ e
    else:
        d, g = hole.sdf(q, max(hole.inradius, index.diag * 1e-4) * 1e-4)
        val = d + rp
        band = max(max(clear, 0.0) * 0.05, index.diag * 1e-6)
        if val <= -band:
            return None
        g = g - (g @ a) * a
        norm = float(np.linalg.norm(g))
        if norm < 1e-12:
            return None
        dirs, res = _pin_lock_rows(a, g / norm, max(val, 0.0), lock and hole.profile["shape"] == "circle")
    J = np.hstack([np.cross(np.repeat((q - center)[None], len(dirs), axis=0), dirs) / scale, dirs])
    return J, -res


def _pin_lock_rows(a: np.ndarray, push: np.ndarray, amount: float, lock: bool) -> tuple[np.ndarray, np.ndarray]:
    """丸ピンが穴の縁に当たっているときの向きと残差。push（押し戻す向き）へ amount だけ戻す。

    lock なら、縁に沿う向き（push と軸 a に直交）にも今の位置で止める行を足す。優先のときの穴だけの段（穴 1・穴 2）で使う:
    押し戻す向きだけを決めると、縁に沿う向きは後の段（穴 2・当て面）が自由に使えるが、丸穴の縁は曲がっているので、縁に沿って動かすと
    ピンは隙間の小ささに応じて大きく食い込む（隙間 0.03 で 0.4 動くと 0.4 近く食い込む）。次の繰り返しで押し戻しても、また後の段が
    ずらすのを繰り返して収まらず、当て面 A・B は合っているのに穴 1 が赤になっていた。検査具の丸ピンと同じく、縁に当たったら
    面内の位置を決める。1 自由度だけを決める穴 2 では、2 行の最小二乗で押し戻す量が回転で動かせる分に収まる（押し戻す向きが
    回転の向きとほぼ直交する、穴の間の距離が合わないときに、1 行で割り戻して大きく回り過ぎない）。
    """
    if not lock:
        return push[None], np.array([amount])
    return np.stack([push, np.cross(a, push)]), np.array([amount, 0.0])


def _fitted_report(datum: HoleDatum, hole: FittedHole, T: np.ndarray, loops: HoleLoopSet) -> dict[str, Any]:
    """縁に当てはめた形で測った基準穴の結果。offset はピンの軸から穴の中心までのずれ、clearance は穴の中心での隙間、
    interference はピンが輪郭（縁の位置の係数でずらしたもの）に食い込んでいる量、edge_range は縁のガタつき（使った点の残差の幅）。"""
    q, a, _x, _y = datum.frame(T)
    rp = datum.pin / 2
    e = q - hole.origin
    along = float(e @ a)
    d, _g = hole.sdf(q, max(hole.inradius, 1e-9) * 1e-4)
    out: dict[str, Any] = {
        "found": True,
        "matched_by": "hole_edge",
        "nominal_center": [rnd(v, 6) for v in hole.origin + along * a],
        "offset": rnd(float(np.linalg.norm(e - along * a)), 6),
        "clearance": rnd(max(hole.inradius - rp, 0.0), 6),
        "interference": rnd(max(d + rp, 0.0), 6),
        "edge_fit": rnd(float(np.clip(loops.edge_fit, 0.0, 1.0)), 4),
        "edge_sigma": rnd(float(loops.edge_sigma), 4),
        "edge_range": rnd(hole.residual_max - hole.residual_min, 6),
        "edge_rms": rnd(hole.rms, 6),
        "edge_points": [hole.used, hole.total],
    }
    if hole.fit_diameter is not None:
        out["nominal_diameter"] = rnd(hole.fit_diameter + 2 * hole.offset, 6)
        out["fit_diameter"] = rnd(hole.fit_diameter, 6)
    else:
        out["angle_deg"] = rnd(math.degrees(hole.angle), 4)
    return out


# 段の並び: 段ごとの ((データム, 重み, 当て面の行の種類) の並び, 決める自由度)。
Stages = list[tuple[list[tuple[PadDatum | HoleDatum, float, str]], int]]


def datum_icp(
    index: SurfaceIndex,
    stages: Stages,
    T0: np.ndarray,
    iterations: int = ICP_ITERATIONS,
    progress: Progress | None = None,
    min_share: float = 0.0,
    loops: HoleLoopSet | None = None,
) -> tuple[np.ndarray, int, set[str]]:
    """段ごとの（(データム, 重み, 行の種類) の並び, 決める自由度）でデータムに合わせる変換と、繰り返した回数と、
    最後の繰り返しで比較モデルに対応する穴が見つからなかった基準穴の名前。

    1 つの段に複数のデータムがあるとき、各データムの行は 重み / √(行の数) を掛けて、点の数によらず重みどおりに効かせる。
    対応する穴が見つからない基準穴は、その繰り返しでは使わずに残りのデータムで合わせる（優先順にできる限り合わせる）。
    1 回めの繰り返しでどのデータムも使えないとき（すべて対応する穴が見つからない）は AlignError。
    """
    T = T0.copy()
    scale = index.diag / 2
    floor = index.diag * 1e-4
    anchors = [d.points if isinstance(d, PadDatum) else d.center[None] for st, _cap in stages for d, _w, _part in st]
    it = 0
    missing: set[str] = set()
    for it in range(1, iterations + 1):
        if progress is not None:
            progress((it - 1) / iterations)
        center = np.concatenate([apply(T, p) for p in anchors]).mean(axis=0)
        rows = []
        missing = set()
        for members, cap in stages:
            Js, rs = [], []
            # 穴だけの段（優先のときの穴 1・穴 2）は、丸ピンが縁に当たったら縁に沿う向きにも止める（_pin_lock_rows）。
            lock = len(members) == 1 and isinstance(members[0][0], HoleDatum)
            for datum, weight, part in members:
                try:
                    got = _datum_rows(datum, T, center, scale, index, floor, part, loops, lock)
                except _HoleMissing:
                    missing.add(datum.name)
                    continue
                if got is None:
                    continue
                J, r = got
                k = weight / math.sqrt(max(len(r), 1))
                Js.append(J * k)
                rs.append(r * k)
            if Js:
                rows.append((np.vstack(Js), np.concatenate(rs), cap))
        if not rows:
            if it == 1 and missing:
                holes = {d.name: d for st, _cap in stages for d, _w, _p in st if isinstance(d, HoleDatum)}
                raise AlignError(
                    " / ".join(_NO_HOLE.format(name=n, search=hole_search_radius(holes[n], index)) for n in sorted(missing))
                )
            break
        step = _clamp_step(_solve_prioritized(rows, scale, min_share), index.diag)
        T = _increment(step[:3], step[3:], center) @ T
        if float(np.linalg.norm(step[:3])) * scale + float(np.linalg.norm(step[3:])) < index.diag * 1e-8:
            break
    return T, it, missing


def _datum_report(datum: PadDatum | HoleDatum, T: np.ndarray, index: SurfaceIndex, loops: HoleLoopSet | None = None) -> dict[str, Any]:
    """合わせた後のデータムの様子（点: 当て面の偏差、穴: ピンの軸からのずれ・隙間）。loops があれば穴は縁の線で測る。"""
    if isinstance(datum, PadDatum):
        d, _near, _n = index.closest(apply(T, datum.points))
        return {
            "type": "point",
            "point": [rnd(v, 6) for v in datum.point],
            "pad_radius": rnd(datum.radius, 6),
            "points": int(len(d)),
            "mean": rnd(float(d.mean()), 6),
            "rms": rnd(float(np.sqrt(np.mean(d**2))), 6),
        }
    q = apply(T, datum.center[None])[0]
    a = T[:3, :3] @ datum.axis
    out: dict[str, Any] = {
        "type": "hole",
        "center": [rnd(v, 6) for v in datum.center],
        "diameter": rnd(datum.diameter, 6),
        "pin": rnd(datum.pin, 6),
        "clearance": rnd(datum.clearance, 6),
    }
    if datum.pin > datum.diameter:
        out["pin_larger_than_hole"] = True
    out["search"] = rnd(hole_search_radius(datum, index), 6)
    if datum.profile is not None:
        out["shape"] = datum.profile["shape"]
    got = loops.fit(datum, T, index) if loops is not None else None
    if got is not None:
        loop, fitted = got
        out.update(_fitted_report(datum, fitted, T, loops) if fitted is not None else _loop_report(datum, loop, T))
        return out
    if datum.profile is not None:
        q, a, x, _y = datum.frame(T)
        c0 = fit_reference_profile(index, q, a, x, datum.profile)
        out["found"] = c0 is not None
        if c0 is not None:
            e = (q - c0) - ((q - c0) @ a) * a
            out.update(nominal_center=[rnd(v, 6) for v in c0], offset=rnd(float(np.linalg.norm(e)), 6))
        return out
    fit = fit_reference_hole(index, q, a, datum.diameter / 2)
    out["found"] = fit is not None
    if fit is not None:
        c0, r0 = fit
        a = a / np.linalg.norm(a)
        e = (q - c0) - ((q - c0) @ a) * a
        out.update(nominal_center=[rnd(v, 6) for v in c0], nominal_diameter=rnd(2 * r0, 6), offset=rnd(float(np.linalg.norm(e)), 6))
    return out


def _parse_datum(name: str, raw: Any, target: TargetMesh, index: SurfaceIndex, pad_radius: float, rng: np.random.Generator) -> PadDatum | HoleDatum | None:
    """ビューアから来たデータム（{type: "point", point} か {type: "hole", center, axis, diameter, pin}）。"""
    if not isinstance(raw, dict):
        return None

    def vec(v: Any) -> np.ndarray | None:
        try:
            a = np.array(v, dtype=np.float64).reshape(3)
        except (TypeError, ValueError):
            return None
        return a if np.all(np.isfinite(a)) else None

    def num(v: Any) -> float | None:
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v > 0 else None

    is_hole = raw.get("type") == "hole"
    if is_hole != (name in HOLE_DATUMS):
        raise AlignError(
            f"datum {name} must be a datum hole" if name in HOLE_DATUMS else f"datum {name} must be a point (datum holes go to H1 / H2)"
        )
    if is_hole:
        c, a, dia, pin = vec(raw.get("center")), vec(raw.get("axis")), num(raw.get("diameter")), num(raw.get("pin"))
        if c is None or a is None or dia is None or float(np.linalg.norm(a)) < 1e-12:
            raise AlignError(f"datum hole {name} needs the center, axis and diameter of the hole")
        a = a / np.linalg.norm(a)
        profile, xdir = _parse_profile(name, raw.get("profile"), a, num, vec)
        if profile is not None:
            dia = 2 * profile_inradius(profile)
        return HoleDatum(name, c, a, dia, pin if pin is not None else dia, profile, xdir)
    p = vec(raw.get("point"))
    if p is None:
        return None
    radius = pad_radius if pad_radius > 0 else index.diag * PAD_RADIUS_RATIO
    pts = target.pad_points(p, radius, PAD_POINTS, rng)
    if len(pts) < 3:
        raise AlignError(f"datum {name}: no surface of the model within {radius:.4g} of the picked point")
    return PadDatum(name, p, radius, pts)


def _parse_profile(name: str, raw: Any, axis: np.ndarray, num: Any, vec: Any) -> tuple[dict[str, Any] | None, np.ndarray | None]:
    """基準穴の形（{shape, width, height, cornerRadius, sides, acrossFlats, xDirection}）。丸・無し・other は (None, None)
    （丸穴として扱う）。"""
    if not isinstance(raw, dict) or raw.get("shape") not in SDF_SHAPES or raw.get("shape") == "circle":
        return None, None
    shape = raw["shape"]
    x = vec(raw.get("xDirection"))
    if x is not None:
        x = x - (x @ axis) * axis
    if x is None or float(np.linalg.norm(x)) < 1e-9:
        raise AlignError(f"datum hole {name} needs the x direction of its {shape} shape")
    x = x / np.linalg.norm(x)
    if shape == "polygon":
        sides, flats = raw.get("sides"), num(raw.get("acrossFlats"))
        if not isinstance(sides, int) or isinstance(sides, bool) or sides < 3 or flats is None:
            raise AlignError(f"datum hole {name} needs the number of sides and the across-flats size of its polygon")
        return {"shape": shape, "sides": sides, "acrossFlats": flats}, x
    w, h = num(raw.get("width")), num(raw.get("height"))
    if w is None or h is None:
        raise AlignError(f"datum hole {name} needs the width and height of its {shape}")
    out: dict[str, Any] = {"shape": shape, "width": max(w, h), "height": min(w, h)}
    if h > w:
        x = np.cross(axis, x)
    if shape == "roundedRectangle":
        r = raw.get("cornerRadius")
        out["cornerRadius"] = float(r) if isinstance(r, (int, float)) and not isinstance(r, bool) and math.isfinite(r) and r >= 0 else 0.0
    return out, x


def _pca(points: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    c = points.mean(axis=0)
    _, vecs = np.linalg.eigh(np.cov((points - c).T))
    return c, vecs[:, ::-1]


def coarse_candidates(source: np.ndarray, index: SurfaceIndex, rng: np.random.Generator) -> list[np.ndarray]:
    """重心と主軸を合わせた初めの位置の候補（主軸の向きの取り方 4 通り）。"""
    ref = index.sample_points(max(len(source), 2000), rng)
    cs, Es = _pca(source)
    cr, Er = _pca(ref)
    # eigh の固有ベクトルの並びは右手系とは限らない。両方を右手系にそろえないと、下の 4 通り（符号の積が +1）が
    # すべて鏡映（det < 0）になって捨てられ、初めの位置の候補が 1 つも無くなる。
    if np.linalg.det(Es) < 0:
        Es[:, 2] *= -1
    if np.linalg.det(Er) < 0:
        Er[:, 2] *= -1
    out = []
    for signs in ((1, 1, 1), (1, -1, -1), (-1, 1, -1), (-1, -1, 1)):
        R = Er @ np.diag(signs) @ Es.T
        if np.linalg.det(R) < 0:
            continue
        T = np.eye(4)
        T[:3, :3] = R
        T[:3, 3] = cr - R @ cs
        out.append(T)
    return out


def align(
    target: TargetMesh,
    index: SurfaceIndex,
    method: str,
    *,
    start: np.ndarray | None = None,
    faces: Sequence[int] = (),
    triangles: np.ndarray | None = None,
    datums: dict[str, Any] | None = None,
    datum_dof: dict[str, int] | None = None,
    datum_mode: str = "priority",
    hole_loops: Sequence[np.ndarray] | None = None,
    hole_edge_fit: float = HOLE_EDGE_FIT,
    hole_edge_sigma: float = HOLE_EDGE_SIGMA,
    pad_radius: float = 0.0,
    d_weight: float = DATUM_D_WEIGHT,
    seed: int = 0,
    progress: Progress | None = None,
    side: str = "auto",
) -> tuple[np.ndarray, dict[str, Any]]:
    """位置合わせの変換（対象 → 基準）と、その記録（方法・合いの指標・使った面・データム）。

    side はベストフィットで使う ① の面（BESTFIT_SIDES）。"auto" は比較モデルの面と向きの合う ① の面にだけ当てる。

    triangles は "faces" で使う target の三角形の番号（範囲選択で面の一部だけを選んだとき。ビューアのメッシュの三角形の並び）。
    渡されれば faces の代わりにそれを使う。

    datums は {"A": {"type": "point", "point": [x, y, z]}, ..., "H1": {"type": "hole", "center", "axis", "diameter", "pin"}, ...}
    （対象の座標。A〜D は点、H1・H2 は基準穴。D・穴は任意）。

    hole_loops は index の側のモデルの穴の縁（穴検知 src/cad/topology.py の holes の線分。穴ごとに (k,2,3)。index の座標）。
    渡されれば、基準穴はこの中から対応穴を選んで縁の線で測る（アダプティブメッシュの継ぎ目・潰れた三角形・スキャンのノイズが
    穴の縁につながっても、表面の点から円を当てはめる方法のように穴を見失わない）。縁の点には基準穴の形を当てはめ（fit_hole_edge）、
    hole_edge_fit（0 = 先端、0.5 = 当てはめた形、1 = いちばん奥）・hole_edge_sigma（当てはめに使う点。標準偏差の倍数、0 で全点）で
    ピンの相手にする輪郭を決める。
    progress は進み具合（0〜1）で呼ぶ。AlignCancelled を投げれば止まる（そのまま呼んだ側へ伝わる）。
    """

    def part(lo: float, hi: float) -> Progress | None:
        if progress is None:
            return None
        return lambda f: progress(lo + (hi - lo) * f)

    rng = np.random.default_rng(seed)
    T0 = np.eye(4) if start is None else start
    if method == "none":
        return T0, {"method": "none"}
    if method == "bestfit":
        if side not in BESTFIT_SIDES:
            raise AlignError(f"unknown best-fit side {side!r}")
        src, src_n = target.sample_with_normals(ICP_POINTS, rng)
        if len(src) < 6:
            raise AlignError("the model has no triangles to align")
        pick = rng.choice(len(src), size=min(COARSE_POINTS, len(src)), replace=False)
        small, small_n = src[pick], src_n[pick]
        orient, how = (0.0, "both") if side == "both" else surface_orientation(index, src, src_n, T0)
        if orient:
            index._oriented_tree()  # 並べて詰める前に作っておく

        def coarse(cand: np.ndarray) -> tuple[np.ndarray, float] | None:
            try:
                T, _info = icp(index, [(small, 6)], cand, iterations=COARSE_ITERATIONS, normals=[small_n], orient=orient)
            except AlignError:
                return None
            return T, fit_score(index, small, small_n, T, orient)

        # 初めの位置の候補（今の位置と、重心・主軸を合わせた 4 通り）はスレッドで並べて詰める。今の位置から詰めた結果が
        # 最良とわずかの差なら今の位置を採る（ほぼ対称な形で、点数のわずかな差で裏返った位置へ飛ばないように）。
        cands = [T0, *coarse_candidates(src, index, rng)]
        got = _wait_all([_pool().submit(coarse, c) for c in cands], progress, 0.0, 0.4)
        scored = [(i, g) for i, g in enumerate(got) if g is not None]
        best_T = T0
        if scored:
            i_best, (best_T, best_score) = min(scored, key=lambda x: x[1][1])
            if got[0] is not None and i_best != 0 and got[0][1] <= best_score * (1 + CURRENT_POSE_MARGIN) + index.diag * 1e-4:
                best_T = got[0][0]
        T, info = icp(index, [(src, 6)], best_T, progress=part(0.4, 1.0), normals=[src_n], orient=orient)
        used = "both" if not orient else ("front" if orient > 0 else "back")
        if orient and info["inlier_ratio"] < ORIENT_MIN_INLIERS:
            # 向きの合う対応が少ない（① の三角形の向きがそろっていない等）。向きを見ずに合わせ直す。
            T, info = icp(index, [(src, 6)], best_T)
            used, how = "both", "fallback"
        return T, {"method": "bestfit", "side": side, "surface_side": used, "side_by": how, **info}
    if method == "faces":
        if triangles is not None and len(triangles):
            tris = np.unique(np.asarray(triangles, dtype=np.int64))
            tris = tris[(tris >= 0) & (tris < len(target.triangles))]
        else:
            tris = target.triangles_of_faces(faces)
        src = target.sample(ICP_POINTS, rng, tris)
        if len(src) < 6:
            raise AlignError("select faces of the model to align with (best fit on the selected faces)")
        T, info = icp(index, [(src, 6)], T0, progress=progress)
        return T, {
            "method": "faces",
            "faces": sorted({int(f) for f in faces})[:200],
            "face_count": len(set(faces)),
            "triangle_count": int(len(tris)),
            **info,
        }
    if method == "datum":
        if datum_mode not in DATUM_MODES:
            raise AlignError(f"unknown datum mode {datum_mode!r}")
        dof = {**DATUM_DOF, **(datum_dof or {})}
        parsed = {n: _parse_datum(n, (datums or {}).get(n), target, index, pad_radius, rng) for n in DATUM_NAMES}
        if progress is not None:
            progress(0.1)
        given = {n: d for n, d in parsed.items() if d is not None}
        if not given:
            raise AlignError("pick the datums (A, and B / C / D or the datum holes H1 / H2 if needed) before aligning by datums")
        stages: Stages = []
        used: dict[str, Any] = {}
        if datum_mode == "average":
            stages.append(([(d, 1.0, "all") for d in given.values()], 6))
            for n in given:
                used[n] = {"weight": 1.0}
        else:
            # 検査具と同じ順: 穴（ピン）で面内の位置と向きを決めてから、当て面 A・B・C を優先順にそれぞれ 1 点で法線の向きに
            # 押す（穴 2 本と 3 点のクランプなら、3 点が同じ高さになるよう載る）。当て面の傾き（A の残りの 2・B の残りの 1）は、
            # その後で自由度が余ったときだけ使う（穴が無く A・B・C が別の面にあれば A の面・B の線・C の点の 3-2-1 になる）。
            tilts: Stages = []
            for n in PRIORITY_ORDER:
                cap = int(max(0, min(6, dof.get(n, 0))))
                if n not in given or cap <= 0:
                    continue
                d = given[n]
                if isinstance(d, HoleDatum):
                    stages.append(([(d, 1.0, "all")], cap))
                else:
                    stages.append(([(d, 1.0, "push")], 1))
                    if cap > 1:
                        tilts.append(([(d, 1.0, "tilt")], cap - 1))
                used[n] = {"dof": cap}
            stages += tilts
            if "D" in given:
                w = float(max(d_weight, 0.0))
                if stages:
                    # D は最後の段に低い重みで加わる（先の段で決めた向きは動かさない）。
                    members, cap = stages[-1]
                    stages[-1] = ([*members, (given["D"], w, "all")], cap)
                else:
                    stages.append(([(given["D"], 1.0, "all")], 6))
                used["D"] = {"weight": w}
        # 比較モデルの穴の一覧（穴検知の結果）があれば、基準穴はその縁で測る。無ければ表面の点から穴を探す（従来の方法）。
        loops = HoleLoopSet(hole_loops_from_segments(hole_loops), hole_edge_fit, hole_edge_sigma) if hole_loops is not None else None
        T, it, missing = datum_icp(
            index, stages, T0, progress=part(0.1, 1.0), min_share=PRIORITY_MIN_SHARE if datum_mode == "priority" else 0.0, loops=loops
        )
        for n in used:
            used[n].update(_datum_report(given[n], T, index, loops))
        pts = np.concatenate([apply(T, d.points) for d in given.values() if isinstance(d, PadDatum)] or [np.zeros((0, 3))])
        info: dict[str, Any] = {"method": "datum", "datum_mode": datum_mode, "datums": used, "iterations": it}
        unused = [n for n in used if n in missing or used[n].get("found") is False]
        if unused:
            # 比較モデルに対応する穴が見つからず、使わずに合わせた基準穴（エラーにはしない）。
            info["unused_datums"] = unused
        if len(pts):
            d, _near, _n = index.closest(pts)
            info["rms"] = rnd(float(np.sqrt(np.mean(d**2))), 6)
            info["points"] = int(len(d))
        return T, info
    raise AlignError(f"unknown alignment method {method!r}")


# ---------------------------------------------------------------------------
# 偏差
# ---------------------------------------------------------------------------


def deviations(target: TargetMesh, index: SurfaceIndex, T: np.ndarray, progress: Progress | None = None) -> np.ndarray:
    """対象の各頂点（ビューア用データの並び）の、基準の表面までの符号付き距離（float32）。"""
    from .analysis import weld

    upos, inv = weld(target.positions.astype(np.float32))
    d, _near, _n = index._closest(apply(T, upos.astype(np.float64)), None, progress)
    return d[inv].astype(np.float32)


def surface_corners_at(
    index: SurfaceIndex, positions: np.ndarray, triangles: np.ndarray, points: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    """points (q,3) の最近点が載る基準の三角形の角（頂点の番号 (q,3) int64）と、その中の重心座標（重み (q,3)、和は 1）。

    index は positions・triangles（基準の頂点・三角形）から作ったもの。曲率の「① との差」で、比較モデルの頂点に
    対応する ① の表面の点を、① の頂点ごとの値（ブラウザで平滑化した曲率など）から補うのに使う。
    """
    pts = np.asarray(points, dtype=np.float64).reshape(-1, 3)
    pos = np.asarray(positions, dtype=np.float64).reshape(-1, 3)
    if not len(pts):
        return np.zeros((0, 3), dtype=np.int64), np.zeros((0, 3))
    tri = np.empty(len(pts), dtype=np.int64)
    _d, near, _n = index._closest(pts, tri)
    corner = np.asarray(triangles, dtype=np.int64).reshape(-1, 3)[tri]
    a, b, c = pos[corner[:, 0]], pos[corner[:, 1]], pos[corner[:, 2]]
    v0, v1, v2 = b - a, c - a, near - a
    d00 = np.einsum("ij,ij->i", v0, v0)
    d01 = np.einsum("ij,ij->i", v0, v1)
    d11 = np.einsum("ij,ij->i", v1, v1)
    d20 = np.einsum("ij,ij->i", v2, v0)
    d21 = np.einsum("ij,ij->i", v2, v1)
    den = d00 * d11 - d01 * d01
    ok = den != 0
    safe = np.where(ok, den, 1.0)
    wv = np.clip(np.where(ok, (d11 * d20 - d01 * d21) / safe, 1 / 3), 0, 1)
    ww = np.clip(np.where(ok, (d00 * d21 - d01 * d20) / safe, 1 / 3), 0, 1)
    wu = np.clip(1 - wv - ww, 0, 1)
    weights = np.stack([wu, wv, ww], axis=1)
    total = weights.sum(axis=1, keepdims=True)
    total[total == 0] = 1
    return corner, weights / total


def surface_field_at(
    index: SurfaceIndex, positions: np.ndarray, triangles: np.ndarray, field: np.ndarray, points: np.ndarray
) -> np.ndarray:
    """points (q,3) の最近点での、基準の頂点ごとの値 field (n, m) を、最近点が載る三角形の中で重心座標で補った値 (q, m)。"""
    pos = np.asarray(positions, dtype=np.float64).reshape(-1, 3)
    vals = np.asarray(field, dtype=np.float64).reshape(len(pos), -1)
    corner, weights = surface_corners_at(index, pos, triangles, points)
    return np.einsum("qk,qkm->qm", weights, vals[corner])


def deviation_stats(values: np.ndarray, weights: np.ndarray | None = None, tolerance: float | None = None) -> dict[str, Any]:
    """偏差の統計（面積で重み付け）。tolerance があれば ±tolerance に入る面積の割合も。"""
    v = np.asarray(values, dtype=np.float64)
    if not len(v):
        return {}
    w = np.ones_like(v) if weights is None or len(weights) != len(v) else np.asarray(weights, dtype=np.float64)
    if w.sum() <= 0:
        w = np.ones_like(v)
    mean = float(np.average(v, weights=w))
    out: dict[str, Any] = {
        "min": rnd(float(v.min()), 6),
        "max": rnd(float(v.max()), 6),
        "mean": rnd(mean, 6),
        "std": rnd(float(np.sqrt(np.average((v - mean) ** 2, weights=w))), 6),
        "rms": rnd(float(np.sqrt(np.average(v**2, weights=w))), 6),
        "abs_p95": rnd(float(_weighted_quantile(np.abs(v), w, 0.95)), 6),
    }
    if tolerance is not None and tolerance > 0:
        out["tolerance"] = rnd(tolerance, 6)
        out["within_tolerance_ratio"] = rnd(float(w[np.abs(v) <= tolerance].sum() / w.sum()), 4)
        out["above_ratio"] = rnd(float(w[v > tolerance].sum() / w.sum()), 4)
        out["below_ratio"] = rnd(float(w[v < -tolerance].sum() / w.sum()), 4)
    return out


def _weighted_quantile(v: np.ndarray, w: np.ndarray, q: float) -> float:
    order = np.argsort(v)
    cw = np.cumsum(w[order])
    i = int(np.searchsorted(cw, q * cw[-1]))
    return float(v[order][min(i, len(v) - 1)])


def face_deviation_stats(target: TargetMesh, values: np.ndarray, faces: Sequence[int], tolerance: float | None = None) -> dict[str, Any]:
    """選んだ面ごとの偏差の統計（面の頂点の値を面積で重み付け）。"""
    weights = target.vertex_weights()
    out: dict[str, Any] = {}
    for f in faces:
        tris = target.triangles_of_faces([f])
        if not len(tris):
            continue
        verts = np.unique(target.triangles[tris].ravel())
        out[str(int(f))] = deviation_stats(values[verts], weights[verts], tolerance)
    return out


def base_face_deviation_stats(
    base: TargetMesh,
    base_index: SurfaceIndex,
    compared: TargetMesh,
    values: np.ndarray,
    T: np.ndarray,
    faces: Sequence[int],
    tolerance: float | None = None,
) -> dict[str, Any]:
    """① の選んだ面ごとの、比較モデルの偏差の統計。

    比較モデルの三角形の重心（T で ① の座標へ動かしたもの。値は 3 つの頂点の平均、重みは三角形の面積）のうち、
    ① の表面の最近点がその面に載るものを使う（頂点は面の境目に載りやすく、どの面か決まらないため重心で見る）。
    base_index は base（① の表示用の三角形。面ごとの範囲を持つ）と同じ三角形で作った索引。
    """
    wanted = sorted({int(f) for f in faces if 0 <= int(f) < len(base.face_ranges)})
    if not wanted or not len(compared.triangles):
        return {}
    face_of_tri = np.full(len(base.triangles), -1, dtype=np.int64)
    for f, (s, c) in enumerate(base.face_ranges):
        if int(c) > 0:
            face_of_tri[int(s) : int(s) + int(c)] = f
    centroids = compared.positions[compared.triangles].mean(axis=1)
    tri = base_index.nearest_triangles(apply(T, centroids))
    face = face_of_tri[np.clip(tri, 0, len(face_of_tri) - 1)]
    v = np.asarray(values, dtype=np.float64)[compared.triangles].mean(axis=1)
    out: dict[str, Any] = {}
    for f in wanted:
        m = face == f
        if m.any():
            out[str(f)] = deviation_stats(v[m], compared.areas[m], tolerance)
    return out
