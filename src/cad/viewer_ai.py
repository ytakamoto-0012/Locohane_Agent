"""3D ビューアの「AI に操作させる」（右のパネルの AI。CadViewerBar.tsx）で LLM に 1 手ずつ考えさせる部分。

ビューアを出している間、メインの AI は show_cad_viewer の答えを待って止まっているので、ビューアの中の指示は
action_callback "cad_viewer_ai"（src/tools/cad_viewer.py の viewer_ai_step）から LLM を単発で呼んで処理する。
ループはブラウザが回す: ブラウザが指示・モデルの概要・これまでのやり取り（前の手の結果を含む）を送る →
LLM が操作の並び（actions）・利用者への返事（reply）・終わったか（done）を返す → ブラウザが操作を当てて結果を
やり取りに足し、done でなければもう一度送る。

LLM には要素の一覧（数千〜数十万）を渡さない。モデルの概要（部品・色・穴のまとまり等）だけを渡し、LLM は
「何を選ぶか」の条件を返す。要素の特定はブラウザが決まった手順で行う（frontend/src/components/cad/aiOps.ts）。

この module は LLM を呼ばない（プロンプトの組み立てと、返ってきた操作の検証だけ。テストしやすいように）。
"""

from __future__ import annotations

import json
import math
import re
from typing import Any

# 1 回の手で受け付ける操作の数の上限（これを超えた分は捨てる）。
MAX_ACTIONS_PER_STEP = 24
# ブラウザから受け取るやり取りの数・1 件の文字数・全体の文字数の上限（古いものから捨てる）。
MAX_LOG_ENTRIES = 60
MAX_ENTRY_CHARS = 4000
MAX_LOG_CHARS = 24000
# モデルの概要（ブラウザが作る JSON）の文字数の上限。
MAX_CONTEXT_CHARS = 16000
# 利用者への返事の文字数の上限。
MAX_REPLY_CHARS = 2000

KINDS = ("face", "edge", "vertex", "part", "hole", "outer")
VIEWS = ("iso", "xy+", "yz+", "zx+", "xy-", "yz-", "zx-")
ANALYSIS_MODES = ("normal", "zebra", "curvature", "deviation", "gauge", "stoning")
CURVATURE_KINDS = ("mean", "gauss", "k1", "k2", "absmax")
MEASURE_TOOLS = ("point", "radius", "distance", "pointEdge", "planes", "arc3")
QUERY_TARGETS = ("faces", "edges", "vertices", "parts", "holes", "outers", "features", "selection", "measurements", "colors")
SPLIT_LAYOUTS = ("single", "lr2", "lr3", "lr4", "tb2", "tb3", "tb4", "grid4")
ALIGN_METHODS = ("bestfit", "faces", "reset")
ROTATE_AXES = ("up", "right", "view")
HOW = ("replace", "add", "remove")

# 操作の名前 → 受け付ける引数と型。型は "kind"・"view" 等の列挙、"bool"、"num"、"str"、"where"、"items"、"strs"、"bools"。
# ここに無い操作・引数は捨てる（ブラウザ側 aiOps.ts でも同じように確かめてから当てる）。
_OPS: dict[str, dict[str, str]] = {
    "select": {"kind": "kind", "where": "where", "how": "how", "limit": "int"},
    "select_features": {"type": "feature_type", "where": "where", "how": "how"},
    "select_all": {"kind": "kind"},
    "clear_selection": {},
    "select_same": {"by": "same_by"},
    "select_connected": {"max_angle_deg": "num"},
    "set_mode": {"kind": "kind"},
    "hide": {"parts": "strs"},
    "isolate": {},
    "show_parts": {"parts": "strs"},
    "show_all": {},
    "color": {"color": "str", "parts": "strs"},
    "reset_colors": {},
    "visibility": {"face": "bool", "edge": "bool", "vertex": "bool"},
    "view": {"name": "view"},
    "fit": {"target": "fit_target"},
    "rotate": {"axis": "rotate_axis", "deg": "num"},
    "expand": {"on": "bool"},
    "origin_axes": {"on": "bool"},
    "local_axis": {"id": "int_or_null"},
    "pmi_labels": {"on": "bool"},
    "analysis": {"mode": "analysis", "curvature": "curvature"},
    "saved_view": {"name": "str"},
    "measure": {"tool": "measure", "items": "items"},
    "measure_mode": {"tool": "measure_or_null"},
    "clear_measurements": {},
    "query": {"target": "query", "where": "where", "limit": "int"},
    "undo": {"steps": "int"},
    "redo": {"steps": "int"},
    "sew": {"tolerance": "num"},
    "align": {"method": "align", "target": "int_or_null", "datum_mode": "datum_mode", "pad_radius": "num"},
    "compare": {
        "opacity": "num",
        "split": "split",
        "visible": "bools",
        "edges": "bool",
        "base_edges": "bool",
        "model_visible": "bool",
        "model_color": "str",
        "colors": "strs",
        "panes": "ints",
    },
    "save": {},
    "screenshot": {"label": "str"},
    "normals": {"mode": "normals_mode"},
    "back_faces": {"on": "bool"},
    # 右のパネル・ツールバーの設定（数値・オン/オフ・選択肢）。どれも省いた項目は今の値のまま。
    "zebra": {
        "show": "bool",
        "light": "zebra_light",
        "orientation": "zebra_orientation",
        "pitch": "num",
        "dome_pitch_deg": "num",
        "width": "num",
        "rot_x_deg": "num",
        "rot_y_deg": "num",
        "rot_z_deg": "num",
        "plane_base": "vec3",
        "plane_offset": "vec3",
        "plane_anchor": "plane_anchor",
        "tube_length": "num",
        "plane_width": "num",
        "plane_height": "num",
        "view_fixed": "bool",
        "show_lights": "bool",
        "gloss": "bool",
        "soft": "bool",
        "softness": "num",
        "frozen": "bool",
        "base_lines": "bool",
        "base_line_color": "str",
        "line_width": "num",
        "reset_light": "bool",
    },
    "curvature": {"kind": "curvature", "smooth_radius": "num", "range": "range_auto", "linked": "bool", "diff": "bool"},
    "deviation": {"tolerance": "num", "range": "range_auto", "linked": "bool"},
    "panel_check": {
        "kind": "panel_kind",
        "length": "num",
        "width": "num",
        "direction": "panel_direction",
        "line_direction": "vec3",
        "side": "stoning_side",
        "reference": "panel_reference",
        "selected_only": "bool",
        "edge_shrink": "bool",
        "smooth_radius": "num",
        "pin_radius": "num",  # 以前の名前（smooth_radius と同じ。ブラウザが読み替える）
        "threshold": "num",
        "range": "range_auto",
    },
    "colormap": {
        "out_of_range": "bool",
        "over_color": "str",
        "under_color": "str",
        "zebra_overlay": "zebra_overlay",
        "value_pins": "bool",
        "value_region": "bool",
        "value_linked": "bool",
        "clear_value_labels": "bool",
    },
    "selection_settings": {"hole_angle_deg": "num", "hole_size_tol": "num_or_null", "connected_angle_deg": "num_or_null", "box_mode": "box_mode"},
    "display": {"diff": "bool", "sidebar": "bool", "align_panel": "bool"},
    "save_view": {"name": "str"},
    "delete_view": {"name": "str"},
}

