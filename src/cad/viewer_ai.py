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
MEASURE_TOOLS = ("radius", "distance", "pointEdge", "planes", "arc3")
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
    "align": {"method": "align"},
    "compare": {"opacity": "num", "split": "split", "visible": "bools"},
    "save": {},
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
                        "items": {
                            "type": "object",
                            "properties": {"op": {"type": "string", "enum": list(_OPS)}},
                            "required": ["op"],
                        },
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
- analysis {mode: normal|zebra|curvature|deviation|gauge|stoning, curvature: mean|gauss|k1|k2|absmax}
- saved_view {name} (a saved zebra view setting)
- measure {tool: radius|distance|pointEdge|planes, items: [{kind, id}]} (no items = the current selection; radius: 1 cylinder /
    sphere / cone / torus face or circle edge; distance: 2 vertices (or elements, measured between their centers); pointEdge:
    a vertex then an edge; planes: 2 planar faces -> distance if parallel, else the angle). The values come back as results.
- measure_mode {tool or null}: let the user measure by clicking (for points on surfaces, which you cannot pick); clear_measurements
- query {target: faces|edges|vertices|parts|holes|outers|features|selection|measurements|colors, where, limit (default 20, max 50)}:
    lists matching elements with their values (no change to the view). Use it to look before you act.
- undo {steps}, redo {steps}
- sew {tolerance} (open surfaces / meshes), align {method: bestfit|faces|reset} (compared models ②③④; faces = best fit on the
    selected faces of ①), compare {opacity 0..1, split: single|lr2|tb2|..., visible: [true, false, ...]}
- save: export the model with the current colors and hidden parts (a download button appears in the chat)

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
    out = out[-MAX_LOG_ENTRIES:]
    total = 0
    kept: list[dict[str, str]] = []
    for item in reversed(out):
        total += len(item["text"])
        if total > MAX_LOG_CHARS and kept:
            break
        kept.append(item)
    kept.reverse()
    # 最初の利用者の指示まで捨ててしまったら、残っている最初の利用者の発言から始める（結果だけでは文脈が分からない）。
    while kept and kept[0]["role"] == "result":
        kept.pop(0)
    return kept


def context_text(raw: Any) -> str:
    """ブラウザが作ったモデルの概要と今の状態（dict）を、LLM に見せる JSON にする（長すぎたら切る）。"""
    if not isinstance(raw, dict):
        return "{}"
    text = json.dumps(raw, ensure_ascii=False, separators=(",", ":"))
    if len(text) > MAX_CONTEXT_CHARS:
        text = text[:MAX_CONTEXT_CHARS] + " …(truncated)"
    return text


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
    # 今のモデルと状態は最後の利用者側の発言に添える（前の手の後の状態を見て次を決めるため）。
    last_user = max(i for i, t in enumerate(turns) if t["role"] == "user")
    turns[last_user]["content"] += "\n\nCurrent viewer context (JSON):\n" + context
    if turns[-1]["role"] != "user":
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
    """範囲の条件（{min, max}。数だけならその値の ±0.5%（最小 1e-6））。"""
    n = _num(v)
    if n is not None:
        pad = max(abs(n) * 0.005, 1e-6)
        return {"min": n - pad, "max": n + pad}
    if not isinstance(v, dict):
        return None
    out = {k: x for k in ("min", "max") if (x := _num(v.get(k))) is not None}
    return out or None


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
        return _clip(v, 200).strip() if isinstance(v, (str, int, float)) and not isinstance(v, bool) else None
    if kind == "strs":
        return _strs(v)
    if kind == "bools":
        return [bool(x) for x in v[:3]] if isinstance(v, list) and all(isinstance(x, bool) for x in v[:3]) else None
    if kind == "where":
        return _where(v)
    if kind == "items":
        return _items(v)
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
        for key, kind in spec.items():
            if key not in src:
                continue
            val = _arg(kind, src[key])
            if val is not None:
                out[key] = val
            elif kind in ("int_or_null", "measure_or_null") and src[key] is None:
                out[key] = None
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
            dropped.append(f"#{i + 1} measure: 'tool' must be one of radius|distance|pointEdge|planes")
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
        if op == "saved_view" and "name" not in out:
            dropped.append(f"#{i + 1} saved_view: 'name' is required")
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
    for args in args_list:
        acts, drops = validate_actions(args.get("actions"))
        actions.extend(acts)
        dropped.extend(drops)
        if isinstance(args.get("reply"), str) and args["reply"].strip():
            reply = args["reply"].strip()
        if args.get("done") is False:
            done = False
    actions = actions[:MAX_ACTIONS_PER_STEP]
    # 操作が 1 つも無いのに続けるのは、同じ手を繰り返すもとなので終える（質問か報告のはず）。
    if not actions:
        done = True
    return {"actions": actions, "reply": _clip(reply, MAX_REPLY_CHARS), "done": done, "dropped": dropped}
