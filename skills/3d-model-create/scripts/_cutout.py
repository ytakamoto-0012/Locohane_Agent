"""写真から物だけを切り抜く。LLM は物を囲む四角だけを答え、細かい輪郭は切り抜き専用のモデル（SAM 2.1）が決める。

色で切り抜くと、影・テカリ・定規などを物に含めたり、机と同じ色の部分が欠けたりする。
四角だけを SAM に渡すと、物の一部（赤い所だけなど）が返ることがあるので、予測した奥行きから
「机より高い所」を求めて、物の内側の点も一緒に渡し、返った候補の中からそれに合うものを選ぶ。
"""

from __future__ import annotations

from dataclasses import dataclass, field

import cv2
import numpy as np

from _predict import View, open_model, vision_dir

MODEL = vision_dir() / "sam2.1-hiera-small"
FILES = ("vision_encoder_fp16.onnx", "prompt_encoder_mask_decoder.onnx")  # 同じ名前の .onnx_data も要る
_SAM = 1024
_PINHOLE = 0.004  # これより小さい穴は、切り抜きの誤りとみなす（物の面積に対する比）
_BEHIND = 0.02  # 穴とみなすのは、縁よりこれだけ奥が写っているときだけ（物の大きさに対する比）
_OTHERS = 10  # 残しておく切り抜きの候補の数
_THIN = 0.012  # これより細い物（ひも・コード）は切り抜きから外す（物の大きさに対する比の半分）


@dataclass
class Scene:
    """1 枚の写真の、机と物のおおよその場所（奥行きの予測から）。画素は奥行きの画像のもの。"""

    xyz: np.ndarray  # 画素ごとの点（この写真のカメラの座標）
    size: float  # 物のおおよその大きさ
    ring: np.ndarray  # 物のまわりの、机が写っていそうな画素
    box: np.ndarray  # LLM の答えた四角
    photo: np.ndarray  # 写真の中の画素（写真の外は引き伸ばしてある）
    desk: np.ndarray | None = None  # 机の面 (法線 3, d)。法線・x + d が机からの高さ
    sure: float = 0.0  # まわりの画素のうち、机の面に合ったものの割合
    height: np.ndarray | None = None  # 画素ごとの、机からの高さ（奥行きの反りを直してある）


@dataclass
class Cut:
    """view.image と同じ大きさの切り抜き（0 か 1）。"""

    mask: np.ndarray
    more: np.ndarray  # 奥行きを見て足した部分も含めたもの（コードなど、物ではない部分を足していることがある）
    fit: float  # 手がかりとの一致（0〜1）
    others: list[np.ndarray] = field(default_factory=list)  # 選ばなかった候補（ほかの写真と食い違ったときに使う）


def _plane(q: np.ndarray, size: float) -> tuple[np.ndarray | None, float]:
    """点にいちばん多く合う面 (法線, d) と、合った点の割合。"""
    rng, best = np.random.default_rng(0), (0.0, None)
    q = q[rng.permutation(len(q))[:4000]]
    if len(q) < 200:
        return None, 0.0
    for _ in range(300):
        a = q[rng.integers(len(q), size=3)]
        n = np.cross(a[1] - a[0], a[2] - a[0])
        long = np.linalg.norm(n)
        if long < 1e-12 or abs(n[1]) < 0.1 * long:  # 机は、横から見ても少しは上を向いている
            continue
        n = n / long
        hit = (np.abs((q - a[0]) @ n) < 0.012 * size).mean()
        if hit > best[0]:
            best = (hit, np.r_[n, -n @ a[0]])
    hit, p = best
    if p is None:
        return None, 0.0
    near = q[np.abs(q @ p[:3] + p[3]) < 0.02 * size]
    if len(near) > 50:
        c = near.mean(0)
        n = np.linalg.svd(near - c, full_matrices=False)[2][2]
        p = np.r_[n, -n @ c]
    return (p if p[1] < 0 else -p), float(hit)  # 画像の上の方が高い側