_ENUMS: dict[str, tuple[str, ...]] = {
    "kind": KINDS,
    "view": VIEWS,
    "analysis": ANALYSIS_MODES,
    "curvature": CURVATURE_KINDS,
    "measure": MEASURE_TOOLS,
    "query": QUERY_TARGETS,
    "split": SPLIT_LAYOUTS,
    "align": ALIGN_METHODS,
    "rotate_axis": ROTATE_AXES,
    "how": HOW,
    "same_by": ("color", "part"),
    "fit_target": ("all", "selection"),
    "feature_type": ("hole", "boss"),
    "datum_mode": ("priority", "average"),
    "zebra_light": ("dome", "cylinder", "plane"),
    "zebra_orientation": ("horizontal", "vertical"),
    "plane_anchor": ("center", "bottom"),
    "panel_kind": ("gauge", "stoning"),
    "panel_direction": ("auto", "x", "y", "z", "line"),
    "stoning_side": ("low", "high", "both"),
    "panel_reference": ("shape", "deviation"),
    "zebra_overlay": ("off", "stripes", "lines"),
    "box_mode": ("off", "window", "crossing"),
    "normals_mode": ("flip", "unify"),
}

# where（要素を選ぶ条件）で受け付ける項目。範囲は {"min", "max"}、向きは {"dir": [x, y, z] か "+Z" 等, "tol_deg"}。
_WHERE_KEYS: dict[str, str] = {
    "geom_type": "strs",
    "radius": "range",
    "diameter": "range",
    "area": "range",
    "length": "range",
    "depth": "range",
    "normal": "dir",
    "axis": "dir",
    "part": "str",
    "color": "str",
    "shape": "str",
    "through": "bool",
    "free": "bool",
    "ids": "ints",
    "in_selection": "bool",
    "largest": "int",
    "smallest": "int",
}

_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")
_DIR_TEXT = re.compile(r"^[+-]?[XYZxyz]$")


def client_supports_all(client_ops: list[Any]) -> bool:
    """ブラウザが当てられる操作（frontend の aiOps.ts の CLIENT_OPS）に、AI に使わせる操作がすべてあるか。"""
    return set(_OPS) <= {str(op) for op in client_ops}


def _where_schema() -> dict[str, Any]:
    """where（要素を選ぶ条件）の JSON Schema。"""
    rng = {"type": "object", "properties": {"min": {"type": "number"}, "max": {"type": "number"}}, "additionalProperties": False}
    direction = {
        "type": "object",
        "properties": {
            "dir": {"anyOf": [{"type": "string"}, {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3}]},
            "tol_deg": {"type": "number"},
        },
        "required": ["dir"],
        "additionalProperties": False,
    }
    by_type: dict[str, dict[str, Any]] = {
        "strs": {"type": "array", "items": {"type": "string"}},
        "range": rng,
        "dir": direction,
        "str": {"type": "string"},
        "bool": {"type": "boolean"},
        "ints": {"type": "array", "items": {"type": "integer"}},
        "int": {"type": "integer"},
    }
    return {"type": "object", "properties": {k: by_type[t] for k, t in _WHERE_KEYS.items()}, "additionalProperties": False}


