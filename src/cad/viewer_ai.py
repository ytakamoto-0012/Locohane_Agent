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
from pathlib import Path
from typing import Any

# 1 回の手で受け付ける操作の数の上限（これを超えた分は捨てる）。
MAX_ACTIONS_PER_STEP = 24
# ブラウザから受け取るやり取りの 1 件の文字数の上限（おかしな入力に備えるだけ。ツールの結果は 1 回 8000 文字までで、
# 1 手で複数呼べば 1 件にまとまる）。やり取り全体の長さは、サブエージェントと同じ圧縮（context_compaction）で収める。
MAX_ENTRY_CHARS = 200000
# モデルの概要（ブラウザが作る JSON）の文字数の上限。
MAX_CONTEXT_CHARS = 16000
# 操作の引数のうち長い文（メインの AI への依頼・ファイルのパス）の文字数の上限。
MAX_TEXT_CHARS = 4000
# 利用者への返事の文字数の上限。
MAX_REPLY_CHARS = 2000
# AI が撮ったスクリーンショットを次の手番に画像として見せる枚数の上限（直前の結果のうち新しいもの）。
MAX_SCREENSHOT_IMAGES = 3
# 結果の行のうち、スクリーンショットを撮った行（frontend の CadViewerBar.tsx が書く "N: saved screenshot @N"）。
_SCREENSHOT_RESULT = re.compile(r"saved screenshot (\S+)")
# 結果の行のうち、ツールを呼んだ行（src/tools/cad_viewer.py の _found_line が書く "tool 名前 {引数}: 結果"）。
_TOOL_RESULT = re.compile(r"^tool (\S+) ", re.M)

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
    "normals": {"mode": "normals_mode", "models": "ints"},
    "back_faces": {"on": "bool"},
    # モデルの並び（① ② ③ ④）を変えて開き直す（order[k] = 新しい k 番目に置く今のモデル。0 = ①、1..3 = ②③④。
    # ① との入れ替えは右のパネルの「① にする」と同じ）。開き直すので並びの最後に置く。
    "reorder_models": {"order": "ints"},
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
        "gloss_light_deg": "num",
        "gloss_light_tilt_deg": "num",
        "gloss_diffuse": "num",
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
    # 別のモデル（形を変えて書き出した新しいファイル等）を同じビューアで開き直す。読み込みは backend が済ませてから
    # 開き直す（src/tools/cad_viewer.py の _prepare_open_model）。並びの最後に置く（後ろの操作は当てない）。
    "open_model": {"path": "text", "compare": "bool"},
    # メインの AI への引き継ぎを利用者に提案する（ビューアは閉じない。利用者がカードの「引き継いで閉じる」を押したら、
    # message を選択・測った値と一緒に渡す）。並びの最後に置く（後ろの操作は当てない）。
    "handoff": {"message": "text"},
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
        "text": {"type": "string"},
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
    "reorder_models": ("order",),
    "open_model": ("path", "compare"),
    "handoff": ("message",),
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


# システムの指示（system_prompt/cad_viewer_ai.md）と、検索のツールを持たせるときに後ろへ足す説明
# （system_prompt/cad_viewer_ai_tools.md。{{tools}}・{{workdir}}・{{model_path}}・{{knowledge}}・{{write}} を差し込む）。
# [paths] system_prompt_path と同じフォルダにあればそれを、無ければ同梱のものを使う（src/memory_review.py と同じ）。
# 調整した文面がすぐ効くよう、呼ぶたびに読む。
SYSTEM_PROMPT_FILE = "cad_viewer_ai.md"
TOOLS_PROMPT_FILE = "cad_viewer_ai_tools.md"
_BUNDLED_PROMPT_DIR = Path(__file__).resolve().parent.parent.parent / "system_prompt"


def _prompt_text(name: str, config: Any = None) -> str:
    """system_prompt/ のプロンプトの文面（[paths] system_prompt_path のフォルダ優先、無ければ同梱のもの）。"""
    prompt_path = getattr(config, "system_prompt_path", None) if config is not None else None
    path = Path(prompt_path).parent / name if prompt_path else None
    if path is None or not path.is_file():
        path = _BUNDLED_PROMPT_DIR / name
    return path.read_text(encoding="utf-8")


def system_prompt(config: Any = None) -> str:
    """ビューアの AI のシステムの指示（system_prompt/cad_viewer_ai.md）。"""
    return _prompt_text(SYSTEM_PROMPT_FILE, config).rstrip("\n")