def _scene(view: View, depth: np.ndarray) -> Scene:
    n = depth.shape[0]
    k = n / view.image.shape[0]
    f, b = view.focal * k, view.box * k
    s = max(b[2] - b[0], b[3] - b[1])
    u, v = np.meshgrid(np.arange(n) + 0.5, np.arange(n) + 0.5)
    xyz = np.stack([(u - n / 2) / f * depth, (v - n / 2) / f * depth, depth], 2)
    inside = (u > b[0]) & (u < b[2]) & (v > b[1]) & (v < b[3])
    zc = float(np.median(depth[inside]))
    size = float(s / f * zc)
    ring = ~inside & (u > b[0] - 0.4 * s) & (u < b[2] + 0.4 * s) & (v < b[3] + 0.4 * s) & (v > (b[1] + b[3]) / 2) & (np.abs(depth - zc) < size)
    photo = cv2.warpPerspective(np.ones(view.photo_size[::-1], np.uint8), np.diag([k, k, 1]) @ view.warp, (n, n)) > 0
    return Scene(xyz, size, ring & photo, b, photo)


def find_desk(views: list[View], rs: list[np.ndarray], depths: list[np.ndarray]) -> tuple[list[Scene], np.ndarray | None]:
    """(写真ごとの机と物の場所, 上向き（世界座標）)。

    1 枚ずつ求めた面は、机の端や低い位置から撮った写真で外れる。写真どうしの向きは分かっているので、
    いちばん多くの写真に合う上向きを 1 つ選び、どの写真もその向きで机の高さだけを求め直す。
    """
    scenes = [_scene(v, d) for v, d in zip(views, depths)]
    found = [_plane(s.xyz[s.ring], s.size) for s in scenes]
    ups = [(r.T @ p[:3], hit) for r, (p, hit) in zip(rs, found) if p is not None and hit > 0.3]
    if not ups:
        return scenes, None
    n, w = np.array([u for u, _ in ups]), np.array([h for _, h in ups])
    near = np.abs(n @ n.T) > np.cos(np.radians(12))
    best = near[int((near @ w).argmax())]
    ref = n[best][int(w[best].argmax())]
    up = ((n * np.sign(n @ ref)[:, None] * w[:, None])[best]).sum(0)
    up /= np.linalg.norm(up)
    if np.median([-(r @ up)[1] for r in rs]) < 0:
        up = -up
    for s, r in zip(scenes, rs):
        h = s.xyz[s.ring] @ (r @ up)
        if len(h) < 200:
            continue
        # いちばん点の多い高さが机。
        step = 0.01 * s.size
        count, edge = np.histogram(h, np.arange(h.min() - step, h.max() + 2 * step, step))
        smooth = np.convolve(count, np.ones(4), "same")
        level = edge[int(smooth.argmax())]
        hit = np.abs(h - level) < 0.03 * s.size
        s.desk, s.sure = np.r_[r @ up, -float(np.median(h[hit]))], float(hit.mean())
        s.height = _height(s)
    return scenes, up


def _height(s: Scene) -> np.ndarray:
    """机からの高さ。予測した奥行きでは、平らな机も少し反っているので、机をゆるい曲面とみなして差を取る。"""
    d = s.xyz[..., 2]
    n = d.shape[0]
    b, long = s.box, max(s.box[2] - s.box[0], s.box[3] - s.box[1])
    u, v = np.meshgrid(np.arange(n) + 0.5, np.arange(n) + 0.5)
    x, y = (u - (b[0] + b[2]) / 2) / long, (v - (b[1] + b[3]) / 2) / long
    terms = np.stack([np.ones_like(x), x, y, x * x, x * y, y * y], 2)  # 平らな面なら、奥行きの逆数は x と y の 1 次式
    flat = np.abs(s.xyz @ s.desk[:3] + s.desk[3])
    around = (np.abs(x) < 0.5 * (b[2] - b[0]) / long + 0.35) & (np.abs(y) < 0.5 * (b[3] - b[1]) / long + 0.35)
    around &= s.photo
    use = around & (flat < 0.12 * s.size)
    ray = s.xyz[int((b[1] + b[3]) / 2), int((b[0] + b[2]) / 2)]
    look = -float(s.desk[:3] @ ray) / float(np.linalg.norm(ray))  # 見下ろす角度の sin
    if look < 0.06 or s.sure < 0.5 or use.sum() < 500:  # 机とほぼ同じ高さから撮ると、机が少ししか写らず曲面は決まらない
        return (s.xyz @ s.desk[:3] + s.desk[3]).astype(np.float32)
    height = flat
    for grow in range(4):  # 手前から奥へ、机とみなす範囲を広げる
        use = around & (height < 0.12 * s.size) & (height > -0.3 * s.size)
        a, q = terms[use], 1 / d[use]
        w = np.exp(-((height[use] / (0.05 * s.size)) ** 2))
        for step in range(6):
            ridge = np.diag([0, 0, 0, 1, 1, 1]) * 0.003 * w.sum()
            c = np.linalg.solve(a.T @ (a * w[:, None]) + ridge, a.T @ (w * q))
            e = s.desk[3] * (1 - (a @ c) / q) / s.size  # 高さ
            w = np.where(e > 0, np.exp(-((e / (0.015 if grow else 0.04)) ** 2)), 1 / (1 + (e / 0.03) ** 2))
        height = s.desk[3] * (1 - (terms @ c) * d)
    return height.astype(np.float32)