def _field_schema(kind: str) -> dict[str, Any]:
    """引数の型（_OPS の値）→ JSON Schema。llama-server はこれで出力を縛るので、操作ごとに項目が分かる。"""
    if kind in _ENUMS:
        return {"type": "string", "enum": list(_ENUMS[kind])}
    simple: dict[str, dict[str, Any]] = {
        "bool": {"type": "boolean"},
        "num": {"type": "number"},
        "int": {"type": "integer"},
        "int_or_null": {"type": ["integer", "null"]},
        "num_or_null": {"type": ["number", "null"]},
        "str": {"type": "string"},
        "strs": {"type": "array", "items": {"type": "string"}},
        "bools": {"type": "array", "items": {"type": "boolean"}},
        "ints": {"type": "array", "items": {"type": "integer"}},
        "vec3": {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3},
        "where": _where_schema(),
        "items": {
            "type": "array",
            "items": {"type": "object", "properties": {"kind": {"type": "string", "enum": list(KINDS)}, "id": {"type": "integer"}}, "required": ["kind", "id"]},
        },
        "range_auto": {
            "anyOf": [
                {"type": "string", "enum": ["auto"]},
                {"type": "object", "properties": {"min": {"type": "number"}, "max": {"type": "number"}}},
            ]
        },
        "measure_or_null": {"type": ["string", "null"], "enum": [*MEASURE_TOOLS, None]},
    }
    return simple.get(kind, {})


# 操作ごとの必須の引数（validate_actions の確かめと同じ）。
_REQUIRED: dict[str, tuple[str, ...]] = {
    "select": ("kind",),
    "select_all": ("kind",),
    "set_mode": ("kind",),
    "view": ("name",),
    "analysis": ("mode",),
    "measure": ("tool",),
    "query": ("target",),
    "color": ("color",),
    "rotate": ("deg",),
    "saved_view": ("name",),
    "save_view": ("name",),
    "delete_view": ("name",),
    "panel_check": ("kind",),
    "normals": ("mode",),
    "back_faces": ("on",),
}


def action_schema() -> dict[str, Any]:
    """actions の 1 つの JSON Schema（操作ごとに op と受け付ける項目を並べた anyOf）。"""
    return {
        "anyOf": [
            {
                "type": "object",
                "properties": {"op": {"type": "string", "enum": [op]}, **{k: _field_schema(t) for k, t in spec.items()}},
                "required": ["op", *_REQUIRED.get(op, ())],
                "additionalProperties": False,
            }
            for op, spec in _OPS.items()
        ]
    }


def tool_schema() -> dict[str, Any]:
    """LLM に呼ばせる 1 つの関数（viewer_step）の OpenAI 形式の定義。"""
    return {
        "type": "function",
        "function": {
            "name": "viewer_step",
            "description": (
                "Run operations in the 3D CAD viewer and/or answer the user. Call this exactly once per turn. "
                "Put the operations in 'actions' (they run in order); put a short message for the user in 'reply'; "
                "set 'done' to false only when you need to see the results of these actions before deciding the next ones."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "actions": {
                        "type": "array",
                        "description": "Operations to run in order (see the system message for the list). Empty to only reply.",
                        "items": action_schema(),
                    },
                    "reply": {"type": "string", "description": "A short message for the user, in the user's language."},
                    "done": {
                        "type": "boolean",
                        "description": "true when the request is finished (or you ask the user something); false to see the results and continue.",
                    },
                },
                "required": ["actions", "reply", "done"],
            },
        },
    }