# Write / Edit を持たせるときに {{write}} へ入れる説明（書ける場所と、計画の承認が要ること）。
_WRITE_NOTE = (
    "- Write / Edit create or change text files (a report, a CSV of measured values, notes, a script, ...). They write only "
    "under the working directory (a relative path goes to this session's temporary folder). The 3D model shown in the viewer "
    "does not change by writing files: open the new file with open_model.\n"
)


# コードを実行できるとき（execute_python_code を持たせるとき）に {{edit}} へ入れる、形の変え方の説明。
_EDIT_NOTE = (
    "- Changing the shape of the model (holes, fillets, cuts, added bosses, sizes, ...): do it here yourself, in these steps.\n"
    "  1. If a size the change needs was not given, ask the user for it in 'reply' (done true) instead of guessing. If the model should "
    "match images (photos, a video), do not judge or guess sizes by looking at them: measure them with the skill for it, make the "
    "model from the measurement, and check it with the skill that compares a model with images.\n"
    "  2. Get the numbers of the elements it is about with query (target selection: id, center, normal, radius, ...).\n"
    "  3. Run execute_python_code with CadQuery: read the model shown now (cq.importers.importStep / importBrep; face i of the viewer is "
    "shape.faces().vals()[i] in the same order, edges likewise; check that its center matches the queried one before using it), make the "
    "change, and export it to a NEW file in the working directory (e.g. part_v2.step). Never write over the model shown now.\n"
    "  4. Use open_model with that file and compare true. The viewer reopens with it, and this conversation goes on.\n"
    "  5. Read 'check' and 'diff' in the result (volume added / removed, holes before / after, warnings) before saying the change is "
    "done. If it is not what was asked, start again from the previous file, at most twice; then tell the user what is wrong.\n"
    "  A mesh (STL) has no CadQuery faces: change it as triangles in the code, and use compare false.\n"
)
# コードを実行できないとき。
_NO_EDIT_NOTE = (
    "- Changing the shape of the model (holes, fillets, sizes, ...) is the main assistant's work: select the elements it is about, "
    "then use handoff with the request.\n"
)


# スキルを持たせるときに {{skills}} へ入れる説明（一覧はこの後ろに続ける）。
_MEMORY_NOTE = (
    "- Memory (the same persistent memory as the main assistant): when a request depends on how this user likes things "
    "(their usual display, colors, views, light, tolerances, report format, ...) or says 'as usual' / 'like last time', "
    "call search_memory first and follow what you find (read_memory for the full text). When the user asks you to remember "
    "something, or states a lasting preference for the viewer, save it with create_memory (or update_memory if a matching "
    "memory exists); say in 'reply' what you saved.\n"
)

_MCP_NOTE = (
    "- Tools named mcp__<server>__<tool> come from external systems connected for this viewer (for example a CAD system). "
    "Use them when the request is about that system (their descriptions say what they do); their results come back like "
    "the other tools.\n"
)

_SKILLS_NOTE = (
    "- Skills: procedures (and scripts) for tasks. When one fits the request, read it with read_skill first and follow it "
    "(read_skill_file / run_script as it says). For a script that takes minutes, use run_script_background: you get its result when it "
    "has finished, also after a long time. Available skills:\n"
)


def tools_note(
    tool_names: list[str], workdir: str, model_path: str, collections: str, config: Any = None, skills: str = "", chat: str = ""
) -> str:
    """ツール（検索・書き込み）を持たせるときにシステムの指示へ足す説明（system_prompt/cad_viewer_ai_tools.md。tool_names が空なら空文字）。

    Args:
        tool_names: 持たせるツールの名前（Read・Glob・Grep・Write・Edit・search_documents 等）。
        workdir: 今の作業ディレクトリ。
        model_path: ビューアに出しているモデルのファイル（分からなければ空）。
        collections: ナレッジのコレクションの一覧（ナレッジを使わないなら空）。
        config: アプリの設定（[paths] system_prompt_path のフォルダのプロンプトを使うため。無ければ同梱のもの）。
        skills: 使えるスキルの一覧（"- 名前: 説明" の行。無ければ空）。
        chat: ビューアを開く前のチャットの内容（chat_note。無ければ空）。
    """
    if not tool_names:
        return ""
    knowledge = (
        "- search_documents / search_document_paths search the knowledge (ingested internal documents) by meaning. "
        "Collections:\n" + "\n".join("  " + line for line in collections.splitlines()) + "\n"
        if collections
        else ""
    )
    write = _WRITE_NOTE if "Write" in tool_names or "Edit" in tool_names else ""
    memory = _MEMORY_NOTE if "search_memory" in tool_names else ""
    mcp = _MCP_NOTE if any(n.startswith("mcp__") for n in tool_names) else ""
    skill_text = (
        _SKILLS_NOTE + "\n".join("  " + line for line in skills.splitlines()) + "\n" if skills and "read_skill" in tool_names else ""
    )
    values = {
        "chat": chat,
        "tools": ", ".join(tool_names),
        "workdir": workdir,
        "model_path": model_path or "(unknown)",
        "knowledge": knowledge,
        "write": write,
        "edit": _EDIT_NOTE if "execute_python_code" in tool_names else _NO_EDIT_NOTE,
        "memory": memory,
        "mcp": mcp,
        "skills": skill_text,
    }
    text = _prompt_text(TOOLS_PROMPT_FILE, config)
    for key, value in values.items():
        text = text.replace("{{" + key + "}}", value)
    return "\n\n" + text.strip("\n") + "\n"


