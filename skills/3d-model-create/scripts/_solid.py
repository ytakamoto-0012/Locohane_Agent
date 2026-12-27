"""カメラの位置が決まった写真から、閉じた立体のメッシュを作る。

輪郭の外にある所を削り（どの写真でも物の中に写る所だけが残る）、輪郭では分からないくぼみは予測した奥行きで削る。
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np
from scipy import ndimage

import _depth
from _fit import Rig


_DOUBT = 0.02  # 予測した奥行きの誤差（物の大きさに対する比）
_CARVED = 1.5  # くぼみを彫ったことで増えてよい、輪郭の食い違いの太さ（物の大きさに対する %）
_SOFT = 2.0  # 奥行きをならす幅（格子の数）


@dataclass
class Field:
    """格子の上の、表面までの距離（内側が正）。"""

    value: np.ndarray
    low: np.ndarray  # 格子の端
    step: float

    def points(self) -> np.ndarray:
        axes = [self.low[i] + self.step * np.arange(n) for i, n in enumerate(self.value.shape)]
        return np.stack(np.meshgrid(*axes, indexing="ij"), -1).reshape(-1, 3)


def _signed(mask: np.ndarray) -> np.ndarray:
    return (cv2.distanceTransform(mask, cv2.DIST_L2, 5) - cv2.distanceTransform(1 - mask, cv2.DIST_L2, 5)).astype(np.float32)


def _sample(image: np.ndarray, uv: np.ndarray, nearest: bool = False) -> np.ndarray:
    """画像の値。uv は画素の中心が 0.5 の座標。はみ出した所は端の値。"""
    n = 30000
    pad = -len(uv) % n
    m = np.vstack([uv, np.zeros((pad, 2))]).astype(np.float32).reshape(-1, n, 2) - 0.5
    return cv2.remap(image, m[..., 0], m[..., 1], cv2.INTER_NEAREST if nearest else cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE).reshape(-1)[: len(uv)]


def _outside(rig: Rig, xyz: np.ndarray) -> np.ndarray:
    """写真ごとの、輪郭までの距離（内側が正。長さの単位は世界座標）。"""
    out = []
    for v, r, t, m in zip(rig.views, rig.r, rig.t, rig.masks):
        q = xyz @ r.T + t
        side = m.shape[0]
        uv = q[:, :2] / np.maximum(q[:, 2:], 1e-6) * v.focal + side / 2
        inside = np.clip(uv, 0, side)
        out.append((_sample(_signed(m), uv) - np.linalg.norm(uv - inside, axis=1)) * q[:, 2] / v.focal)
    return np.array(out, np.float32)


def _desk(rig: Rig, inside: np.ndarray, step: float) -> float:
    """机の高さ。推定した高さ（z = 0）で切ると、写真に写っている所が消えるときは、消えない高さまで下げる。

    inside は、輪郭だけで削り出した立体の中の点。机の高さの推定は物の大きさの 1 割ほど外れることがあり、高すぎると、
    机に寝かせた細い軸のような低い部分が丸ごと無くなる。
    """
    if not len(inside):
        return 0.0
    level = 0.0
    for v, r, t in zip(rig.views, rig.r, rig.t):
        q = inside @ r.T + t
        k = 1.5 * step * v.focal / float(np.median(q[:, 2]))
        cell = np.floor(q[:, :2] / q[:, 2:] * v.focal / k).astype(np.int64)
        cell -= cell.min(0)
        top = np.full(int((cell.max(0) + 1).prod()), -np.inf)
        np.maximum.at(top, cell[:, 0] * int(cell[:, 1].max() + 1) + cell[:, 1], inside[:, 2])  # 画素の先にある、いちばん高い所
        level = min(level, float(np.percentile(top[np.isfinite(top)], 1)))
    return level


def carve(rig: Rig, cells: int = 150) -> Field:
    """輪郭と机だけで削り出した立体。"""
    if any((r @ rig.center + t)[2] < 1.3 * rig.radius for r, t in zip(rig.r, rig.t)):
        raise ValueError(
            "the images do not fit together as one object, so no model was made. Look at the images: if --object was not clear, run it once more with "
            "the color and the kind of the whole object and --ask-again. If it was clear, the object was moved between the photos or only a part of it is visible: ask the user for new photos"
        )

    def field(low: np.ndarray, high: np.ndarray, n: int) -> Field:
        step = float((high - low).max() / (n - 1))
        f = Field(np.zeros(tuple(np.ceil((high - low) / step).astype(int) + 1), np.float32), low, step)
        xyz = f.points()
        e = np.sort(_outside(rig, xyz), 0)
        value = e[0]
        if len(e) >= 6:  # 1 枚だけが物の外だと言う所は、少しだけ疑う
            value = np.where(e[1] > 0, np.maximum(e[0], np.minimum(e[1], e[0] + 0.01 * rig.radius)), e[0])
        if rig.floor:
            value = np.minimum(value, xyz[:, 2] - _desk(rig, xyz[value > -0.5 * step], step))
        f.value = value.reshape(f.value.shape)
        return f

    rough = field(rig.center - rig.radius * 1.3, rig.center + rig.radius * 1.3, 90)
    where = np.argwhere(rough.value > -rough.step)
    if not len(where) or rough.value.max() <= 0:
        raise ValueError("the outlines in the images do not share any space")
    low, high = rough.low + (where.min(0) - 2) * rough.step, rough.low + (where.max(0) + 2) * rough.step
    return field(low, high, cells)


def hollow(rig: Rig, f: Field, depths: list[np.ndarray], trust: list[np.ndarray], doubtful: float = _DOUBT, reach: float = 0.05) -> Field:
    """予測した奥行きで、輪郭では分からないくぼみを削る。"""
    size = float(2 * rig.radius / 1.2)
    near = reach * size
    xyz = f.points()
    use = np.flatnonzero(f.value.reshape(-1) > -4 * f.step)
    p = xyz[use]
    gaps, weights = [], []
    for v, r, t, m, d, sure in zip(rig.views, rig.r, rig.t, rig.masks, depths, trust):
        q = p @ r.T + t
        n, side = d.shape[0], m.shape[0]
        focal = v.focal * n / side
        uv = q[:, :2] / q[:, 2:] * focal + n / 2
        # 面が斜めに写っている所ほど、奥行きは当てにならない。面までの距離は、斜めの分だけ短くする。
        soft = cv2.GaussianBlur(d, (0, 0), 1.0)
        slope = np.hypot(cv2.Sobel(soft, cv2.CV_32F, 1, 0, ksize=3) / 8, cv2.Sobel(soft, cv2.CV_32F, 0, 1, ksize=3) / 8) * focal / d
        face = 1 / np.sqrt(1 + slope**2)
        cos = _sample(face.astype(np.float32), uv)
        gap = (q[:, 2] - _sample(d, uv)) * cos  # 正なら、見えている面より奥
        w = _sample((sure * face).astype(np.float32), uv) * ((uv > 1) & (uv < n - 1)).all(1)
        gaps.append(np.clip(gap, -near, near))
        weights.append(np.where(gap > near, 0, w))  # 隠れている所は分からない
    g, w = np.array(gaps, np.float32), np.array(weights, np.float32)
    order = np.argsort(g, 0)
    c = np.cumsum(np.take_along_axis(w, order, 0), 0)
    mean = np.take_along_axis(np.take_along_axis(g, order, 0), (c >= 0.5 * c[-1]).argmax(0)[None], 0)[0]  # 重み付きの中央値から始める
    for _ in range(3):  # ほかと食い違う写真の重みを下げる
        k = w / (1 + ((g - mean) / (0.3 * near)) ** 2)
        mean = (g * k).sum(0) / np.maximum(k.sum(0), 1e-6)
    shape = f.value.shape
    total, weight = np.zeros(len(xyz), np.float32), np.zeros(len(xyz), np.float32)
    total[use], weight[use] = mean * k.sum(0), k.sum(0)
    total, weight = total.reshape(shape), weight.reshape(shape)
    # 奥行きの無いすき間（輪郭のすぐ内側など）は、まわりの面をなめらかに延ばす。
    have = np.zeros(shape, np.float32)
    value = np.full(shape, np.float32(near))
    for sigma in (0.7, 1.5, 3.0):
        a, b = ndimage.gaussian_filter(total, sigma), ndimage.gaussian_filter(weight, sigma)
        fill = (have == 0) & (b > 0.05)
        value[fill], have[fill] = a[fill] / b[fill], 1
    # 予測した奥行きの細かい凸凹をならす（遠く離れた面どうしは混ぜない）
    value = ndimage.gaussian_filter(value, _SOFT)
    # 輪郭の立体との差が小さい所は、奥行きの誤差とみなして輪郭の方を信じる（境目に段が付かないよう、少しずつ切り替える）。
    doubt = doubtful * size
    value = value + doubt * np.clip((4 * doubt - f.value) / (3 * doubt), 0, 1)
    # 細い部分（軸など）は、奥行きの誤差の方が太さより大きいので、輪郭どおりに残す。
    cells = int(np.ceil(0.03 * size / f.step))
    thick = ndimage.gaussian_filter(ndimage.maximum_filter(f.value, 2 * cells + 1), 1.5) / size
    # ただし、見えている面よりはっきり手前にある所（輪郭だけでは削れない薄い板）は残さない。
    value = value + np.clip((0.035 - thick) / 0.01, 0, 1) * 0.6 * near
    return Field(_whole(rig, f, np.minimum(f.value, value)), f.low, f.step)


def _whole(rig: Rig, f: Field, value: np.ndarray) -> np.ndarray:
    """削りすぎた所を戻す。どの写真でも、物が写っている画素の先には必ず立体が残るようにする。"""
    shape = value.shape
    use = np.flatnonzero(f.value.reshape(-1) > 0)
    p, hull = f.points()[use], f.value.reshape(-1)[use]
    looks = []
    for v, r, t, m in zip(rig.views, rig.r, rig.t, rig.masks):
        q = p @ r.T + t
        side = m.shape[0]
        k = f.step * v.focal / float(np.median(q[:, 2])) * 1.8  # 格子 1 つ分より少し大きい画素
        n = int(side / k) + 1
        uv = np.clip((q[:, :2] / q[:, 2:] * v.focal + side / 2) / k, 0, n - 1).astype(int)
        looks.append(uv[:, 1] * n + uv[:, 0])
    for sigma in (6.0, 4.0, 3.0, 2.0, 2.0):
        now = value.reshape(-1)[use]
        lift, weight = np.zeros(value.size, np.float32), np.zeros(value.size, np.float32)
        for cell in looks:
            order = np.lexsort((now, cell))
            last = np.r_[cell[order][1:] != cell[order][:-1], True]
            top = order[last]  # それぞれの画素の先で、いちばん立体に近い所
            touch = top[(hull[top] < 3 * f.step) | (now[top] < 0)]  # 輪郭に接する所と、足りない所
            touch = touch[hull[touch] > 0.5 * f.step]
            np.add.at(lift, use[touch], np.maximum(-now[touch], 0))
            np.add.at(weight, use[touch], 1)
        if lift.max() < 0.5 * f.step:
            break
        # 足りない量をなめらかにつないで足す（1 か所ずつ足すと表面がでこぼこになる）。
        up, w = (ndimage.gaussian_filter(k.reshape(shape), sigma) for k in (lift, weight))
        value = np.minimum(f.value, value + 1.3 * up / (w + 0.002))
    return value


def mesh(f: Field, smooth: float = 0.8) -> tuple[np.ndarray, np.ndarray]:
    """(頂点, 三角形)。いちばん大きいかたまりだけを、閉じた面にする。"""
    from vtkmodules.util.numpy_support import numpy_to_vtk, vtk_to_numpy
    from vtkmodules.vtkCommonDataModel import vtkImageData
    from vtkmodules.vtkFiltersCore import vtkFlyingEdges3D, vtkWindowedSincPolyDataFilter

    value = np.pad(f.value, 2, constant_values=-f.step)
    low = f.low - 2 * f.step
    value = np.clip(value, -4 * f.step, 4 * f.step)
    if smooth:
        value = ndimage.gaussian_filter(value, smooth)
    label, count = ndimage.label(value > 0)
    if not count:
        raise ValueError("nothing is left of the object")
    body = label == 1 + int(np.argmax(ndimage.sum_labels(np.ones_like(label), label, range(1, count + 1))))
    empty, count = ndimage.label(~body)  # 中の空洞はふさぐ
    body |= empty != empty[0, 0, 0]
    value = np.where(body, np.maximum(value, 1e-4 * f.step), np.minimum(value, -1e-4 * f.step))
    image = vtkImageData()
    image.SetDimensions(*value.shape)
    image.SetSpacing(f.step, f.step, f.step)
    image.SetOrigin(*low)
    image.GetPointData().SetScalars(numpy_to_vtk(value.ravel("F").astype(np.float32), 1))
    cut = vtkFlyingEdges3D()
    cut.SetInputData(image)
    cut.SetValue(0, 0.0)
    cut.ComputeNormalsOff()
    cut.Update()
    fair = vtkWindowedSincPolyDataFilter()  # 縮ませずにざらつきだけを取る
    fair.SetInputConnection(cut.GetOutputPort())
    fair.SetNumberOfIterations(20)
    fair.SetPassBand(0.03)
    fair.NormalizeCoordinatesOn()
    fair.NonManifoldSmoothingOn()
    fair.FeatureEdgeSmoothingOff()
    fair.BoundarySmoothingOff()
    fair.Update()
    out = fair.GetOutput()
    v, t = vtk_to_numpy(out.GetPoints().GetData()).astype(float), vtk_to_numpy(out.GetPolys().GetConnectivityArray()).reshape(-1, 3).copy()
    a, b, c = (v[t[:, i]] for i in range(3))
    if (np.cross(a, b) * c).sum() < 0:  # 面の表が外を向くようにする
        t = t[:, ::-1]
    return v, t


def off_by(rig: Rig, v: np.ndarray, t: np.ndarray) -> np.ndarray:
    """写真ごとの、輪郭がまとまって食い違う所の太さ（物の大きさに対する %）。

    輪郭のずれの平均（_output.compare）では、一か所だけの大きな欠けは、合っている所に薄められて見えなくなる。
    """
    out = []
    for view, r, move, m in zip(rig.views, rig.r, rig.t, rig.masks):
        q = v @ r.T + move
        have = np.zeros(m.shape, np.uint8)
        for tri in (q[:, :2] / q[:, 2:] * view.focal + m.shape[0] / 2).round().astype(np.int32)[t]:
            cv2.fillConvexPoly(have, tri, 1)
        ys, xs = np.nonzero(m)
        both = [cv2.distanceTransform(np.pad(a & (1 - b), 1), cv2.DIST_L2, 5).max() for a, b in ((m, have), (have, m))]
        out.append(200 * max(both) / max(np.ptp(xs), np.ptp(ys)))
    return np.array(out)


def volume(v: np.ndarray, t: np.ndarray) -> float:
    a, b, c = (v[t[:, i]] for i in range(3))
    return float((np.cross(a, b) * c).sum() / 6)


def build(rig: Rig, cells: int = 150) -> tuple[np.ndarray, np.ndarray]:
    """(頂点, 三角形)。"""
    outline = carve(rig, cells)
    depths, trust, _ = _depth.align(rig.views, rig.r, rig.t, rig.masks, rig.depths, 2 * rig.radius / 1.2)
    whole = mesh(outline)
    base = off_by(rig, *whole)
    # 黒い物や光る物では奥行きの予測が外れ、彫りすぎて輪郭まで欠けることがある。そのときは、浅いくぼみを信じないで彫り直し、それでもだめなら彫らない。
    for doubtful in (_DOUBT, 2.5 * _DOUBT):
        made = mesh(hollow(rig, outline, depths, trust, doubtful))
        if (off_by(rig, *made) - base).max() < _CARVED:
            return made
    rig.dents = False
    return whole