SYSTEM_PROMPT = """You operate an interactive 3D CAD viewer for the user. The user types a request in the viewer's AI panel; you
reply by calling the function viewer_step once with a list of operations ('actions'), a short 'reply' for the user, and 'done'.

How the loop works:
- The viewer runs your actions in order and reports one result line per action (counts, values, errors).
- If 'done' is false, you get those results and can call viewer_step again. Use this when the next operations depend on what
  the results say (e.g. query first, then select based on the values). When the request is finished, set 'done' to true and
  say in 'reply' what you did (with the numbers from the results). Do not repeat operations that already succeeded.
- If the request is ambiguous and you cannot pick a reasonable reading, do not guess: set 'done' true and ask a short question in 'reply'.
- Always reply in the language the user wrote in.
- You can only operate the viewer. You cannot change the shape of the model (holes, fillets, editing geometry) here: for that,
  tell the user to write the request in the instruction box under the viewer and press Confirm, so the main assistant edits the model.

You never see the element lists (there can be thousands of faces). The context gives a summary of the model and the current state.
Pick elements with conditions ('where'); the viewer finds the matching elements. Element IDs are 0-based.

Operations (fields other than 'op' are optional unless marked required):
- select {kind (required): face|edge|vertex|part|hole|outer, where, how: replace|add|remove (default replace), limit}
    where (all given conditions must match):
      geom_type: list such as ["CYLINDER"], ["PLANE"], ["LINE"], ["CIRCLE"] (faces: PLANE CYLINDER CONE SPHERE TORUS BSPLINE ...; edges: LINE CIRCLE ELLIPSE BSPLINE ...)
      radius / diameter / area / length / depth: {min, max} (model units; give both min and max around a value, e.g. diameter 5 -> {min: 4.95, max: 5.05})
      normal: {dir: "+Z" | "-X" | [x, y, z], tol_deg (default 5)}  (planar faces, holes, outers; sign matters)
      axis: {dir, tol_deg} (axis of cylinders / cones / circles / holes, either sign)
      part: text contained in the part / layer name (case-insensitive)
      color: "#rrggbb" (the current color)
      shape (holes): circle | rectangle | roundedRectangle | polygon | other;  through: true/false (holes)
      free: true (free curves / points that are not on a face)
      ids: [0, 3, ...] explicit IDs;  in_selection: true (only among the currently selected elements)
      largest / smallest: N (keep only the N biggest / smallest by area, length or diameter)
- select_features {type: hole|boss (default hole), where (diameter, depth, shape, through, axis), how}: selects the faces of
    holes / bosses of solids (the 'features' in the context). Use this for "the 5 mm holes" of a solid model.
- select_all {kind}, clear_selection, select_same {by: color|part}, select_connected {max_angle_deg}
- set_mode {kind}: which kind of element a click selects
- hide {parts: [part names]} (no parts = hide the selected elements), isolate (hide everything except the selection),
  show_parts {parts}, show_all
- color {color: "#rrggbb" or a color name, parts: [part names]} (no parts = the selected faces / parts), reset_colors
- visibility {face, edge, vertex: true/false} (show or hide all faces / edges / vertices)
- view {name: iso|xy+|yz+|zx+|xy-|yz-|zx-} (xy+ = looking from +Z, X right, Y up; yz+ = from +X; zx+ = from +Y; '-' = from the other side)
- fit {target: all|selection}, rotate {axis: up|right|view, deg}, expand {on}
- origin_axes {on}, local_axis {id or null for world}, pmi_labels {on}
- analysis {mode: normal|zebra|curvature|deviation|gauge|stoning, curvature: mean|gauss|k1|k2|absmax}: only switches which display
    is shown. To change the settings of a display (light, stripes, ranges, lengths, ...) use zebra / curvature / deviation /
    panel_check below; they also switch the display, so analysis is not needed then.
- saved_view {name} (a saved zebra view setting)
- measure {tool: point|radius|distance|pointEdge|planes|arc3, items: [{kind, id}]} (no items = the current selection; point: 1 vertex
    (or element, its center) -> its XYZ coordinates (also in the local coordinate system if one is chosen); radius: 1 cylinder /
    sphere / cone / torus face or circle edge; distance: 2 vertices (or elements, measured between their centers); pointEdge:
    a vertex then an edge; planes: 2 planar faces -> distance if parallel, else the angle; arc3: 3 vertices -> the circle
    through them). The values come back as results.
- measure_mode {tool or null}: let the user measure by clicking (for points on surfaces, which you cannot pick); clear_measurements
- query {target: faces|edges|vertices|parts|holes|outers|features|selection|measurements|colors, where, limit (default 20, max 50)}:
    lists matching elements with their values (no change to the view). Use it to look before you act.
- undo {steps}, redo {steps}
- sew {tolerance} (open surfaces / meshes), align {method: bestfit|faces|reset, target: 0|1|2 (②|③|④) or null (all),
    datum_mode: priority|average, pad_radius} (compared models ②③④; faces = best fit on the selected faces of ①)
- compare {opacity 0..1, split: single|lr2|tb2|..., visible: [true, false, ...] (②③④), edges (draw edges of ②③④), base_edges (split view: overlay the edges of ① on the ②③④ panes; true also hides the edges of ②③④),
    model_visible (①), model_color "#rrggbb" (①), colors: ["#rrggbb", ...] (②③④), panes: [model per pane, 0 = ①, 1..3 = ②③④]}
- save: export the model with the current colors and hidden parts (a download button appears in the chat)
- screenshot {label}: save the viewer as it looks now as a PNG (a download button appears in the chat; the main AI gets the
    list when the viewer closes, for reports). Set up the view first (view, fit, analysis, ...); label says what it shows
- normals {mode: flip|unify}: flip = reverse the front / back of the selected faces of ① (parts = all their faces);
    unify = make neighboring faces of ① face the same way (the selected faces keep their direction; with nothing selected,
    closed shapes face outward and open ones follow the larger area). Saving writes the reversed faces
- back_faces {on}: color the back sides of faces (shows which way the normals face)

Settings of the panels (every field is optional; fields you leave out keep their current value, shown in state.settings):
- zebra {show (default true: switch the display to zebra), light: dome|cylinder|plane, orientation: horizontal|vertical (stripe
    direction of cylinder / plane lights), pitch (spacing of the light tubes of cylinder / plane lights in model units, from the base
    tube), dome_pitch_deg (stripe spacing of the dome in degrees), width (bright part 0.05..0.95), rot_x_deg, rot_y_deg,
    rot_z_deg (turn the light), plane_base [x, y, z] (base point of the plane light), plane_offset [dx, dy, dz] (plane light position
    from the base point), plane_anchor: center|bottom, tube_length, plane_width, plane_height, view_fixed, show_lights, gloss, soft,
    softness 0.05..1, frozen (freeze the reflection), base_lines, base_line_color, line_width, reset_light (back to the default placement)}
    Coordinates: with view_fixed false (fixed to the model) the axes of rot_* and plane_offset are the world X, Y, Z, and with no
    rotation a plane light faces the model from the -Y side (its default plane_offset is [0, -d, 0]). With view_fixed true the axes are the
    screen right, up and toward you. So "a plane light at Y = -1000 from the origin" = {light: plane, view_fixed: false, plane_base: [0, 0, 0],
    plane_offset: [0, -1000, 0], rot_x_deg: 0, rot_y_deg: 0, rot_z_deg: 0}.
- curvature {kind: mean|gauss|k1|k2|absmax, smooth_radius (fit radius that smooths scan noise / FEM node roughness, about 3 to 8 for
    scans; 0 = the loaded values), range: {min, max} or "auto", linked (keep min = -max), diff (true = the curvature of ②③④
    minus that of the matching surface of ①, ① gray; false = each model's own)}: shows the curvature map
- deviation {tolerance (±), range: {min, max} or "auto", linked}: shows the deviation map of ②③④
- panel_check {kind (required): gauge|stoning, length, width (stone width, 0 = line), direction: auto|x|y|z|line,
    line_direction [x, y, z] (with direction line), side: low|high|both (stoning), reference: shape|deviation,
    selected_only (compute only on the selected faces of ① and the same area of ②③④), edge_shrink, smooth_radius (radius of
    the surface fit at each read point, same fit as the curvature smooth_radius; smooths FEM node roughness / scan noise; 0 = auto),
    threshold (± green band),
    range: {min, max} or "auto"}: shows the 3-point gauge / stoning map and starts computing it (a result for the same settings is reused)
- colormap {out_of_range (color values outside the range), over_color, under_color, zebra_overlay: off|stripes|lines (zebra over the
    color map), value_pins (click shows a value label), value_region, value_linked, clear_value_labels}
- selection_settings {hole_angle_deg (holes grouped as the same direction), hole_size_tol (number, or null = off),
    connected_angle_deg (largest bend for connected faces, or null = off), box_mode: off|window|crossing (drag-box selection)}
- display {diff (added / removed material of compare_with), sidebar (left panel), align_panel (alignment settings)}
- save_view {name} / delete_view {name}: save the current view and zebra settings under a name / delete one

Every number, on/off switch and choice in the viewer's toolbar and panels can be set with the operations above. Before telling the
user that something cannot be done, look for a matching operation and field here (positions, sizes, angles, colors, counts, ranges).
Only things that need a click on a point of the model (pivot, datum points, the 2 points of a gauge line) are left to the user: then open
the mode and tell the user what to click. If a field is ignored, the results say why; fix it and try again.
Do only what was asked: when the user asks to change a setting, change that setting and do not also select, hide or move things.

Keep 'reply' short (1-3 sentences). Report numbers from the results, never invent them."""