def _extent(m: np.ndarray) -> np.ndarray:
    """範囲を囲む四角 (x0, y0, x1, y1)。端の細い飛び出しは無視する。"""
    ys, xs = np.nonzero(m)
    return np.array([np.percentile(xs, 0.5), np.percentile(ys, 0.5), np.percentile(xs, 99.5) + 1, np.percentile(ys, 99.5) + 1])


def _box_iou(a: np.ndarray, b: np.ndarray) -> float:
    both = np.prod(np.maximum(np.minimum(a[2:], b[2:]) - np.maximum(a[:2], b[:2]), 0))
    return float(both / (np.prod(a[2:] - a[:2]) + np.prod(b[2:] - b[:2]) - both + 1e-9))


def _raised(s: Scene) -> np.ndarray | None:
    """机より高い所のうち、四角の中の物とつながっている部分（おおよその物の範囲）。

    どの高さから物とみなすかは物の厚みで変わる（細い軸は低い）ので、いくつか試して、LLM の四角といちばん合うものを選ぶ。
    """
    if s.height is None:
        return None
    n = s.xyz.shape[0]
    b, long = s.box, max(s.box[2] - s.box[0], s.box[3] - s.box[1])
    u, v = np.meshgrid(np.arange(n) + 0.5, np.arange(n) + 0.5)
    pad = 0.35 * long
    near = (u > b[0] - pad) & (u < b[2] + pad) & (v > b[1] - pad) & (v < b[3] + pad) & s.photo
    inside = (u > b[0]) & (u < b[2]) & (v > b[1]) & (v < b[3])
    d = s.xyz[..., 2]
    core = inside & (s.height > 0.03 * s.size)
    near &= np.abs(d - np.median(d[core if core.any() else inside])) < 0.8 * s.size
    # 物と後ろの物の境目では、奥行きが急に変わる。
    jump = cv2.morphologyEx(d.astype(np.float32), cv2.MORPH_GRADIENT, _disk(1)) > 0.12 * s.size
    best: tuple[float, np.ndarray | None] = (0.62, None)
    for level in (0.015, 0.03, 0.06):
        for cut in (False, True):
            m = (s.height > level * s.size) & near
            m = cv2.morphologyEx((m & ~jump if cut else m).astype(np.uint8), cv2.MORPH_OPEN, _disk(0.008 * long))
            label = cv2.connectedComponents(m)[1]
            if not m[inside].any():
                continue
            m = (label == np.bincount(label[inside & (m > 0)]).argmax()).astype(np.uint8)
            if cut:
                m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, _disk(2))
            fit = _box_iou(_extent(m), b)
            if fit > best[0] + 0.02:
                best = (fit, m)
    return best[1]


def _spread(m: np.ndarray, count: int) -> np.ndarray:
    """範囲の内側（縁から離れた所）に散らばった点。"""
    deep = cv2.distanceTransform(m, cv2.DIST_L2, 5)
    ys, xs = np.nonzero(deep > 0.35 * deep.max())
    q, d = np.c_[xs, ys] + 0.5, deep[ys, xs]
    out = [q[int(d.argmax())]]
    while len(out) < count:
        far = np.min([np.linalg.norm(q - o, axis=1) for o in out], 0)
        out.append(q[int((far * np.minimum(d / d.max(), 0.6)).argmax())])
    return np.array(out)


def _around(m: np.ndarray, box: np.ndarray) -> np.ndarray:
    """範囲から少し離れたまわりの点（物ではない所として渡す）。"""
    long = max(box[2] - box[0], box[3] - box[1])
    line = max(cv2.findContours(cv2.dilate(m, _disk(0.1 * long)), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)[0], key=len)[:, 0]
    q = line[np.linspace(0, len(line) - 1, 9).astype(int)[:-1]].astype(float)
    return q[((q > 4) & (q < m.shape[0] - 5)).all(1)]