# チャットの内容として見せる量（最初の依頼と、新しいものから数件）。
_CHAT_TEXTS = 8
_CHAT_TEXT_CHARS = 600
_CHAT_FILES = 30


def chat_note(texts: list[str], uploads: list[str], measurements: list[str], topics: list[str], notes_path: str) -> str:
    """ビューアを開く前のチャットの内容（依頼・添付・画像からの測定・ノート）。ビューアの AI はメインの会話を見られないため。

    Args:
        texts: 利用者がチャットで書いた文（古い順）。
        uploads: 利用者が添付したファイルのパス。
        measurements: image-measure の測定の JSON のパス。
        topics: スレッド共有ノートの見出し。notes_path はそのファイル。
    """
    parts = []
    if texts:
        shown = texts if len(texts) <= _CHAT_TEXTS else [texts[0], *texts[1 - _CHAT_TEXTS :]]
        parts.append("- What the user wrote, oldest first:\n" + "\n".join(f"  - {_clip(' '.join(x.split()), _CHAT_TEXT_CHARS)}" for x in shown))
    if uploads:
        more = f"\n  - ... and {len(uploads) - _CHAT_FILES} more in the same folders" if len(uploads) > _CHAT_FILES else ""
        parts.append("- Files the user attached:\n" + "\n".join(f"  - {p}" for p in uploads[:_CHAT_FILES]) + more)
    if measurements:
        parts.append("- Sizes measured from images (JSON of image-measure):\n" + "\n".join(f"  - {p}" for p in measurements))
    if topics:
        parts.append(f"- Notes of the main assistant and its sub-agents, in {notes_path} (Read it if you need them): " + ", ".join(topics))
    if not parts:
        return ""
    return (
        "The conversation in the chat, for reference (the request in this panel comes first; what the notes say about sizes may be estimates):\n"
        + "\n".join(parts) + "\n"
    )


def _clip(text: Any, limit: int) -> str:
    s = text if isinstance(text, str) else ("" if text is None else str(text))
    return s if len(s) <= limit else s[: limit - 1] + "…"


def validate_log(raw: Any) -> list[dict[str, str]]:
    """ブラウザから来たやり取り（[{role: user|ai|result, text}]）を確かめる（1 件ずつ縮める）。

    件数は変えない（形の壊れた項目・空の発言は "(empty)" の結果に置き換える）。ブラウザは要約した先頭の件数
    （log_base）を自分のやり取りの位置で数えるので、ここで捨てると要約した範囲がずれる。
    """
    out: list[dict[str, str]] = []
    for item in raw if isinstance(raw, list) else []:
        role = item.get("role") if isinstance(item, dict) else None
        text = _clip(item.get("text"), MAX_ENTRY_CHARS).strip() if isinstance(item, dict) else ""
        if role not in ("user", "ai", "result") or not text:
            out.append({"role": "result", "text": "(empty)"})
            continue
        out.append({"role": role, "text": text})
    return out


def with_summary(entries: list[dict[str, str]], summary: str, covered: int) -> list[dict[str, str]]:
    """先頭の covered 件を要約（role "summary"。context_compaction で作ったもの）に置き換えたやり取り。"""
    return [{"role": "summary", "text": summary}, *entries[covered:]]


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