def _clip(text: Any, limit: int) -> str:
    s = text if isinstance(text, str) else ("" if text is None else str(text))
    return s if len(s) <= limit else s[: limit - 1] + "…"


def normalize_log(raw: Any) -> list[dict[str, str]]:
    """ブラウザから来たやり取り（[{role: user|ai|result, text}]）を確かめ、上限に収める（古いものから捨てる）。"""
    out: list[dict[str, str]] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        role = item.get("role")
        if role not in ("user", "ai", "result"):
            continue
        text = _clip(item.get("text"), MAX_ENTRY_CHARS).strip()
        if text:
            out.append({"role": role, "text": text})
    # 最後の利用者の指示（今こなしている指示）は必ず残す。手を重ねると結果（query の一覧等）で上限を超え、
    # 古いものから捨てると今の指示まで消えて、AI が何を頼まれたか分からなくなる（前の指示と取り違える）ため。
    pin = max((i for i, item in enumerate(out) if item["role"] == "user"), default=None)
    budget_chars = MAX_LOG_CHARS - (len(out[pin]["text"]) if pin is not None else 0)
    budget_entries = MAX_LOG_ENTRIES - (1 if pin is not None else 0)
    kept_idx: list[int] = []
    total = 0
    full = False
    for idx in range(len(out) - 1, -1, -1):
        if idx == pin:
            kept_idx.append(idx)
            continue
        if full:
            if pin is None or idx < pin:
                break
            continue
        n = len(out[idx]["text"])
        others = len(kept_idx) - (1 if pin is not None and pin in kept_idx else 0)
        if (total + n > budget_chars or others >= budget_entries) and (kept_idx or pin is not None):
            full = True
            if pin is None or idx < pin:
                break
            continue
        total += n
        kept_idx.append(idx)
    kept_idx.reverse()
    kept: list[dict[str, str]] = []
    for k, idx in enumerate(kept_idx):
        kept.append(out[idx])
        # 今の指示の直後の手を捨てたら、捨てたことを書いておく（結果の番号が飛んで見えるため）。
        if idx == pin and k + 1 < len(kept_idx) and kept_idx[k + 1] != idx + 1:
            kept.append({"role": "result", "text": "(the earlier steps for this request were omitted to save space)"})
    # 先頭が利用者の発言になるまで捨てる（前の指示への返事・結果だけでは文脈が分からない）。
    while kept and kept[0]["role"] != "user":
        kept.pop(0)
    return kept


def context_text(raw: Any) -> str:
    """ブラウザが作ったモデルの概要と今の状態（dict）を、LLM に見せる JSON にする（長すぎたら切る）。"""
    if not isinstance(raw, dict):
        return "{}"

    def dump(obj: Any) -> str:
        return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))

    text = dump(raw)
    if len(text) <= MAX_CONTEXT_CHARS:
        return text
    # 長すぎたら、まずモデルの概要の一覧（部品・穴のまとまり等）を後ろから半分ずつ削る。今の状態（state: 選択・設定）は
    # 手を重ねるときに一番要るので削らず、JSON の形も保つ。
    ctx = json.loads(text)
    model = ctx.get("model")
    if isinstance(model, dict):
        omitted: dict[str, int] = {}
        while len(dump(ctx)) > MAX_CONTEXT_CHARS:
            lists = [(k, v) for k, v in model.items() if isinstance(v, list) and len(v) > 3]
            if not lists:
                break
            key, items = max(lists, key=lambda kv: len(dump(kv[1])))
            keep = len(items) // 2
            omitted[key] = omitted.get(key, 0) + len(items) - keep
            model[key] = items[:keep]
            model["omitted"] = {k: f"{n} more (use query)" for k, n in omitted.items()}
        text = dump(ctx)
        if len(text) <= MAX_CONTEXT_CHARS:
            return text
    # それでも長ければ、状態を先に置いてから切る（切れるのはモデルの概要の側）。
    ordered = {"state": ctx.get("state"), **{k: v for k, v in ctx.items() if k != "state"}} if "state" in ctx else ctx
    return dump(ordered)[:MAX_CONTEXT_CHARS] + " …(truncated)"