def _iou(a: np.ndarray, b: np.ndarray) -> float:
    return float((a & b).sum() / max((a | b).sum(), 1))


class Cutter:
    """物を画素単位で切り抜くモデル（SAM 2.1 small。ONNX を CPU で動かす）。"""

    def __init__(self) -> None:
        self.encoder, self.decoder = (open_model(MODEL / f) for f in FILES)

    def __call__(self, view: View, scene: Scene) -> Cut | None:
        """四角と、机より高い所を手がかりに切り抜く。見つからなければ None。"""
        side = view.image.shape[0]
        up = side / scene.xyz.shape[0]
        coarse = _raised(scene)
        hint = None if coarse is None else cv2.resize(coarse, (side, side), interpolation=cv2.INTER_NEAREST)
        box = view.box.astype(float)
        if hint is not None:
            ys, xs = np.nonzero(hint)
            box = np.r_[np.minimum(box[:2], [xs.min(), ys.min()]), np.maximum(box[2:], [xs.max() + up, ys.max() + up])]
        cut = self._cut(view, box, hint)
        if cut is not None:
            cut.mask, cut.more = close_false_holes(cut.mask, scene), close_false_holes(cut.more, scene)
            cut.others = [close_false_holes(m, scene) for m in cut.others]
        return cut

    @staticmethod
    def _complete(soft: np.ndarray, rough: np.ndarray, ask, back) -> np.ndarray:
        """手がかりにはあるのに切り抜きに無いまとまり（色の違うしっぽ・軸など）を、そこだけ切り抜き直して足す。"""
        for _ in range(3):
            have = (soft > 0).astype(np.uint8)
            size = max(np.ptp(np.nonzero(rough)[0]), np.ptp(np.nonzero(rough)[1]))
            left = rough.astype(np.uint8) & (1 - cv2.dilate(have, _disk(0.01 * size)))
            left = _biggest(cv2.morphologyEx(left, cv2.MORPH_OPEN, _disk(0.008 * size)))
            if left is None or left.sum() < 0.015 * rough.sum():
                break
            wide = cv2.dilate(rough.astype(np.uint8), _disk(0.04 * size)) | have
            best = None
            e = _extent(left)
            around = back(np.r_[e[:2] - 0.02 * size, e[2:] + 0.02 * size].reshape(2, 2) - 0.5).ravel()
            for count, frame in ((1, None), (2, None), (4, None), (1, around), (3, around)):
                for m, _score in ask(back(_spread(left, count) - 0.5), frame):
                    on = m > 0
                    if on.sum() < 20 or (on & (wide > 0)).sum() < 0.9 * on.sum():  # まわりまで含んでしまった
                        continue
                    gain = (on & (left > 0)).sum() / left.sum()
                    if gain > 0.25 and (best is None or gain > best[0]):
                        best = (gain, m)
            if best is None:
                break
            soft = np.maximum(soft, best[1])
        # 足した部分との境目の細いすき間をふさぐ。
        closed = cv2.morphologyEx((soft > 0).astype(np.uint8), cv2.MORPH_CLOSE, _disk(1))
        return np.where((closed > 0) & rough & (soft <= 0), 0.5, soft).astype(np.float32)

    def _cut(self, view: View, box: np.ndarray, hint: np.ndarray | None) -> Cut | None:
        side = view.image.shape[0]
        long = max(box[2] - box[0], box[3] - box[1])
        k = _SAM / (1.3 * long)
        corner = (box[:2] + box[2:]) / 2 - 0.65 * long
        image = cv2.warpAffine(view.image, np.array([[k, 0, -corner[0] * k], [0, k, -corner[1] * k]]), (_SAM, _SAM), flags=cv2.INTER_AREA if k < 1 else cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
        x = ((image / 255.0 - [0.485, 0.456, 0.406]) / [0.229, 0.224, 0.225]).transpose(2, 0, 1)[None].astype(np.float32)
        seen = dict(zip([o.name for o in self.encoder.get_outputs()], self.encoder.run(None, {"pixel_values": x})))

        def ask(points: np.ndarray, frame: np.ndarray | None = view.box, outside: np.ndarray = np.zeros((0, 2))) -> list[tuple[np.ndarray, float]]:
            n = max(len(points) + len(outside), 1)
            p, label = np.zeros((1, 1, n, 2), np.float32), np.full((1, 1, n), -1, np.int64)
            if len(points):
                p[0, 0] = (np.r_[points, outside] - corner) * k
                label[0, 0] = np.r_[np.ones(len(points)), np.zeros(len(outside))]
            b = ((frame.reshape(2, 2) - corner) * k).astype(np.float32).reshape(1, 1, 4) if frame is not None else np.zeros((1, 0, 4), np.float32)
            score, masks, _ = self.decoder.run(None, {"input_points": p, "input_labels": label, "input_boxes": b, **seen})
            return [(m.astype(np.float32), float(q)) for m, q in zip(masks[0, 0], score[0, 0])]

        n = _SAM // 4
        j = k * n / _SAM
        grid = np.array([[j, 0, -corner[0] * j], [0, j, -corner[1] * j]])
        target = np.clip((view.box - np.tile(corner, 2)) * j, 0, n)
        slack = 0.06 * np.array([-1, -1, 1, 1]) * (view.box[2:] - view.box[:2]).min()
        options = [o for f in (view.box, view.box + slack, box) for o in ask(np.zeros((0, 2)), f)]
        if hint is not None:
            inside = hint.copy()  # 物の内側の点は、四角の中からだけ選ぶ
            x0, y0, x1, y1 = np.clip(view.box, 0, side).astype(int)
            inside[:y0], inside[y1:], inside[:, :x0], inside[:, x1:] = 0, 0, 0, 0
            points, away = _spread(inside, 8), _around(hint, box)
            for few in (points, points[:4], points[:2], points[4:], points[::2], points[1::2]):
                options += ask(few) + ask(few, box) + ask(few, None, away)
            rough = cv2.warpAffine(hint, grid, (n, n)) > 0
            # 四角の外の手がかりには、コードなど別の物も入っている。まず四角の中だけで選び、外の分は後で足す。
            inner = np.zeros_like(rough)
            x0, y0, x1, y1 = np.clip(target + np.array([-1, -1, 1, 1]) * 0.03 * long * j, 0, n).astype(int)
            inner[y0:y1, x0:x1] = rough[y0:y1, x0:x1]

        def clean(soft: np.ndarray) -> np.ndarray | None:
            return _biggest(cv2.morphologyEx((soft > 0).astype(np.uint8), cv2.MORPH_OPEN, _disk(_THIN * long * j)))

        def fit(soft: np.ndarray) -> float:
            m = clean(soft)
            if m is None or m.sum() < 20:
                return 0.0
            m = m > 0
            edge = _box_iou(_extent(m), target)
            return edge if hint is None else 0.5 * (edge + _iou(m, inner))

        soft = max(options, key=lambda o: fit(o[0]) + 0.1 * o[1])[0]
        more = soft if hint is None else self._complete(soft, rough, ask, lambda q: (q + 0.5) / j + corner)

        def whole(soft: np.ndarray) -> np.ndarray | None:
            solid = clean(soft)
            if solid is None:
                return None
            soft = np.where(cv2.dilate(solid, _disk(1)) > 0, soft, np.minimum(soft, -1))
            soft = np.where((solid > 0) & (soft <= 0), 1, soft).astype(np.float32)  # ふさいだ小さい穴
            full = cv2.warpAffine(soft, cv2.invertAffineTransform(grid), (side, side), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_CONSTANT, borderValue=-10)
            return (full > 0).astype(np.uint8)

        small, large = whole(soft), whole(more)
        if small is None or large is None:
            return None
        others = []
        for o in sorted(options, key=lambda o: -fit(o[0]) - 0.1 * o[1]):
            if len(others) == _OTHERS or fit(o[0]) < 0.3:
                break
            m = whole(o[0])
            if m is not None and all(_iou(m, q) < 0.985 for q in (small, large, *others)):
                others.append(m)
        return Cut(fill(small), fill(large), fit(soft), [fill(m) for m in others])


def center_of(views: list[View], rs: list[np.ndarray], ts: list[np.ndarray], scenes: list[Scene]) -> tuple[np.ndarray, float]:
    """物のおおよその (中心, 半径)（世界座標）。どの写真の四角の真ん中からも近い点。"""
    a, b = np.zeros((3, 3)), np.zeros(3)
    for v, r, t in zip(views, rs, ts):
        d = r.T @ np.r_[v.normal((v.box[:2] + v.box[2:]) / 2), 1.0]
        m = np.eye(3) - np.outer(d, d) / (d @ d)
        a, b = a + m, b + m @ (-r.T @ t)
    c = np.linalg.solve(a, b)
    size = [np.linalg.norm(v.box[2:] - v.box[:2]) / v.focal * (r @ c + t)[2] for v, r, t in zip(views, rs, ts)]
    return c, 0.6 * float(np.quantile(size, 0.75))


def surface(s: Scene, mask: np.ndarray) -> np.ndarray:
    """切り抜きの中の、奥行きから求めた表面の点（この写真のカメラの座標）。縁は後ろの物と混ざるので除く。"""
    n = s.xyz.shape[0]
    small = cv2.resize(mask, (n, n), interpolation=cv2.INTER_AREA)
    inner = cv2.erode(small, _disk(1))
    return s.xyz[(inner if inner.sum() > 30 else small) > 0]


def depth_scales(views: list[View], rs: list[np.ndarray], ts: list[np.ndarray], scenes: list[Scene], masks: list[np.ndarray]) -> np.ndarray:
    """写真ごとの奥行きの縮尺。表面の点が、ほかの写真の切り抜きの中にいちばんよく収まるものを選ぶ。"""
    fields = []
    for m in masks:
        far = cv2.distanceTransform(1 - m, cv2.DIST_L2, 5)
        fields.append(np.minimum(far / np.ptp(_extent(m).reshape(2, 2), axis=0).max(), 0.3))
    rng, out = np.random.default_rng(0), []
    for i, (r, t, s, m) in enumerate(zip(rs, ts, scenes, masks)):
        q = surface(s, m)
        q = q[rng.permutation(len(q))[:1500]]

        def cost(k: float) -> float:
            xyz = (q * k - t) @ r
            return float(np.mean([_look(f, v, rj, tj, xyz, 0.3).mean() for j, (f, v, rj, tj) in enumerate(zip(fields, views, rs, ts)) if j != i]))

        ks = np.exp(np.linspace(np.log(0.3), np.log(4), 80))
        k = ks[int(np.argmin([cost(k) for k in ks]))]
        ks = k * np.linspace(0.96, 1.04, 17)
        c = np.array([cost(k) for k in ks])
        out.append(float(ks[c <= c.min() + 1e-4].mean()))
    return np.array(out)


def _look(values: np.ndarray, v: View, r: np.ndarray, t: np.ndarray, p: np.ndarray, outside: float = 0.0) -> np.ndarray:
    """点を写した所の values の値。"""
    side = values.shape[0]
    q = p @ r.T + t
    uv = (q[:, :2] / np.maximum(q[:, 2:], 1e-6) * v.focal + side / 2).clip(-1, side).astype(int)
    ok = (q[:, 2] > 0) & (uv >= 0).all(1) & (uv < side).all(1)
    out = np.full(len(p), outside)
    out[ok] = values[uv[ok, 1], uv[ok, 0]]
    return out


def agree(views: list[View], rs: list[np.ndarray], ts: list[np.ndarray], scenes: list[Scene], cuts: list[Cut]) -> list[np.ndarray]:
    """奥行きを見て足した部分を使うかどうかを、ほかの写真で決めた切り抜き。

    足した部分がほかの写真でも物の中に入るなら物の一部（しっぽ・軸）、外れるなら別の物（コード・ひも）。
    """
    likely = []  # 切り抜きの中は 1、LLM の四角の中は 0.4（ほかの写真でも同じ部分が欠けていることがあるため）
    for v, c in zip(views, cuts):
        long = np.ptp(_extent(c.mask).reshape(2, 2), axis=0).max()
        a = np.zeros(c.mask.shape, np.float32)
        x0, y0, x1, y1 = np.clip(v.box, 0, a.shape[0]).astype(int)
        a[y0:y1, x0:x1] = 0.4
        likely.append(np.maximum(a, cv2.dilate(c.mask, _disk(0.03 * long))))
    ks = depth_scales(views, rs, ts, scenes, [c.mask for c in cuts])
    out = []
    for i, (r, t, s, c) in enumerate(zip(rs, ts, scenes, cuts)):
        side, n = c.mask.shape[0], s.xyz.shape[0]
        mask = c.mask.copy()
        count, label = cv2.connectedComponents(c.more & (1 - c.mask))
        for k in range(1, count):
            part = label == k
            q = s.xyz[cv2.erode(cv2.resize(part.astype(np.uint8), (n, n), interpolation=cv2.INTER_AREA), _disk(1)) > 0]
            if part.sum() < 0.003 * mask.sum() or len(q) < 10:  # 縁の細かい違い
                continue
            xyz = (q * ks[i] - t) @ r
            votes = [_look(m, v, rj, tj, xyz).mean() for j, (m, v, rj, tj) in enumerate(zip(likely, views, rs, ts)) if j != i]
            if np.mean(votes) > 0.55:
                mask |= part.astype(np.uint8)
        out.append(fill(cv2.morphologyEx(mask, cv2.MORPH_CLOSE, _disk(3)) & (c.more | mask)))
    return out


def fill(m: np.ndarray) -> np.ndarray:
    """針で突いたような小さい穴をふさぐ。残すと、立体に細い穴が開き、輪郭のずれも実際より大きく出る。"""
    n, label, stats, _ = cv2.connectedComponentsWithStats(1 - m)
    small = stats[:, cv2.CC_STAT_AREA] < _PINHOLE * m.sum()
    small[0] = False  # 0 は物そのもの
    return (m | small[label]).astype(np.uint8)


def behind(m: np.ndarray, scene: Scene) -> list[tuple[np.ndarray, float]]:
    """切り抜きの中の穴ごとの (画素, 縁の面を延ばした所より、どれだけ奥が写っているか（物の大きさに対する比）)。"""
    n = scene.xyz.shape[0]
    far = 1 / cv2.resize(scene.xyz[..., 2].astype(np.float32), m.shape[::-1], interpolation=cv2.INTER_LINEAR)
    count, label, stats, _ = cv2.connectedComponentsWithStats(1 - m)
    edge = {*label[0], *label[-1], *label[:, 0], *label[:, -1]}  # 写真の端につながる所は、穴ではなく背景
    pixel, out = m.shape[0] / n, []
    for i in range(1, count):
        hole = (label == i).astype(np.uint8)
        if i in edge or not (hole & (1 - m)).any():
            continue
        rim = (cv2.dilate(hole, _disk(5 * pixel)) & (1 - cv2.dilate(hole, _disk(1.5 * pixel))) & m) > 0
        ys, xs = np.nonzero(rim)
        if len(xs) < 20:
            continue
        # 平らな面なら、奥行きの逆数は画素の位置の 1 次式になる
        c, *_ = np.linalg.lstsq(np.c_[xs, ys, np.ones(len(xs))], far[rim], rcond=None)
        deep = cv2.distanceTransform(hole, cv2.DIST_L2, 5)
        ys, xs = np.nonzero(deep > 0.4 * deep.max())  # 縁の近くは、縁の奥行きと混ざっている
        flat = np.c_[xs, ys, np.ones(len(xs))] @ c
        out.append((hole, float(np.median(1 / far[ys, xs] - 1 / flat)) / scene.size))
    return out


def close_false_holes(m: np.ndarray, scene: Scene) -> np.ndarray:
    """色の違う模様を「物ではない」と誤って開いた穴をふさぐ。残すと、立体に実物には無い穴が貫通する。

    本当の穴なら、向こうの机や背景が縁より奥に写る。
    """
    m = m.copy()
    for hole, gap in behind(m, scene):
        if gap < _BEHIND:
            m |= hole
    return m


def _disk(r: float) -> np.ndarray:
    d = 2 * max(1, round(r)) + 1
    return cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (d, d))


def _biggest(mask: np.ndarray) -> np.ndarray | None:
    """いちばん大きいかたまり（穴は、小さいものだけふさぐ）。"""
    n, label, stats, _ = cv2.connectedComponentsWithStats(mask)
    if n < 2:
        return None
    area = stats[1:, cv2.CC_STAT_AREA]
    m = (label == 1 + int(area.argmax())).astype(np.uint8)
    n, label, stats, _ = cv2.connectedComponentsWithStats(1 - m)
    for i in range(1, n):
        if stats[i, cv2.CC_STAT_AREA] < 0.002 * m.sum():
            m[label == i] = 1
    return m
