"""写真（または動画）から、物の形の色付きメッシュ（STL）を作る。

LLM に聞くのは「この物を囲む四角」だけ。カメラの位置・切り抜き・形は、CPU で動く画像用の小型モデルと計算で求める。
作ったモデルは写真と比べ、結果を <モデル>_check.json にも残す（3D ビューアが利用者に見せる）。
CAD は作らない（箱形でない物の CAD は create_shape_cad.py が、このファイルの処理を使って作る）。

    python create_from_images.py 1.jpg 2.jpg 3.jpg ... --object "red carp figurine" --long-mm 80 --output C:/work/carp.stl
    python create_from_images.py C:/work/carp.stl --long-mm 75 --output C:/work/carp_75.stl      大きさだけを変える
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import shutil
import sys
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image

_MEASURE = Path(__file__).resolve().parents[2] / "image-measure" / "scripts"
sys.path.append(str(_MEASURE))  # 画像の読み込み・LLM への質問は image-measure と同じものを使う

import _choice  # noqa: E402
import _output  # noqa: E402

AT_LEAST = 4  # 写真の枚数の下限。3 枚以下では裏側がほとんど分からない
AT_MOST = 10
# 輪郭のずれの上限（写っている物の大きさに対する %）。実物の写真で、形の正しいモデルは平均 0.3〜1.1、見て分かるほど崩れたモデルは 1.5 だった。
MEAN_LIMIT = 1.0
IMAGE_LIMIT = 3.0  # いちばんずれた画像
# 輪郭が一か所だけまとまって食い違う所の太さ（同じく %）。正しいモデルでも、切り抜きに残ったひもやプラグの所で 9 くらいになるので、知らせるだけの値と、不合格にする値を分ける。
PART_TELL, PART_LIMIT = 5.0, 15.0
_BROKEN = 0.15  # CAD にして体積がこれより変わったら、面が裏返るなどして壊れている（正しい CAD は 0.07 以下、壊れた CAD は 1 以上だった）
MIN_PIXELS = 200  # 物の写っている大きさ（長辺）の下限。予測に使う画像は小さいので、寸法を測るとき（300）より小さくてよい
TRIANGLES = 80000
SIDES = {"long_mm": 0, "short_mm": 1, "height_mm": 2}
CAD_ROUTES = (
    "Choose by the shape of the object. "
    "(1) One block with flat faces, like a box or a wedge, also with rounded edges, a window, a recess or a cable: measure_box.py of image-measure, then create_cad.py. "
    "(2) Anything else: create_shape_cad.py"
)
_UNKNOWN_LONG = 100.0  # 大きさが分からないときの、長い辺の仮の長さ


def _say(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


def check_models() -> None:
    import _cutout
    import _predict

    missing = [str(folder / f) for folder, files in ((_predict.MODEL, _predict.FILES), (_cutout.MODEL, _cutout.FILES)) for f in files if not (folder / f).is_file()]
    if missing:
        raise ValueError(
            "the vision models that this skill needs are not installed. Tell the user that an administrator must run "
            f"`python tools/download_vision_models.py` once in the Locohane folder (about 310 MB). Do not try another way. Missing: {missing[0]}"
        )


def told_by_user(sizes: dict[str, float]) -> list[str]:
    """利用者が書いていない寸法への警告（小さいモデルは、写真を見て決めた寸法を渡すことがある）。"""
    raw = os.environ.get("AGENT_USER_NUMBERS")
    if raw is None:
        return []
    said = [float(n) * k for n in raw.split() for k in (1, 10, 1000)]  # mm・cm・m
    return [f"--{k.replace('_', '-')} {v:g}" for k, v in sizes.items() if not any(math.isclose(v, n, rel_tol=1e-3) for n in said)]


def scale_for(size: np.ndarray, wanted: dict[str, float]) -> tuple[float, list[str]]:
    """(倍率, 警告)。寸法が 2 つ以上あるときは平均し、大きく食い違えば警告する。"""
    ks = {k: v / float(size[SIDES[k]]) for k, v in wanted.items()}
    k = float(np.exp(np.mean(np.log(list(ks.values())))))
    if max(ks.values()) / min(ks.values()) > 1.08:
        made = ", ".join(f"{n.replace('_mm', '')} {size[SIDES[n]] * k:.1f} mm instead of {v:g}" for n, v in wanted.items())
        return k, [f"the given sizes do not fit the shape in the images: the model has {made}. Check with the user which size belongs to which side"]
    return k, []


def _ask_boxes(images: dict[int, Image.Image], prompt: str, frames: dict[int, list[int]], pixels: int, work: Path) -> dict[int, list[float]]:
    """画像の frames の範囲だけを見せて四角を聞き、画素で返す。"""
    import _common

    jobs = []
    for i, f in frames.items():
        im = images[i].crop(f)
        k = pixels / max(im.size)
        im = im.resize((max(1, round(im.width * k)), max(1, round(im.height * k))), Image.LANCZOS)
        im.save(work / f"ask_{i}.jpg", quality=92)
        jobs.append({"image": str(work / f"ask_{i}.jpg"), "prompt": prompt})
    out = {}
    for (i, f), a in zip(frames.items(), _common.ask(jobs, work)):
        b = (a or {}).get("box") or (a or {}).get("bbox_2d")  # 頼んだ形でなく、モデルが覚えている形で答えることがある
        p, q = (_common.to_pixels(b[:2], f), _common.to_pixels(b[2:], f)) if isinstance(b, list) and len(b) == 4 else (None, None)
        if p and q and q[0] - p[0] > 0.02 * (f[2] - f[0]) and q[1] - p[1] > 0.02 * (f[3] - f[1]):
            out[i] = [*p, *q]
    return out


_AGREED = 0.8  # 2 つの四角の重なりがこれより大きければ、同じ範囲を答えたとみなす


def boxes_of(images: dict[int, Image.Image], obj: str, tmp: Path, again: bool) -> dict[int, list[list[float]]]:
    """写真ごとの、物を囲む四角の候補（画素）。確からしいものが先。

    物の説明（obj）は小さいモデルが書くので、「オレンジの板」のように一部しか言っていないことがある。そのまま探させると、
    ほかの色の部分を除いたり、見つからないと答えたりする。一方、撮った物の全体を聞くと、コードなどまで広めに答えやすい。
    両方で聞き、合っていれば説明どおりの答えを、食い違えば全体の答えも候補にする。拡大して聞くと、先の細い所まで正しくなるが、
    たまに別の物まで入れる。どれを使うかは切り抜くときに計算で決める。答えは保存し、同じ写真では聞き直さない。
    """

    def saved(kind: str, i: int) -> Path:
        im = images[i]
        return tmp / (f"mesh_{kind}_" + hashlib.sha1(f"{obj}|{im.size}|".encode() + im.resize((64, 64)).tobytes()).hexdigest()[:16] + ".json")

    def collect(kind: str, prompt: str, frame) -> dict[int, list[float]]:
        got = {}
        for i in images if not again else ():
            try:
                got[i] = json.loads(saved(kind, i).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                pass
        for n in range(4):  # 答えられなかった写真は、見せる範囲や大きさを少し変えて聞き直す
            left = {i: f for i in images if i not in got and (f := frame(i, n))}
            if not left:
                break
            for i, b in _ask_boxes(images, prompt, left, (768 if kind == "zoom" else 1152) + 96 * n, work).items():
                got[i] = b
                saved(kind, i).write_text(json.dumps(b), encoding="utf-8")
        return got

    def around(i: int, n: int) -> list[int] | None:
        have = np.array([a[i] for a in ((named,) if i in agreed else (whole, named)) if i in a])
        if not len(have):
            return None
        b = np.r_[have[:, :2].min(0), have[:, 2:].max(0)]
        mid, half = (b[:2] + b[2:]) / 2, max(b[2:] - b[:2]) * (1.0 + 0.2 * n)
        return [*np.maximum(mid - half, 0).astype(int).tolist(), *np.minimum(mid + half, images[i].size).astype(int).tolist()]

    # 「どこまでが物か」を言い切ると、小さいモデルでも、しっぽを切らず、コードやひもを入れずに答えられる。
    ending = (
        "from end to end{}. A cable, a plug or a string attached to it is not part of it: leave it outside the box. "
        'Output [x1, y1, x2, y2] in coordinates normalized to 0-1000. Output only JSON like {{"box": [100, 200, 300, 400]}}.'
    )
    all_of_it = (
        "One object was photographed, and this is one of the photos. A short description, which may be wrong in details or name only a part of it: "
        f"{obj}. Give the bounding box of the whole object " + ending.format(", with all its parts and colors")
    )
    as_named = f"Find this object in the image: {obj}. Give the bounding box of the {obj} itself, " + ending.format("")
    work = Path(tempfile.mkdtemp(prefix="run_", dir=tmp))
    try:
        whole = collect("whole", all_of_it, lambda i, n: [0, 0, *images[i].size])
        named = collect("box", as_named, lambda i, n: [0, 0, *images[i].size] if n < 1 or i not in whole else None)
        # 説明どおりの答えが、全体の答えの中の一部だけになる写真が何枚もあれば、説明が物の一部しか言っていない
        part = sum(i not in named or (_within(named[i], whole[i]) > 0.9 and _overlap(named[i], whole[i]) < 0.75) for i in whole)
        agreed = {i for i in whole if i in named and _overlap(whole[i], named[i]) > (_AGREED if part < 2 else 0.95)}
        close = collect("zoom", as_named, lambda i, n: around(i, n) if i in agreed else None)
        close = {i: b for i, b in close.items() if i in agreed}
        close |= {i: b for i, b in collect("near", all_of_it, lambda i, n: around(i, n) if i not in agreed else None).items() if i not in agreed}
    finally:
        shutil.rmtree(work, ignore_errors=True)
    out = {}
    for i in images:
        if i in agreed:
            out[i] = [a[i] for a in (close, named) if i in a]
            continue
        have = [a[i] for a in (close, whole, named) if i in a]
        if have:
            out[i] = sorted(have, key=lambda b: -sum(_overlap(b, o) for o in have))
    return out


def _shared(a: list[float], b: list[float]) -> tuple[float, float, float]:
    """2 つの四角の (重なり, a, b) の面積。"""
    a, b = np.asarray(a, float), np.asarray(b, float)
    return tuple(float(np.maximum(d, 0).prod()) for d in (np.minimum(a[2:], b[2:]) - np.maximum(a[:2], b[:2]), a[2:] - a[:2], b[2:] - b[:2]))


def _overlap(a: list[float], b: list[float]) -> float:
    both, one, two = _shared(a, b)
    return both / max(one + two - both, 1e-9)


def _within(a: list[float], b: list[float]) -> float:
    """a のうち、b の中にある割合。"""
    both, one, _ = _shared(a, b)
    return both / max(one, 1e-9)


def is_box(images: dict[int, Image.Image], boxes: dict[int, list[list[float]]], obj: str, tmp: Path) -> bool:
    """箱・くさび形か（写真 3 枚の多数決）。箱形の物は、測った寸法から作る方がずっと正確なので、写真の形から CAD にさせない。"""
    import _common

    schema = {"type": "object", "properties": {"shape": {"type": "string", "enum": ["box", "other"]}}, "required": ["shape"]}
    prompt = (
        f"Look at the main body of the {obj}. Ignore cables, plugs, buttons, logos, windows, recesses and rounded edges. "
        'Answer "box" if the whole body is one single block with flat faces, like a box or a wedge (charger, card reader, book, package). '
        'Answer "other" if it is round, curved, a figure, or has several parts of different shapes (bottle, shoe, mug, hand tool, bracket). '
        'Output only JSON like {"shape": "other"}.'
    )
    ids = sorted(boxes)
    ids = [ids[int(k)] for k in np.linspace(0, len(ids) - 1, min(3, len(ids))).round()]
    work = Path(tempfile.mkdtemp(prefix="run_", dir=tmp))
    try:
        jobs = []
        for i in ids:
            b = np.array(boxes[i][0])
            edge = 0.12 * max(b[2:] - b[:2])
            im = images[i].crop([*np.maximum(b[:2] - edge, 0).astype(int).tolist(), *np.minimum(b[2:] + edge, images[i].size).astype(int).tolist()])
            im.thumbnail((768, 768), Image.LANCZOS)
            im.save(work / f"shape_{i}.jpg", quality=92)
            jobs.append({"image": str(work / f"shape_{i}.jpg"), "prompt": prompt, "schema": schema})
        said = [(a or {}).get("shape") for a in _common.ask(jobs, work)]
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return said.count("box") > len(ids) / 2


def measured_poorly(path: str | None) -> bool:
    """箱形でも写真の形から作ってよいか。測ってみて、合わなかったときだけ。"""
    import _common

    if not path:
        return False
    try:
        m = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ValueError(f"--after-measuring cannot be read: {path} ({e})") from e
    if not isinstance(m, dict) or m.get("seal") != _common.seal(m):
        raise ValueError("--after-measuring must be the JSON file as measure_box.py wrote it")
    if m.get("match") == "good":
        raise ValueError("the measurement is good: run create_cad.py on this JSON file instead")
    return True


def write_check(model: Path, result: dict) -> None:
    model.with_name(model.stem + "_check.json").write_text(
        json.dumps({"model_sha256": hashlib.sha256(model.read_bytes()).hexdigest(), **result}, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def rescale(source: Path, wanted: dict[str, float], out: Path) -> dict:
    """作ってあるモデルの大きさだけを変える。"""
    if not wanted:
        raise ValueError("give the real size: --long-mm, --short-mm or --height-mm")
    if not source.is_file():
        raise ValueError(f"file not found: {source}")
    if source.suffix.lower() != out.suffix.lower():
        raise ValueError(f"--output must end with {source.suffix.lower()}, the same as the given file. To make the other kind, give the photos again")
    solid = None
    if out.suffix.lower() == ".stl":
        tri, color = _output.read_stl(source)
        size = np.ptp(tri.reshape(-1, 3), 0)
    else:
        import cadquery as cq

        solid = cq.importers.importStep(str(source)).val()
        b = solid.BoundingBox()
        size = np.array([b.xlen, b.ylen, b.zlen])
    k, warnings = scale_for(size, wanted)
    old = source.with_name(source.stem + "_check.json")
    check = None
    try:
        r = json.loads(old.read_text(encoding="utf-8"))
        if r.pop("model_sha256", None) == hashlib.sha256(source.read_bytes()).hexdigest():
            check = r  # 形は変わらないので、写真と比べた結果もそのまま使える
    except (OSError, ValueError):
        pass
    if solid is not None:
        cq.exporters.export(cq.Workplane(obj=solid.scale(k)), str(out))
    else:
        v = (tri * k).reshape(-1, 3)
        five = np.stack([color >> 10 & 31, color >> 5 & 31, color & 31], 1) / 31 * 255
        _output.write_stl(out, v, np.arange(len(v)).reshape(-1, 3), five)
    if check:
        write_check(out, check)
    return {"output_path": str(out), "size_mm": sizes(size * k), "scale": "from the size given", **({"image_check": check} if check else {}), **({"warnings": warnings} if warnings else {})}


def sizes(size: np.ndarray) -> dict[str, float]:
    return dict(zip(("long", "short", "height"), size.round(1).tolist()))


def off_limits(gaps: list[float]) -> bool:
    return np.mean(gaps) > MEAN_LIMIT or max(gaps) > IMAGE_LIMIT


def make_cad(rig, v: np.ndarray, t: np.ndarray, place: np.ndarray, k: float, out: Path) -> tuple[np.ndarray, list[float], list[np.ndarray], np.ndarray, str]:
    """CAD にして書き出す（v は仕上がりの座標）。(大きさ, 輪郭のずれ, 比べた絵, 一か所の食い違いの太さ, 作り方)。

    丸い物は回転体にする。回転体にならないか、写真に合わなければ、面パッチを張り合わせる。
    """
    import cadquery as cq

    import _as_cad
    import _patches
    import _solid

    size = float(np.ptp(v, 0).max())

    def look(solid):
        """写真と比べる。面が壊れていれば None。"""
        if solid is None or not solid.isValid() or solid.Volume() <= 0:
            return None
        p, faces = _as_cad.triangles(solid, size)
        if abs(_solid.volume(p, faces) / _solid.volume(v, t) - 1) > _BROKEN:  # 外から見た輪郭は合っていても、面が壊れていることがある
            return None
        seen = (p / k - place[:, 3]) @ place[:, :3]
        gaps, pictures = _output.compare(rig, seen, faces, np.full((len(faces), 3), (150.0, 160.0, 175.0)))
        return np.ptp(p, 0), gaps, pictures, _solid.off_by(rig, seen, faces)

    solid = _as_cad.by_turning(rig, v, t, place, k)
    got, how = look(solid), "one outline turned around an axis"
    if got is None or off_limits(got[1]) or max(got[3]) > PART_LIMIT:
        why = "the faces are broken"
        try:
            solid, count = _patches.solid(v, t)
            got, how = look(solid), f"{count} smooth faces, divided where the curvature changes"
        except (ValueError, RuntimeError, IndexError, StopIteration, np.linalg.LinAlgError) as e:  # 形が複雑すぎて、面に分けられないとき
            got, why = None, str(e)
        if got is None:
            raise ValueError(f"nothing was made: this shape could not be made into CAD ({why}). Tell the user, and offer a mesh (create_from_images.py)")
    cq.exporters.export(cq.Workplane(obj=solid), str(out))
    return *got, how


def make_flat(rig, photos: dict[int, np.ndarray], wanted: dict[str, float], count: int):
    """平らな面と、それに垂直な壁でできた物を、押し出し立体で作る。(CAD の立体, 頂点, 三角形, place, 倍率, 注意) か、そうでない形なら None。

    rig のカメラと切り抜きは、より正確なものに書き換え、合わなかった写真を外す。
    """
    import cv2

    import _extrude
    import _fine
    import _prisms

    looks = _fine.looks(rig, photos)
    if (got := _prisms.build(looks, rig.center, rig.radius, rig.floor)) is None:
        return None
    prisms, fits = got
    ends = np.vstack([np.c_[q, np.full(len(q), z)] @ p.frame.T for p in prisms for q in p.loops for z in (p.low, p.high)])
    straight, place = _output.lay_straight(ends, rig)
    size = np.ptp(straight, 0)
    k, more = scale_for(size, wanted) if wanted else (_UNKNOWN_LONG / float(size[0]), [])
    long = float(size.max()) * k
    try:
        solid = _extrude.solid([_extrude.moved(p, place, k) for p in prisms], long)
        if not solid.isValid():
            return None
        v, t = _extrude.mesh(solid, long, count)
    except (ValueError, RuntimeError, IndexError, np.linalg.LinAlgError):
        return None
    if not _output.closed(t):
        return None
    side = rig.masks[0].shape[0]
    rig.dropped |= {w.number: "its outline does not agree with the other images" for w, ok in zip(looks, fits) if not ok}
    rig.masks = [(cv2.resize(w.mask.astype(np.float32), (side, side), interpolation=cv2.INTER_AREA) > 0.5).astype(np.uint8) for w in looks]
    rig.r, rig.t = [w.r for w in looks], [w.t for w in looks]
    rig.misfit = np.asarray(rig.misfit)[fits]
    for name in ("views", "r", "t", "masks", "depths"):
        setattr(rig, name, [x for x, ok in zip(getattr(rig, name), fits) if ok])
    return solid, v, t, place, k, more


def run(args: argparse.Namespace, cad: bool = False) -> dict:
    """cad は create_shape_cad.py から呼ばれたとき（STEP を作る）。"""
    out = Path(args.output).resolve()
    step = out.suffix.lower() in (".step", ".stp")
    resize = len(args.images) == 1 and args.images[0].lower().endswith((".stl", ".step", ".stp"))
    if step and not cad and not resize:
        raise ValueError(f"nothing was made: this script makes only meshes (.stl), not CAD. {CAD_ROUTES}")
    if not step and (cad or out.suffix.lower() != ".stl"):
        raise ValueError("--output must end with " + (".step" if cad else ".stl"))
    out.parent.mkdir(parents=True, exist_ok=True)
    probe = out.with_name(out.stem + ".part")  # 書けない場所なら、何分も計算する前に止める
    probe.write_bytes(b"")
    probe.unlink()
    wanted = {k: v for k in SIDES if (v := getattr(args, k)) is not None}
    if any(not v > 0 for v in wanted.values()):
        raise ValueError("the sizes must be larger than 0")
    unknown = told_by_user(wanted)
    warnings = [f"the user never wrote {', '.join(unknown)}. If you estimated it, run again without it, or tell the user that it is your estimate"] if unknown else []

    import _common

    if resize:
        result = rescale(Path(args.images[0]), wanted, out)
        warnings += result.pop("warnings", [])
        return _common.finish(result | ({"warnings": warnings} if warnings else {}), [out])
    if not args.object:
        raise ValueError('--object is needed: what the object is, in a few English words, for example --object "red carp figurine"')
    _choice.require("cad" if cad else "mesh")
    measured = cad and measured_poorly(args.after_measuring)
    check_models()
    import _fit
    import _solid

    images, focal, paths = _common.load_images(args.images, AT_LEAST, out)
    unused: dict[int, str] = {}
    if len(images) > AT_MOST:
        keep = {list(images)[int(k)] for k in np.linspace(0, len(images) - 1, AT_MOST).round()}
        unused |= {i: f"only {AT_MOST} images are used at a time" for i in images if i not in keep}
        images = {i: im for i, im in images.items() if i in keep}
    _say("asking the LLM where the object is")
    boxes = boxes_of(images, args.object, _common.tmp_dir(), args.ask_again)
    unused |= {i: "the object was not found" for i in images if i not in boxes}
    span = {i: max(b[0][2] - b[0][0], b[0][3] - b[0][1]) for i, b in boxes.items()}
    poor = {i: f"the object is only {n:.0f} pixels large (at least {MIN_PIXELS} are needed)" for i, n in span.items() if n < MIN_PIXELS}
    unused |= poor
    ids = [i for i in images if i in boxes and i not in poor]
    if len(ids) < 3:
        raise ValueError(f"only {len(ids)} usable images: {json.dumps({f'image {i}': w for i, w in unused.items()})}. {_common.RETAKE}")
    if cad and not measured and is_box({i: images[i] for i in ids}, {i: boxes[i] for i in ids}, args.object, _common.tmp_dir()):
        raise ValueError(
            "nothing was made: the object is box-shaped, and a CAD model made from measured dimensions is much better. Read \"CAD of a box\" in SKILL.md: "
            "run measure_box.py of image-measure, then create_cad.py. Only if the match of measure_box.py is poor, "
            "run this script again with --after-measuring and the JSON file it wrote"
        )
    known = [f for f in focal.values() if f]
    middle = float(np.median(known)) if known else _common.FOCAL
    rig = _fit.locate(
        {i: np.asarray(images[i]) for i in ids},
        {i: (focal[i] or middle) * max(images[i].size) for i in ids},
        {i: np.array(boxes[i], float).reshape(-1, 4) for i in ids},
        _say,
        not known,
    )
    _say("making the shape")
    flat = make_flat(rig, {i: np.asarray(images[i]) for i in ids}, wanted, args.triangles)
    unused |= rig.dropped
    if flat is not None:
        solid, straight, t, place, k, more = flat
        warnings += more
        v = (straight / k - place[:, 3]) @ place[:, :3]
        size = np.ptp(straight, 0)
        how = "flat faces and walls at right angles to them, taken directly from the outlines"
    else:
        v, t = _solid.build(rig)
        v, t = _output.simplify(v, t, args.triangles)
        straight, place = _output.lay_straight(v, rig)
        size = np.ptp(straight, 0)
        if wanted:
            k, more = scale_for(size, wanted)
            warnings += more
        else:
            k = _UNKNOWN_LONG / float(size[0])
        straight = straight * k
        size = size * k
    color, blind = _output.paint(rig, v, t)
    if cad and flat is not None:
        import cadquery as cq

        gaps, pictures = _output.compare(rig, v, t, np.full((len(t), 3), (150.0, 160.0, 175.0)))
        parts = _solid.off_by(rig, v, t)
        cq.exporters.export(cq.Workplane(obj=solid), str(out))
    elif cad:
        _say("turning it into CAD")
        size, gaps, pictures, parts, how = make_cad(rig, straight, t, place, k, out)
    else:
        gaps, pictures = _output.compare(rig, v, t, color)
        parts = _solid.off_by(rig, v, t)
        _output.write_stl(out, straight, t, color)

    picture = out.with_name(out.stem + "_check.png")
    rows = [np.hstack(pictures[i : i + 2] + [np.full_like(pictures[0], 245)] * (2 - len(pictures[i : i + 2]))) for i in range(0, len(pictures), 2)]
    Image.fromarray(np.vstack(rows)).save(picture)
    reasons = []
    if off_limits(gaps):
        reasons.append("the outline of the model is off the outline of the object in the images")
    if max(parts) > PART_LIMIT:
        reasons.append("a large part of the object is missing in the model, or the model has a part that the object does not have")
    if len(ids) - len(rig.dropped) < 0.6 * (len(images) or 1):
        reasons.append("too many of the images could not be used")
    not_compared = [
        "rounded edges of the flat faces, engraved or raised patterns, and recesses that do not go through: they are not in the model"
        if flat is not None
        else "dents and small details inside the outline (their depth is an estimate)"
        if rig.dents
        else "dents: they were left out, because their depth could not be estimated reliably (common with black or shiny objects)"
    ]
    differs = [f"image {w.number}: the outlines differ at one place by {p:.0f} % of the size of the object" for w, p in zip(rig.views, parts) if p > PART_TELL]
    if blind > 0.03:
        not_compared.append(f"{blind * 100:.0f} % of the surface is not visible in any image (its shape is a guess; this includes the bottom)")
    if side := _output.unseen_side(rig):
        not_compared.append(side)
    not_compared += [f"image {i}: not used, because {why}" for i, why in sorted(unused.items())]
    check = {
        "result": "fail" if reasons else "pass",
        **({"reason": "; ".join(reasons), "next_step": f"Tell the user that the check failed and why. {_common.RETAKE}"} if reasons else {}),
        "compared": [f"outer outline, in images {', '.join(str(w.number) for w in rig.views)}"],
        **({"differs": differs} if differs else {}),
        "not_compared": not_compared,
        "gap_percent": round(float(np.mean(gaps)), 2),
        "limit_percent": MEAN_LIMIT,
        "output_path": str(picture),
    }
    write_check(out, check)
    result = {
        "output_path": str(out),
        "size_mm": sizes(size),
        "scale": "from the size given" if wanted else "UNKNOWN: the shape is right but the size is not (the long side was set to 100 mm). Ask the user for one real length, then run the same script on output_path with it",
        **({"made_by": how, "closed_solid": True} if cad else {"triangles": len(t), "closed_solid": _output.closed(t)}),
        "image_check": check,
        "next": "Checking is already done: do not verify the model again. Show output_path with show_cad_viewer (file_path)",
        "tell_user": "Say that this is an approximate shape made from photos, give size_mm, and list everything in not_compared",
    }
    if warnings:
        result["warnings"] = warnings
    return _common.finish(result, [out, picture])


def parser(about: str | None = __doc__) -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=about, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("images", nargs="+", help="4 or more photos from different directions, or a video that moves around the object. Or one file made by this script, to change its size")
    ap.add_argument("--object", help="what the object is, in a few English words")
    ap.add_argument("--long-mm", type=float, help="real length of the longer side, seen from above")
    ap.add_argument("--short-mm", type=float, help="real length of the shorter side, seen from above")
    ap.add_argument("--height-mm", type=float, help="real height above the desk")
    ap.add_argument("--output", required=True, help="absolute path of the model to write")
    ap.add_argument("--triangles", type=int, default=TRIANGLES, help=f"number of triangles (default {TRIANGLES})")
    ap.add_argument("--ask-again", action="store_true", help="ignore the saved answers and ask the LLM again")
    return ap


if __name__ == "__main__":
    sys.exit(__import__("_common").main(run, parser()))