def build_messages(log: list[dict[str, str]], context: str) -> list[dict[str, str]]:
    """LLM に渡すメッセージ（role・content の dict の並び。呼ぶ側で LangChain のメッセージにする）。

    やり取りは user / assistant を交互に並べる。結果（result）はブラウザが当てた操作の報告なので、
    利用者の発言と同じ側（user）に「Results of your actions」として置く。続けて並ぶ同じ側の発言はまとめる。
    """
    messages: list[dict[str, str]] = [{"role": "system", "content": SYSTEM_PROMPT}]
    turns: list[dict[str, str]] = []
    for item in log:
        role = "assistant" if item["role"] == "ai" else "user"
        text = item["text"] if item["role"] != "result" else "Results of your actions:\n" + item["text"]
        if item["role"] == "user":
            text = "User: " + text
        if turns and turns[-1]["role"] == role:
            turns[-1]["content"] += "\n\n" + text
        else:
            turns.append({"role": role, "content": text})
    if not turns or turns[0]["role"] != "user":
        turns.insert(0, {"role": "user", "content": "User: (no request)"})
    # 今のモデルと状態は最後の発言（利用者側）に 1 回だけ添える（前の手の後の状態を見て次を決めるため。
    # 2 回添えると、大きな概要でコンテキストを無駄に使う）。
    if turns[-1]["role"] == "user":
        turns[-1]["content"] += "\n\nCurrent viewer context (JSON):\n" + context
    else:
        # 最後が AI の返事（結果の無い done=false 等）なら、続けるよう促す。
        turns.append({"role": "user", "content": "Continue.\n\nCurrent viewer context (JSON):\n" + context})
    messages.extend(turns)
    return messages


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        return None
    return float(v)


def _int(v: Any) -> int | None:
    n = _num(v)
    if n is None or n != int(n):
        return None
    return int(n)


def _strs(v: Any) -> list[str] | None:
    if isinstance(v, str):
        v = [v]
    if not isinstance(v, list):
        return None
    out = [str(x).strip()[:200] for x in v if isinstance(x, (str, int, float)) and not isinstance(x, bool) and str(x).strip()]
    return out[:200] or None


def _dir(v: Any) -> dict[str, Any] | None:
    """向きの条件（{dir, tol_deg}。dir だけ・"+Z" だけ・[x, y, z] だけでもよい）。"""
    if isinstance(v, (str, list)):
        v = {"dir": v}
    if not isinstance(v, dict):
        return None
    d = v.get("dir")
    if isinstance(d, str):
        d = d.strip()
        if not _DIR_TEXT.match(d):
            return None
        d = d.upper()
        if d[0] not in "+-":
            d = "+" + d
    elif isinstance(d, list) and len(d) == 3 and all(_num(x) is not None for x in d):
        if math.hypot(*[float(x) for x in d]) <= 1e-12:
            return None
        d = [float(x) for x in d]
    else:
        return None
    out: dict[str, Any] = {"dir": d}
    tol = _num(v.get("tol_deg"))
    if tol is not None:
        out["tol_deg"] = max(0.0, min(90.0, tol))
    return out


def _range(v: Any) -> dict[str, float] | None:
    """範囲の条件（{min, max}。数だけならその値の ±0.5%（最小 1e-6））。

    min・max のどちらかが数でなければ使えない（片方だけ捨てると範囲が広がり、選ぶつもりの無い要素まで選ぶため）。
    """
    n = _num(v)
    if n is not None:
        pad = max(abs(n) * 0.005, 1e-6)
        return {"min": n - pad, "max": n + pad}
    if not isinstance(v, dict):
        return None
    if any(k in v and v[k] is not None and _num(v[k]) is None for k in ("min", "max")):
        return None
    out = {k: x for k in ("min", "max") if (x := _num(v.get(k))) is not None}
    return out or None


# where の型ごとの、正しい書き方（使えない条件を AI へ返すときに添える）。
_WHERE_HINTS: dict[str, str] = {
    "strs": 'a list of strings, e.g. ["CYLINDER"]',
    "range": "{min, max} with numbers in model units",
    "dir": '{dir: "+Z" or [x, y, z], tol_deg}',
    "str": "a string",
    "bool": "true or false",
    "ints": "a list of element IDs (0 or more)",
    "int": "a whole number of 1 or more",
}


def _where_checked(v: Any) -> tuple[dict[str, Any] | None, list[str]]:
    """where（要素を選ぶ条件）を確かめる。

    Returns:
        (使える条件, 使えなかった条件の説明)。where が dict でなければ (None, [説明])。
        使えない条件を黙って捨てると条件が広がり、選ぶつもりの無い要素まで選んで隠す・色を塗るので、
        呼ぶ側（validate_actions）は説明が 1 つでもあればその操作ごと捨てる。
    """
    if not isinstance(v, dict):
        return None, [f"where={_clip(json.dumps(v, ensure_ascii=False), 80)} must be an object of conditions"]
    problems = [
        f"unknown condition {key!r} (conditions: {', '.join(_WHERE_KEYS)})" for key in v if key not in _WHERE_KEYS
    ]
    out = _where(v)
    for key, kind in _WHERE_KEYS.items():
        if key in v and v[key] is not None and key not in out:
            problems.append(f"{key}={_clip(json.dumps(v[key], ensure_ascii=False), 80)} must be {_WHERE_HINTS[kind]}")
    return out, problems