def latest_results_have_tool(log: list[dict[str, str]], name: str) -> bool:
    """直前の手（最後の AI の発言より後の結果）に、ツール name を呼んだ行があるか。"""
    last_ai = max((i for i, item in enumerate(log) if item["role"] == "ai"), default=-1)
    return any(name in _TOOL_RESULT.findall(item["text"]) for item in log[last_ai + 1 :] if item["role"] == "result")


def latest_screenshot_tokens(log: list[dict[str, str]]) -> list[str]:
    """直前の手（最後の AI の発言より後の結果）で撮ったスクリーンショットの @N（新しい MAX_SCREENSHOT_IMAGES 枚）。

    前の手番で撮ったものは見せてある（その後に視点を変えたなら古い）ので含めない。
    """
    last_ai = max((i for i, item in enumerate(log) if item["role"] == "ai"), default=-1)
    tokens: list[str] = []
    for item in log[last_ai + 1 :]:
        if item["role"] == "result":
            tokens.extend(_SCREENSHOT_RESULT.findall(item["text"]))
    return tokens[-MAX_SCREENSHOT_IMAGES:]


def build_messages(
    log: list[dict[str, str]],
    context: str,
    images: list[tuple[str, str]] | None = None,
    image_note: str = "",
    extra_system: str = "",
    config: Any = None,
) -> list[dict[str, Any]]:
    """LLM に渡すメッセージ（role・content の dict の並び。呼ぶ側で LangChain のメッセージにする）。

    やり取りは user / assistant を交互に並べる。結果（result）はブラウザが当てた操作の報告なので、
    利用者の発言と同じ側（user）に「Results of your actions」として置く。続けて並ぶ同じ側の発言はまとめる。

    Args:
        images: 最後の発言（利用者側）に添える画像（(説明, data URL) の並び。AI が直前に撮ったスクリーンショット）。
            あれば最後の発言の content を OpenAI 形式の text / image_url の並びにする。
        image_note: 画像を見せられなかったときに最後の発言へ足す一文。
        extra_system: システムの指示の後ろに足す説明（ツールの説明。tools_note）。
        config: アプリの設定（システムの指示の置き場。system_prompt）。
    """
    messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt(config) + extra_system}]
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
    if image_note:
        turns[-1]["content"] += "\n\n" + image_note
    if images:
        parts: list[dict[str, Any]] = [{"type": "text", "text": turns[-1]["content"]}]
        for caption, url in images:
            parts.append({"type": "text", "text": caption})
            parts.append({"type": "image_url", "image_url": {"url": url}})
        turns[-1] = {"role": "user", "content": parts}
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
    if kind == "text":
        # 長い文（メインの AI への依頼）・パス。str の上限で切ると別の意味・別のファイルになるため。
        return _clip(v, MAX_TEXT_CHARS).strip() or None if isinstance(v, str) else None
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
        if isinstance(op, str) and op.strip() == "close":
            # 以前あった操作。閉じるのは利用者だけなので、代わりの方法を伝える。
            dropped.append(
                f"#{i + 1}: close is not an operation: only the user closes the viewer (Close button). To pass work to the main assistant, use handoff"
            )
            continue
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
        if op == "reorder_models" and not _is_model_order(out.get("order")):
            dropped.append(
                f"#{i + 1} reorder_models: 'order' must list every model once, 0 = ①, 1..3 = ②③④ (e.g. [1, 0, 2] swaps ① and ②)"
            )
            continue
        if op == "open_model" and "path" not in out:
            dropped.append(f"#{i + 1} open_model: 'path' (the model file) is required")
            continue
        if op == "handoff" and "message" not in out:
            dropped.append(f"#{i + 1} handoff: 'message' (the request for the main assistant) is required")
            continue
        actions.append(out)
    return actions, dropped


def _is_model_order(order: Any) -> bool:
    """reorder_models の order が 0..n-1 をちょうど 1 回ずつ並べたもの（n = 2..4）か。今あるモデルの数はブラウザが確かめる。"""
    return isinstance(order, list) and 2 <= len(order) <= 4 and sorted(order) == list(range(len(order)))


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
        # 直せるよう、もう 1 手続けさせる（繰り返しても周回の上限 [cad_viewer] max_iterations で止まる）。
        done = False
    elif not actions:
        # 操作が 1 つも無いのに続けるのは、同じ手を繰り返すもとなので終える（質問か報告のはず）。
        done = True
    return {"actions": actions, "reply": _clip(reply, MAX_REPLY_CHARS), "done": done, "dropped": dropped}
