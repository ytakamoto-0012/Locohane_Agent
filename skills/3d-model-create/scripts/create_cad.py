"""寸法の JSON から CAD モデル（STEP）を作る。寸法の出どころは問わない（image-measure・図面・ユーザーの指定など）。

画像から測った寸法のときは、続けて image-model-check で画像と比べる（--model-only なら作るだけ）。照合を別の手順に
しておくと、小さいモデルが飛ばすことがあるため。
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import math
import os
import sys
import traceback
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parent))

import _choice  # noqa: E402

FACES = ("top", "bottom", "front", "rear", "left", "right")
_KEYS = {
    "box": ({"width", "depth"}, {"height", "height_rear", "height_front", "base"}),
    "cylinder": ({"diameter", "height"}, set()),
}


def _register(path: Path) -> dict[str, str]:
    src = os.environ.get("AGENT_SRC_DIR")
    if not src:
        return {}
    if src not in sys.path:
        sys.path.insert(0, src)
    try:
        import path_memory
    except ImportError:
        return {}
    thread_id, pm_dir, max_entries = path_memory.env_params()
    idx = path_memory.register(thread_id, str(path), pm_dir, max_entries, description="3d-model-create")
    return {} if idx is None else {f"@{idx}": str(path)}


def _known(d: dict, keys: set[str], where: str) -> None:
    """書き間違えたキーを黙って無視すると、違う形が正しい結果として返ってしまうので止める。"""
    if unknown := set(d) - keys:
        raise ValueError(f"{where}: unknown keys {sorted(unknown)}. Allowed: {sorted(keys)}")


def _size(d: dict, key: str, where: str, default: float | None = None) -> float:
    v = d.get(key, default)
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 < v < 1e6:
        raise ValueError(f"{where}: {key} must be a number greater than 0, got {v!r}")
    return float(v)


def _pos(d: dict, key: str, where: str) -> float:
    v = d.get(key, 0)
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise ValueError(f"{where}: {key} must be a number, got {v!r}")
    return float(v)


SOURCES = ("user", "drawing", "measurement")


def check_source(spec: dict) -> None:
    """手書きの寸法の出どころを確かめる。

    小さいモデルは、手順書に「先に測る」とあっても、画像を見て推測した寸法をそのまま書くことがある。
    """
    if spec.get("source") not in SOURCES:
        raise ValueError(
            'the dimensions file has no "source". Where do the sizes come from? '
            "If they were estimated by looking at images, they are wrong: do not use them. Run measure_box.py of the skill image-measure on the images, "
            "and give its JSON file to create_cad.py as is. "
            'Only if the user told you the sizes, add "source": "user" to the file; if they are written in a drawing, "source": "drawing"'
        )


_IMAGES = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".heic", ".mp4", ".mov", ".avi", ".mkv", ".webm", ".m4v"}
_MEASURE_FIRST = (
    "Do not guess sizes by looking at images, and do not change \"source\" to get past this check: "
    "run measure_box.py of the skill image-measure on the images, and give its JSON file to create_cad.py as is"
)


def _chat_images() -> bool:
    """利用者がこの会話に画像・動画を添付しているか（Locohane の外では分からないので False）。"""
    base, name = os.environ.get("AGENT_DEFAULT_WORKDIR"), os.environ.get("AGENT_EXEC_TMP_NAME")
    return bool(base and name) and any(p.suffix.lower() in _IMAGES for p in (Path(base) / f"_tmp_{name}" / "uploads").glob("*/*"))


def _sealed(m: dict) -> bool:
    """measure_box.py が書いたままの JSON か（image-measure の _common.seal と同じ計算）。"""
    return m.get("seal") == hashlib.sha256(("image-measure:" + json.dumps({k: v for k, v in m.items() if k != "seal"}, sort_keys=True)).encode()).hexdigest()


def load_measured(path: str) -> dict:
    """測定結果を読む。手で書いた JSON・ほかの会話の画像の測定・画像に合っていない測定は使わせない。"""
    try:
        m = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        if not isinstance(m["dimensions"], dict):
            raise TypeError
    except (KeyError, TypeError, OSError, ValueError):
        raise ValueError(f'"source": "measurement" needs "measured_from", the path of the JSON file made by measure_box.py. {_MEASURE_FIRST}') from None
    if m.get("match") != "good":
        raise ValueError(
            "the measurement does not match the images well (match is not good), so no model was made. "
            + str(m.get("next_step") or "Measure again first. If it stays poor, tell the user, and ask for better images")
        )
    if name := os.environ.get("AGENT_EXEC_TMP_NAME"):
        give_up = "If it cannot be measured, tell the user so and ask for better images. Do not get around this check: a model with other sizes would be wrong"
        if not _sealed(m):
            raise ValueError(f"{path} was not written by measure_box.py, or it was edited afterwards. Run measure_box.py on the images. {give_up}")
        folders = {part for v in m.get("views") or [] for part in Path(v["image"]).parts if part.startswith("_tmp_")}
        if _chat_images() and folders - {f"_tmp_{name}"}:
            raise ValueError(f"{path} was measured from images of another chat, not from the images the user attached here. Run measure_box.py on the images of this chat. {give_up}")
    return m


def check_sizes(spec: dict) -> list[str]:
    """本体の寸法が、本当に "source" の言うとおりの所から来たかを確かめる。警告の文を返す。

    小さいモデルは、画像を見て決めた寸法でも "source": "user" と書くことがある。利用者が書いた数値（AGENT_USER_NUMBERS。
    無ければ調べられない）と、測定の JSON の寸法に照らす。
    """
    raw = os.environ.get("AGENT_USER_NUMBERS")
    said = None if raw is None else [float(n) * k for n in raw.split() for k in (1, 10, 1000)]  # mm・cm・m
    body = spec.get("body")
    sizes = {k: v for k, v in body.items() if k not in ("type", "base") and isinstance(v, (int, float))} if isinstance(body, dict) else {}
    known = list(said or [])
    if spec["source"] == "measurement":
        known += [float(v) for v in load_measured(str(spec.get("measured_from") or ""))["dimensions"].values()]
    unknown = [f"{k} {v:g}" for k, v in sizes.items() if not any(math.isclose(v, n, rel_tol=1e-3) for n in known)]
    if said is None or not unknown:
        return []
    if spec["source"] == "measurement":
        raise ValueError(f"{', '.join(unknown)}: neither measured nor told by the user. Keep the measured sizes of the body")
    if spec["source"] == "drawing":
        if not _chat_images() or (isinstance(spec.get("drawing"), str) and Path(spec["drawing"]).is_file()):
            return []
        raise ValueError(f'"source": "drawing" needs "drawing", the path of the drawing in which the sizes are written as numbers. A photo is not a drawing. {_MEASURE_FIRST}')
    if _chat_images():
        raise ValueError(f"the user never wrote these sizes: {', '.join(unknown)}. {_MEASURE_FIRST}")
    return [f"the user never wrote these sizes: {', '.join(unknown)}. Tell the user that you chose them"]


def from_measurement(m: dict) -> dict:
    """image-measure の measure_box.py の結果を、このスキルの仕様にする。くぼみの深さは目安。"""
    dims = dict(m["dimensions"])
    w, low = dims["width"], min(dims["height_rear"], dims["height_front"])
    rounding = m.get("rounding") or {"side_edges": 0, "top_edges": 0}
    features = []
    for p in m.get("insets", []):
        pocket = {"type": "pocket", "name": p["name"], "face": "top", "x": p["x"], "y": p["y"], "width": p["width"], "height": p["depth"]}
        if s := p.get("slope"):  # まわりから斜めに下がっていて、部品はその底にある
            pocket |= {"x": s["x"], "y": s["y"], "width": s["width"], "height": s["depth"], "floor_width": p["width"], "floor_height": p["depth"]}
        features.append(pocket | {"depth": p.get("sink") or round(min(0.03 * w, 0.3 * low), 2)})
    return {
        "source": "measurement",
        "body": {"type": "box", **dims, **({"base": m["base"]} if m.get("base") else {})},
        # 縦の角と同じ半径の丸みは CAD の丸み付けが失敗しやすいので、上の縁を少し小さくする。
        "side_edge_radius": rounding["side_edges"],
        "top_edge_radius": round(min(rounding["top_edges"], 0.9 * rounding["side_edges"]), 2),
        "features": features,
    }


def cable_from_measurement(m: dict) -> dict:
    """画像で本体から出ていたプラグとケーブルを feature にする。"""
    a = m.get("attached")
    if not a:
        raise ValueError(
            "--with-cable: the measurement has no plug or cable (it was not seen in 2 or more images). Do not guess where it is: "
            "ask the user which face it is on and at what height, and add a feature of type cable to the spec"
        )
    return {
        "type": "cable", "name": a["name"], "face": a["face"], "x": a.get("x", a.get("y")), "y": a["z"],
        "plug_width": a["width"], "plug_height": a["thickness"], "plug_length": a["length"], "diameter": round(0.4 * a["width"], 2), "length": round(2 * m["dimensions"]["width"], 1),
    }  # fmt: skip


def add_to_model(path: str, data: dict):
    """ほかの方法（3D ビューアなど）で直した本体の STEP に、測ったプラグとケーブルだけを足す。"""
    import cadquery as cq

    if not Path(path).is_file():
        raise ValueError(f"file not found: {path}")
    body, spec = cq.importers.importStep(path), from_measurement(data)
    b, d = body.val().BoundingBox(), spec["body"]
    if abs(b.ymin) > 0.05 * d["depth"] or abs(b.ymax - d["depth"]) > 0.05 * d["depth"] or abs(b.xmin + b.xmax) > 0.05 * d["width"]:
        raise ValueError(f"--add-to must be the body alone, placed as create_cad.py does (y = 0 to {d['depth']:g}). It may already have a cable, or be moved")
    f = cable_from_measurement(data)
    side = {"front": ((f["x"], d["depth"]), (0, 1, 0)), "rear": ((f["x"], 0), (0, -1, 0)), "left": ((-d["width"] / 2, f["x"]), (-1, 0, 0)), "right": ((d["width"] / 2, f["x"]), (1, 0, 0))}[f["face"]]
    shape = body.union(_cable(f, "the cable", (*side[0], f["y"]), side[1], 0.05 * d["width"]))
    if len(shape.solids().vals()) != 1 or not shape.solids().val().isValid():
        raise ValueError("the cable could not be joined to the model")
    return shape


def _cable(f: dict, where: str, origin, normal, inside: float):
    """本体の側面に刺さったプラグと、そこから机の上まで下りて伸びるケーブル。"""
    import cadquery as cq

    n, z = cq.Vector(*normal), origin[2]
    dia, length = _size(f, "diameter", where), _size(f, "length", where)
    pw, ph, pl = (_size(f, k, where) for k in ("plug_width", "plug_height", "plug_length"))
    if ph / 2 > z + 1e-6 or dia > min(pw, ph):
        raise ValueError(f"{where}: the plug goes below the desk, or the cable is thicker than the plug. Check y, plug_height and diameter")
    up = cq.Vector(0, 0, 1)
    plug = cq.Workplane(cq.Plane(origin=cq.Vector(*origin) - n * inside, xDir=up.cross(n), normal=n)).rect(pw, ph).extrude(pl + inside).edges(cq.selectors.ParallelDirSelector(n)).fillet(0.25 * min(pw, ph))
    # 曲がりは円弧だけでつなぐ。自由な曲線だと、途中でねじれたり、つぶれて見えたりする。
    p, drop = cq.Vector(*origin) + n * (pl - 0.1 * pl), z - dia / 2
    radius = max(3 * dia, drop / (2 * (1 - math.cos(math.radians(25)))))  # 下りの傾きは最大 25 度
    angle = math.acos(1 - drop / (2 * radius)) if drop > 1e-3 else 0.0
    edges, at = [], p
    if angle:
        def point(t: float, half: bool):
            """曲がり始めから角度 t の位置。half は後半（水平へ戻る側）。"""
            if not half:
                return p + n * (0.1 * pl + radius * math.sin(t)) - up * (radius * (1 - math.cos(t)))
            return p + n * (0.1 * pl + radius * (2 * math.sin(angle) - math.sin(t))) - up * (drop - radius * (1 - math.cos(t)))

        start, mid, end = point(0, False), point(angle, False), point(0, True)
        edges = [cq.Edge.makeLine(p, start), cq.Edge.makeThreePointArc(start, point(angle / 2, False), mid), cq.Edge.makeThreePointArc(mid, point(angle / 2, True), end)]
        at = end
    path = cq.Wire.assembleEdges([*edges, cq.Edge.makeLine(at, at + n * length)])
    return plug.union(cq.Workplane(cq.Plane(origin=p, xDir=up.cross(n), normal=n)).circle(dia / 2).sweep(cq.Workplane(obj=path)))


def from_details(details: dict, chosen: list[list[str]]) -> list[dict]:
    """measure_details.py が測った部品を features にする。種類と深さは画像から測れないので chosen=[[名前, 種類, 深さ]…] で受け取る。"""
    parts = details.get("parts") if isinstance(details, dict) else None
    if not parts:
        raise ValueError("--details must be the JSON made by measure_details.py with --part")
    out = []
    for name, kind, depth in chosen:
        if name not in parts:
            raise ValueError(f"--feature {name!r} is not in --details. It has: {', '.join(parts)}")
        p = parts[name]
        if p["face"] not in FACES:
            raise ValueError(f"--feature {name!r} was measured on {p['face']!r}, which is not a face of the body")
        try:
            mm = float(depth)
        except ValueError:
            raise ValueError(f"--feature {name!r}: the depth must be a number in mm, got {depth!r}") from None
        across, up = ("y", "z") if p["face"] in ("left", "right") else ("x", "y" if p["face"] == "top" else "z")
        size = {"x": "width", "y": "depth", "z": "height"}
        out.append({"type": kind, "name": name, "face": p["face"], "x": p[across], "y": p[up], "width": p[size[across]], "height": p[size[up]], "depth": mm})
    return out


def build(spec: dict):
    """仕様から CadQuery の形を作る。x=左右（中心 0）、y=後ろ 0 → 前、z=底 0 → 上。"""
    import cadquery as cq

    _known(spec, {"source", "measured_from", "drawing", "body", "side_edge_radius", "top_edge_radius", "features"}, "the dimensions file")
    body = spec.get("body")
    if not isinstance(body, dict) or body.get("type") not in _KEYS:
        raise ValueError(f"body.type must be one of {', '.join(_KEYS)}")
    kind = body["type"]
    need, extra = _KEYS[kind]
    _known(body, need | extra | {"type"}, "body")
    if kind == "cylinder" and spec.get("side_edge_radius"):
        raise ValueError("side_edge_radius is only for a box. Use top_edge_radius for a cylinder")
    features = spec.get("features") or []
    if not isinstance(features, list):
        raise ValueError("features must be a list")
    if kind == "box":
        w, d = _size(body, "width", "body"), _size(body, "depth", "body")
        hr = _size(body, "height_rear", "body", body.get("height"))
        hf = _size(body, "height_front", "body", body.get("height"))
        shape = cq.Workplane("YZ").polyline([(0, 0), (d, 0), (d, hf), (0, hr)]).close().extrude(w / 2, both=True)
        slope = cq.Vector(0, hr - hf, d)
        if base := body.get("base"):  # 底の近くで一段細くなる台座
            if not isinstance(base, dict):
                raise ValueError('body.base must be like {"inset": 1, "height": 2}')
            _known(base, {"inset", "height"}, "body.base")
            inset, low = _size(base, "inset", "body.base"), _size(base, "height", "body.base")
            if low >= min(hr, hf) or 2 * inset >= min(w, d):
                raise ValueError("body.base: it is larger than the body")
        planes = {
            "top": lambda x, y: ((x, y, hr + (hf - hr) * y / d), (1, 0, 0), slope.toTuple()),
            "bottom": lambda x, y: ((x, y, 0), (1, 0, 0), (0, 0, -1)),
            "front": lambda x, z: ((x, d, z), (1, 0, 0), (0, 1, 0)),
            "rear": lambda x, z: ((x, 0, z), (1, 0, 0), (0, -1, 0)),
            "left": lambda y, z: ((-w / 2, y, z), (0, 1, 0), (-1, 0, 0)),
            "right": lambda y, z: ((w / 2, y, z), (0, 1, 0), (1, 0, 0)),
        }
    else:
        dia, h = _size(body, "diameter", "body"), _size(body, "height", "body")
        w = d = dia
        shape = cq.Workplane("XY").center(0, dia / 2).circle(dia / 2).extrude(h)
        planes = {
            "top": lambda x, y: ((x, y, h), (1, 0, 0), (0, 0, 1)),
            "bottom": lambda x, y: ((x, y, 0), (1, 0, 0), (0, 0, -1)),
        }
        slope = cq.Vector(0, 0, 1)

    warnings = []

    def fillet(target, edges, key):
        r = spec.get(key)
        if not r:
            return target
        r = _size(spec, key, "spec")
        for k in (1.0, 0.5, 0.25):  # 大きすぎる丸みは形を壊すので、入る大きさまで下げる
            try:
                new = edges(target).fillet(r * k)
                if new.val().isValid():
                    if k < 1:
                        warnings.append(f"{key} was too large and was reduced to {r * k:.2f}")
                    return new
            except Exception:  # noqa: BLE001,S112 - OCC の丸み付けの失敗は小さくして試し直す
                continue
        warnings.append(f"{key} could not be applied")
        return target

    if kind == "box":
        shape = fillet(shape, lambda s: s.edges("|Z"), "side_edge_radius")
        if base:
            r = max(0.0, (spec.get("side_edge_radius") or 0) - inset)
            foot = cq.Workplane("XY").center(0, d / 2).rect(w - 2 * inset, d - 2 * inset).extrude(low)
            if r > 0.01:
                foot = foot.edges("|Z").fillet(min(r, 0.49 * (min(w, d) - 2 * inset)))
            shape = shape.cut(cq.Workplane("XY").center(0, d / 2).rect(2 * w, 2 * d).extrude(low).cut(foot))
    shape = fillet(shape, lambda s: s.faces(cq.selectors.DirectionMinMaxSelector(slope, True)).edges(), "top_edge_radius")

    for n, f in enumerate(features, 1):
        where = f"features[{n}]"
        if not isinstance(f, dict) or f.get("type") not in ("pocket", "hole", "boss", "cable"):
            raise ValueError(f"{where}: type must be pocket, hole, boss or cable")
        if f["type"] == "cable":
            _known(f, {"type", "name", "face", "x", "y", "plug_width", "plug_height", "plug_length", "diameter", "length"}, where)
            if kind != "box" or f.get("face") not in ("front", "rear", "left", "right"):
                raise ValueError(f"{where}: a cable needs face front, rear, left or right of a box")
            origin, _, normal = planes[f["face"]](_pos(f, "x", where), _pos(f, "y", where))
            shape = shape.union(_cable(f, where, origin, normal, 0.05 * w))
            continue
        _known(f, {"type", "name", "face", "x", "y", "width", "height", "diameter", "depth", "floor_width", "floor_height"}, where)
        if f.get("face", "top") not in planes:
            raise ValueError(f"{where}: face must be one of {', '.join(planes)}")
        origin, xdir, normal = planes[f.get("face", "top")](_pos(f, "x", where), _pos(f, "y", where))
        # 紙面の縦軸はどの面でも「y（または z）が増える向き」にする。
        plane = cq.Workplane(cq.Plane(origin=origin, xDir=xdir, normal=normal))
        through = f["type"] == "hole" and "depth" not in f
        depth = 2 * (w + d + shape.val().BoundingBox().zlen) if through else _size(f, "depth", where)
        outline = plane.circle(_size(f, "diameter", where) / 2) if "diameter" in f else plane.rect(_size(f, "width", where), _size(f, "height", where))
        if "floor_width" in f or "floor_height" in f:  # 縁から底へ斜めに下がるへこみ（底の方が小さい）
            if f["type"] != "pocket" or "diameter" in f:
                raise ValueError(f"{where}: floor_width and floor_height are only for a pocket with width and height")
            floor = _size(f, "floor_width", where), _size(f, "floor_height", where)
            if floor[0] > f["width"] or floor[1] > f["height"]:
                raise ValueError(f"{where}: the floor must not be larger than the opening")
            tool = outline.workplane(offset=-depth).rect(*floor).loft(combine=False)
        else:
            tool = outline.extrude(depth if f["type"] == "boss" else -depth)
        before = shape.val().Volume()
        if f["type"] == "boss":
            shape = shape.union(tool)
        else:
            shape = shape.cut(tool)
        if abs(shape.val().Volume() - before) < 1e-6 * before:
            raise ValueError(f"{where}: it does not touch the body. Check face, x and y")
        if f["type"] != "boss" and not through and (inside := (before - shape.val().Volume()) / tool.val().Volume()) < 0.95:
            warnings.append(f"{where}: only {inside * 100:.0f}% of it is inside the body (it crosses an edge, another feature, or is deeper than the body). Check its position, size and depth")
    if len(shape.solids().vals()) != 1 or not shape.solids().val().isValid():
        raise ValueError("the result is not one valid solid. Check the sizes and positions of the features")
    return shape, warnings


def check_with_images(model: Path, measurement: str) -> dict:
    """image-model-check でモデルを画像と比べた結果。比べられなければ {"result": "not done", "reason": ...}。"""
    script = Path(__file__).resolve().parents[2] / "image-model-check" / "scripts" / "check_model.py"
    try:
        if not script.is_file():
            raise ValueError("the skill image-model-check is not installed")
        spec = importlib.util.spec_from_file_location("check_model", script)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.run(argparse.Namespace(model=str(model), dimensions=measurement, output=None))
    except Exception as e:  # noqa: BLE001 - モデルはできているので、比べられなかった理由と一緒に返す
        return {"result": "not done", "reason": f"{e}", "next_step": "Tell the user that the model was not compared with the images, and why"}


def run(args: argparse.Namespace) -> dict:
    import cadquery as cq

    out = Path(args.output).resolve()
    if out.suffix.lower() not in (".step", ".stp", ".stl"):
        raise ValueError("--output must end with .step or .stl")
    path = Path(args.dimensions)
    if not path.is_file():
        raise ValueError(f"file not found: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except ValueError as e:
        raise ValueError(f"the dimensions file is not JSON: {e}") from e
    if not isinstance(data, dict):
        raise ValueError("the dimensions file must be a JSON object")
    measured = data.get("shape") == "box" and "dimensions" in data
    spec = from_measurement(data) if measured else data
    if measured:
        spec["measured_from"] = str(path.resolve())
    check_source(spec)
    if spec["source"] == "measurement":
        _choice.require("cad")
    size_warnings = check_sizes(spec)
    if bool(args.details) != bool(args.feature):
        raise ValueError("give --details and --feature together")
    if args.details:
        if not Path(args.details).is_file():
            raise ValueError(f"file not found: {args.details}")
        spec = {**spec, "features": [*(spec.get("features") or []), *from_details(json.loads(Path(args.details).read_text(encoding="utf-8-sig")), args.feature)]}
    if args.with_cable:
        if not measured:
            raise ValueError("--with-cable needs the JSON made by measure_box.py. In a spec, add a feature of type cable")
        spec = {**spec, "features": [*spec["features"], cable_from_measurement(data)]}
    if args.add_to:
        if not args.with_cable or args.details:
            raise ValueError("--add-to is for adding the measured cable: give it with --with-cable, without --details")
        shape, warnings = add_to_model(args.add_to, data), []
    else:
        shape, warnings = build(spec)
    warnings = size_warnings + warnings
    out.parent.mkdir(parents=True, exist_ok=True)
    cq.exporters.export(shape, str(out))
    files = [out]
    if (measured or args.details) and not args.add_to:  # 丸みや深さを直して作り直せるよう、仕様を残す
        spec_path = out.with_name(out.stem + "_spec.json")
        spec_path.write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")
        files.append(spec_path)
        if measured and data.get("scale") != "real":
            warnings.append(f"the size is not exact. scale: {data.get('scale')}")
    b = shape.val().BoundingBox()
    result = {"output_path": str(out), "size_mm": [round(v, 2) for v in (b.xlen, b.ylen, b.zlen)], "valid_solid": True}
    if spec["body"]["type"] == "box":  # 後から別のコードで部品を足すとき、前後を取り違えて反対の面に付けることがある
        depth = spec["body"]["depth"]
        result["placement"] = (
            f"rear face (the side with the mark; higher if the top slopes) is at y = 0 and faces -y. Front face is at y = {depth:g} and faces +y. "
            "Something added to the rear must go from y = 0 toward negative y"
        )
    if len(files) > 1:
        result["spec_path"] = str(files[1])
    if measured:
        result["estimated_only"] = [f"depth of {p['name']} ({'calculated from the images, may be off by about 1 mm' if p.get('sink') else 'not measured'})" for p in data.get("insets", [])]
        if a := data.get("attached"):
            if args.with_cable:
                result["estimated_only"] += [f"{a['name']}: {', '.join(a['estimated'])}, thickness and length of the cable"]
            else:
                result["not_in_model"] = f"{a['name']} on the {a['face']} face. It is in the images. If the user wants it, run again with --with-cable; otherwise tell the user it was left out"
    memory: dict[str, str] = {}
    if spec["source"] == "measurement" and not args.model_only:
        check = check_with_images(out, spec["measured_from"])
        memory.update(check.pop("path_memory", {}))
        result["image_check"] = check
        if "output_path" in check:  # チャットに、比べた画像も出す
            result["output_paths"] = [str(out), check["output_path"]]
    elif spec["source"] == "measurement" or _chat_images():
        result["not_checked"] = "this model has not been compared with the images. Run check_model.py of image-model-check on it before saying anything about how it matches them"
    if warnings:
        result["warnings"] = warnings
    for p in files:
        memory.update(_register(p))
    return {**result, "path_memory": memory} if memory else result


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("dimensions")
    ap.add_argument("--details")
    ap.add_argument("--feature", nargs=3, action="append", default=[], metavar=("NAME", "TYPE", "DEPTH_MM"))
    ap.add_argument("--with-cable", action="store_true")
    ap.add_argument("--add-to", metavar="STEP")
    ap.add_argument("--output", required=True)
    ap.add_argument("--model-only", action="store_true")
    args = ap.parse_args()
    try:
        print(json.dumps(run(args), ensure_ascii=False))
        return 0
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
    except Exception as e:  # noqa: BLE001 - 原因が分かるように traceback ごと返す
        print(f"Error: {e}\n{traceback.format_exc()}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