def _where(v: Any) -> dict[str, Any] | None:
    if not isinstance(v, dict):
        return None
    out: dict[str, Any] = {}
    for key, kind in _WHERE_KEYS.items():
        if key not in v:
            continue
        x = v[key]
        val: Any
        if kind == "strs":
            val = _strs(x)
        elif kind == "range":
            val = _range(x)
        elif kind == "dir":
            val = _dir(x)
        elif kind == "str":
            val = _clip(x, 200).strip() if isinstance(x, (str, int, float)) and not isinstance(x, bool) else None
        elif kind == "bool":
            val = x if isinstance(x, bool) else None
        elif kind == "ints":
            items = x if isinstance(x, list) else [x]
            val = [i for i in (_int(y) for y in items) if i is not None and i >= 0][:5000] or None
        else:  # int
            i = _int(x)
            val = i if i is not None and i > 0 else None
        if val is not None and val != "":
            out[key] = val
    return out


def _items(v: Any) -> list[dict[str, Any]] | None:
    if not isinstance(v, list):
        return None
    out = []
    for x in v[:10]:
        if isinstance(x, dict) and x.get("kind") in KINDS and (i := _int(x.get("id"))) is not None and i >= 0:
            out.append({"kind": x["kind"], "id": i})
    return out or None


def _arg(kind: str, v: Any) -> Any:
    """引数 1 つを確かめた値（使えなければ None）。"""
    if kind in _ENUMS:
        s = v.strip() if isinstance(v, str) else v
        if isinstance(s, str):
            # LLM が大文字・小文字を取り違えても通す（列挙の値は小文字。measure の pointEdge だけ大文字を含む）。
            for option in _ENUMS[kind]:
                if option.lower() == s.lower():
                    return option
        return None
    if kind == "measure_or_null":
        return None if v is None else _arg("measure", v)
    if kind == "bool":
        return v if isinstance(v, bool) else None
    if kind == "num":
        return _num(v)
    if kind == "int":
        i = _int(v)
        return i if i is not None and i > 0 else None
    if kind == "int_or_null":
        i = _int(v)
        return i if i is not None and i >= 0 else None
    if kind == "str":
        # 空の文字列は使えない（saved_view の name="" は部分一致ですべての保存した設定に合い、別の設定を当ててしまう）。
        s = _clip(v, 200).strip() if isinstance(v, (str, int, float)) and not isinstance(v, bool) else ""
        return s or None
    if kind == "strs":
        return _strs(v)
    if kind == "bools":
        return [bool(x) for x in v[:3]] if isinstance(v, list) and all(isinstance(x, bool) for x in v[:3]) else None
    if kind == "where":
        return _where(v)
    if kind == "items":
        return _items(v)
    if kind == "vec3":
        if isinstance(v, dict):
            v = [v.get("x"), v.get("y"), v.get("z")]
        return [float(x) for x in v] if isinstance(v, list) and len(v) == 3 and all(_num(x) is not None for x in v) else None
    if kind == "num_or_null":
        return _num(v)
    if kind == "range_auto":
        # "auto" = 値の分布から自動で決める。範囲は {min, max}（片方だけなら、もう片方は今の値のまま）。
        if isinstance(v, str) and v.strip().lower() == "auto":
            return "auto"
        if isinstance(v, dict):
            out = {k: x for k in ("min", "max") if (x := _num(v.get(k))) is not None}
            return out or None
        if isinstance(v, list) and len(v) == 2 and all(_num(x) is not None for x in v):
            return {"min": float(v[0]), "max": float(v[1])}
        return None
    if kind == "ints":
        items = v if isinstance(v, list) else None
        if items is None:
            return None
        out_i = [i for i in (_int(x) for x in items) if i is not None and i >= 0]
        return out_i[:10] or None
    return None


def validate_actions(raw: Any) -> tuple[list[dict[str, Any]], list[str]]:
    """LLM が返した操作の並びを確かめる。

    Returns:
        (受け付けた操作, 捨てた操作の理由)。知らない操作・必須の引数が無い操作は捨て、知らない引数・型の違う引数は外す。
    """
    actions: list[dict[str, Any]] = []
    dropped: list[str] = []
    items = raw if isinstance(raw, list) else ([raw] if isinstance(raw, dict) else [])
    for i, item in enumerate(items):
        if len(actions) >= MAX_ACTIONS_PER_STEP:
            dropped.append(f"#{i + 1}: more than {MAX_ACTIONS_PER_STEP} actions in one step")
            continue
        if not isinstance(item, dict):
            dropped.append(f"#{i + 1}: not an object")
            continue
        op = item.get("op")
        if not isinstance(op, str) or op.strip() not in _OPS:
            dropped.append(f"#{i + 1}: unknown op {op!r}")
            continue
        op = op.strip()
        spec = _OPS[op]
        out: dict[str, Any] = {"op": op}
        # 引数を "args" の下に入れてくるモデルもあるので、その中も見る。
        src = {**(item.get("args") if isinstance(item.get("args"), dict) else {}), **item}
        bad_where: list[str] = []
        for key, kind in spec.items():
            if key not in src:
                continue
            if kind == "where":
                if src[key] is None:
                    continue
                where, bad_where = _where_checked(src[key])
                if not bad_where and where is not None:
                    out[key] = where
                continue
            val = _arg(kind, src[key])
            if val is not None:
                out[key] = val
            elif kind in ("int_or_null", "measure_or_null", "num_or_null") and src[key] is None:
                out[key] = None
            else:
                dropped.append(f"#{i + 1} {op}: ignored {key}={_clip(json.dumps(src[key], ensure_ascii=False), 80)} (wrong type or value)")
        # 知らない項目は黙って捨てず、AI へ返す（別の名前の項目で設定し直せるように）。
        unknown = [k for k in src if k not in spec and k not in ("op", "args")]
        if unknown:
            dropped.append(f"#{i + 1} {op}: ignored unknown field(s) {', '.join(unknown[:8])} (fields of {op}: {', '.join(spec) or 'none'})")
        if bad_where:
            # 条件の一部だけを捨てて当てると、選ぶ範囲が広がる（全部の面を選んで隠す等）。操作ごと捨てて直させる。
            dropped.append(f"#{i + 1} {op}: not run because of the where condition: {'; '.join(bad_where[:6])}. Fix it and try again.")
            continue
        if op in ("select", "select_all", "set_mode") and "kind" not in out:
            dropped.append(f"#{i + 1} {op}: 'kind' is required ({'|'.join(KINDS)})")
            continue
        if op == "view" and "name" not in out:
            dropped.append(f"#{i + 1} view: 'name' must be one of {'|'.join(VIEWS)}")
            continue
        if op == "analysis" and "mode" not in out:
            dropped.append(f"#{i + 1} analysis: 'mode' must be one of {'|'.join(ANALYSIS_MODES)}")
            continue
        if op == "measure" and "tool" not in out:
            dropped.append(f"#{i + 1} measure: 'tool' must be one of {'|'.join(MEASURE_TOOLS)}")
            continue
        if op == "query" and "target" not in out:
            dropped.append(f"#{i + 1} query: 'target' must be one of {'|'.join(QUERY_TARGETS)}")
            continue
        if op == "color" and "color" not in out:
            dropped.append(f"#{i + 1} color: 'color' is required")
            continue
        if op == "rotate" and "deg" not in out:
            dropped.append(f"#{i + 1} rotate: 'deg' is required")
            continue
        if op in ("saved_view", "save_view", "delete_view") and "name" not in out:
            dropped.append(f"#{i + 1} {op}: 'name' is required")
            continue
        if op == "panel_check" and "kind" not in out:
            dropped.append(f"#{i + 1} panel_check: 'kind' must be gauge or stoning")
            continue
        if op == "normals" and "mode" not in out:
            dropped.append(f"#{i + 1} normals: 'mode' must be flip or unify")
            continue
        if op == "back_faces" and "on" not in out:
            dropped.append(f"#{i + 1} back_faces: 'on' must be true or false")
            continue
        actions.append(out)
    return actions, dropped


def _json_in_text(text: str) -> dict[str, Any] | None:
    """関数を呼ばずに本文に JSON を書いてきたときの救済（最初の { から最後の } まで）。"""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        obj = json.loads(text[start : end + 1])
    except ValueError:
        return None
    return obj if isinstance(obj, dict) else None


def parse_step(tool_calls: list[dict[str, Any]] | None, content: Any) -> dict[str, Any]:
    """LLM の応答（tool_calls と本文）から、ブラウザへ返す 1 手（actions・reply・done・dropped）を作る。

    関数を複数回呼んでいたら、操作はつなげ、返事は最後のものを使い、done はどれか 1 つでも false なら false。
    関数を呼ばずに本文だけ返したときは、本文の JSON を読み、それも無ければ本文を返事として終える。
    """
    calls = [c for c in (tool_calls or []) if isinstance(c, dict)]
    args_list = [c.get("args") if isinstance(c.get("args"), dict) else {} for c in calls]
    text = content if isinstance(content, str) else ""
    if not args_list:
        obj = _json_in_text(text) if text else None
        if obj is not None and ("actions" in obj or "reply" in obj):
            args_list = [obj]
        else:
            reply = _clip(re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip(), MAX_REPLY_CHARS)
            return {"actions": [], "reply": reply, "done": True, "dropped": []}
    actions: list[dict[str, Any]] = []
    dropped: list[str] = []
    reply = ""
    done = True
    # 操作ごと捨てたものがあるか（引数を 1 つ外しただけのものは数えない）。
    whole_dropped = False
    for args in args_list:
        raw = args.get("actions")
        acts, drops = validate_actions(raw)
        n_raw = len(raw) if isinstance(raw, list) else (1 if isinstance(raw, dict) else 0)
        if n_raw > len(acts):
            whole_dropped = True
        actions.extend(acts)
        dropped.extend(drops)
        if isinstance(args.get("reply"), str) and args["reply"].strip():
            reply = args["reply"].strip()
        if args.get("done") is False:
            done = False
    if len(actions) > MAX_ACTIONS_PER_STEP:
        dropped.append(f"more than {MAX_ACTIONS_PER_STEP} actions in one step: the rest were not run")
        whole_dropped = True
        actions = actions[:MAX_ACTIONS_PER_STEP]
    if whole_dropped:
        # 頼んだ操作が当てられずに終わると、AI は済んだつもりのまま利用者へ報告する。捨てた理由（dropped）を見て
        # 直せるよう、もう 1 手続けさせる（繰り返しても ai_max_rounds で止まる）。
        done = False
    elif not actions:
        # 操作が 1 つも無いのに続けるのは、同じ手を繰り返すもとなので終える（質問か報告のはず）。
        done = True
    return {"actions": actions, "reply": _clip(reply, MAX_REPLY_CHARS), "done": done, "dropped": dropped}
