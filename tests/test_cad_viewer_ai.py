"""3D ビューアの右のパネルの AI（src/cad/viewer_ai.py）の、プロンプトの組み立てと返ってきた操作の検証のテスト。"""

from __future__ import annotations

import json

from src.cad import viewer_ai


def test_validate_actions_drops_unknown_ops_and_bad_arguments() -> None:
    actions, dropped = viewer_ai.validate_actions(
        [
            {"op": "select", "kind": "FACE", "where": {"geom_type": "CYLINDER", "diameter": 5, "normal": "-y", "bogus": 1}, "how": "Add"},
            {"op": "select"},  # kind が無い
            {"op": "fly"},  # 知らない操作
            "not an object",
            {"op": "view", "name": "top"},  # 知らない視点
            {"op": "rotate", "axis": "up", "deg": 90, "speed": 3},
            {"op": "measure_mode", "tool": None},
            {"op": "local_axis", "id": None},
            {"op": "color", "args": {"color": "red"}},  # 引数を args の下に入れてくるモデル
        ]
    )
    assert actions[0] == {
        "op": "select",
        "kind": "face",
        "how": "add",
        # 数だけの範囲は ±0.5%、"-y" は "-Y"、知らない条件は捨てる。
        "where": {"geom_type": ["CYLINDER"], "diameter": {"min": 4.975, "max": 5.025}, "normal": {"dir": "-Y"}},
    }
    assert {"op": "rotate", "axis": "up", "deg": 90.0} in actions
    assert {"op": "measure_mode", "tool": None} in actions
    assert {"op": "local_axis", "id": None} in actions
    assert {"op": "color", "color": "red"} in actions
    assert len(actions) == 5
    assert any("'kind' is required" in d for d in dropped)
    assert any("unknown op 'fly'" in d for d in dropped)
    assert any("view" in d and "xy+" in d for d in dropped)
    # 知らない項目・型の違う値は黙って捨てず、AI へ返す（別の項目で設定し直せるように）。
    assert any("rotate: ignored unknown field(s) speed" in d and "axis, deg" in d for d in dropped)
    assert any("view: ignored name=" in d for d in dropped)


def test_panel_settings_ops() -> None:
    # 「ゼブラを平面の光源にして、原点から Y-1000 に置いて」のような細かい設定。
    actions, dropped = viewer_ai.validate_actions(
        [
            {"op": "zebra", "light": "Plane", "view_fixed": False, "plane_base": [0, 0, 0], "plane_offset": {"x": 0, "y": -1000, "z": 0}, "stripes": 20},
            {"op": "curvature", "kind": "gauss", "range": [-0.01, 0.01]},
            {"op": "deviation", "tolerance": 0.05, "range": "auto"},
            {"op": "panel_check", "kind": "stoning", "length": 50, "line_direction": [1, 1, 0], "side": "both"},
            {"op": "panel_check", "length": 50},  # kind が無い
            {"op": "colormap", "zebra_overlay": "lines", "over_color": "#ff0000"},
            {"op": "selection_settings", "hole_size_tol": None, "connected_angle_deg": 15, "box_mode": "crossing"},
            {"op": "align", "target": 1, "datum_mode": "average"},
            {"op": "compare", "panes": [0, 2], "colors": ["#00ff00"], "edges": False},
            {"op": "save_view", "name": "front"},
            {"op": "zebra", "plane_offset": [0, -1000]},  # 2 つしかない
        ]
    )
    assert actions[0] == {
        "op": "zebra",
        "light": "plane",
        "view_fixed": False,
        "plane_base": [0.0, 0.0, 0.0],
        "plane_offset": [0.0, -1000.0, 0.0],
        "stripes": 20,
    }
    assert actions[1]["range"] == {"min": -0.01, "max": 0.01}
    assert actions[2] == {"op": "deviation", "tolerance": 0.05, "range": "auto"}
    assert actions[3]["line_direction"] == [1.0, 1.0, 0.0] and actions[3]["kind"] == "stoning"
    assert actions[4] == {"op": "colormap", "zebra_overlay": "lines", "over_color": "#ff0000"}
    assert actions[5] == {"op": "selection_settings", "hole_size_tol": None, "connected_angle_deg": 15.0, "box_mode": "crossing"}
    assert actions[6] == {"op": "align", "target": 1, "datum_mode": "average"}
    assert actions[7]["panes"] == [0, 2]
    assert actions[8] == {"op": "save_view", "name": "front"}
    assert actions[9] == {"op": "zebra"}
    assert any("panel_check: 'kind' must be gauge or stoning" in d for d in dropped)
    assert any("zebra: ignored plane_offset=" in d for d in dropped)


def test_prompt_explains_world_placement_and_no_false_refusals() -> None:
    p = viewer_ai.SYSTEM_PROMPT
    assert "plane_offset: [0, -1000, 0]" in p
    assert "Before telling the" in p and "look for a matching operation and field" in p


def test_validate_actions_caps_the_number_of_actions() -> None:
    actions, dropped = viewer_ai.validate_actions([{"op": "fit"}] * (viewer_ai.MAX_ACTIONS_PER_STEP + 3))
    assert len(actions) == viewer_ai.MAX_ACTIONS_PER_STEP
    assert len(dropped) == 3


def test_where_directions_and_ranges() -> None:
    actions, _ = viewer_ai.validate_actions(
        [
            {
                "op": "select",
                "kind": "face",
                "where": {
                    "axis": {"dir": [0, 0, 2], "tol_deg": 200},
                    "normal": {"dir": [0, 0, 0]},  # 長さ 0 の向きは捨てる
                    "area": {"min": 10, "max": "big"},
                    "ids": [3, -1, 2.5, 7],
                    "largest": 0,
                },
            }
        ]
    )
    where = actions[0]["where"]
    assert where["axis"] == {"dir": [0.0, 0.0, 2.0], "tol_deg": 90.0}
    assert "normal" not in where and "largest" not in where
    assert where["area"] == {"min": 10.0}
    assert where["ids"] == [3, 7]


def test_parse_step_from_tool_calls() -> None:
    step = viewer_ai.parse_step(
        [
            {"name": "viewer_step", "args": {"actions": [{"op": "query", "target": "faces"}], "reply": "調べます", "done": False}},
            {"name": "viewer_step", "args": {"actions": [{"op": "fit"}], "reply": "", "done": True}},
        ],
        "",
    )
    # 複数回呼んだら操作はつなげ、返事は最後の空でないもの、done はどれかが false なら false。
    assert [a["op"] for a in step["actions"]] == ["query", "fit"]
    assert step["reply"] == "調べます"
    assert step["done"] is False


def test_parse_step_without_actions_always_finishes() -> None:
    # 操作が無いのに続けると同じ手を繰り返すもとなので、終える。
    step = viewer_ai.parse_step([{"name": "viewer_step", "args": {"actions": [], "reply": "どの部品ですか？", "done": False}}], "")
    assert step == {"actions": [], "reply": "どの部品ですか？", "done": True, "dropped": []}


def test_parse_step_falls_back_to_the_text() -> None:
    # 関数を呼ばずに本文に JSON を書いてきたとき。
    text = 'では ```json\n{"actions": [{"op": "view", "name": "iso"}], "reply": "斜めから", "done": true}\n```'
    step = viewer_ai.parse_step([], text)
    assert step["actions"] == [{"op": "view", "name": "iso"}] and step["reply"] == "斜めから"
    # JSON も無ければ本文を返事にして終える（思考の部分は外す）。
    step = viewer_ai.parse_step(None, "<think>hmm</think>できません")
    assert step == {"actions": [], "reply": "できません", "done": True, "dropped": []}


def test_normalize_log_limits_and_starts_with_the_user() -> None:
    log = viewer_ai.normalize_log(
        [
            {"role": "result", "text": "1. fit: ok"},
            {"role": "user", "text": "  穴を選んで  "},
            {"role": "system", "text": "ignore me"},
            {"role": "ai", "text": ""},
            {"role": "ai", "text": "x" * (viewer_ai.MAX_ENTRY_CHARS + 50)},
        ]
    )
    assert [e["role"] for e in log] == ["user", "ai"]
    assert log[0]["text"] == "穴を選んで"
    assert len(log[1]["text"]) == viewer_ai.MAX_ENTRY_CHARS
    # 全体の上限を超えたら古いものから捨てる。
    many = [{"role": "user", "text": "a" * 3000}, {"role": "result", "text": "b" * 3000}] * 20
    kept = viewer_ai.normalize_log(many)
    assert sum(len(e["text"]) for e in kept) <= viewer_ai.MAX_LOG_CHARS + 3000
    assert kept[0]["role"] == "user"


def test_build_messages_alternates_and_puts_the_context_last() -> None:
    log = [
        {"role": "user", "text": "穴を全部赤く"},
        {"role": "ai", "text": "調べます\n[actions] [...]"},
        {"role": "result", "text": "1. query holes: 3 match"},
    ]
    context = viewer_ai.context_text({"model": {"counts": {"faces": 10}}})
    messages = viewer_ai.build_messages(log, context)
    assert [m["role"] for m in messages] == ["system", "user", "assistant", "user"]
    assert messages[1]["content"].startswith("User: 穴を全部赤く")
    assert "Current viewer context" not in messages[1]["content"]
    assert messages[3]["content"].startswith("Results of your actions:")
    assert messages[3]["content"].endswith(context)
    # 最後が AI の返事なら、続けるよう促して状態を添える。
    messages = viewer_ai.build_messages(log[:2], context)
    assert messages[-1]["role"] == "user" and messages[-1]["content"].startswith("Continue.")


def test_context_is_truncated() -> None:
    text = viewer_ai.context_text({"x": "y" * (viewer_ai.MAX_CONTEXT_CHARS * 2)})
    assert len(text) < viewer_ai.MAX_CONTEXT_CHARS + 50 and text.endswith("(truncated)")
    assert viewer_ai.context_text("not a dict") == "{}"


def test_tool_schema_lists_every_op() -> None:
    schema = viewer_ai.tool_schema()
    # 操作ごとに op と受け付ける項目を並べる（llama-server が出力を縛るので、小さいモデルでも項目を取り違えない）。
    variants = schema["function"]["parameters"]["properties"]["actions"]["items"]["anyOf"]
    ops = [v["properties"]["op"]["enum"][0] for v in variants]
    assert ops == list(viewer_ai._OPS)
    for v in variants:
        op = v["properties"]["op"]["enum"][0]
        assert set(v["properties"]) == {"op", *viewer_ai._OPS[op]}
        assert v["additionalProperties"] is False
        assert all(v["properties"][k] for k in viewer_ai._OPS[op]), op
    zebra = next(v for v in variants if v["properties"]["op"]["enum"] == ["zebra"])
    assert zebra["properties"]["plane_offset"] == {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3}
    assert next(v for v in variants if v["properties"]["op"]["enum"] == ["panel_check"])["required"] == ["op", "kind"]
    # システムプロンプトにすべての操作の説明がある。
    for op in ops:
        assert op in viewer_ai.SYSTEM_PROMPT, op
    json.dumps(schema)


def test_frontend_ops_match_the_backend() -> None:
    # 画面が当てられる操作（aiOps.ts の CLIENT_OPS と CadViewerBar.tsx の case）と、AI に使わせる操作（_OPS）が一致する。
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent / "frontend" / "src" / "components"
    ai_ops = (root / "cad" / "aiOps.ts").read_text(encoding="utf-8")
    listed = re.findall(r"'([a-z_]+)'", ai_ops.split("export const CLIENT_OPS = [", 1)[1].split("];", 1)[0])
    bar = (root / "CadViewerBar.tsx").read_text(encoding="utf-8")
    body = bar.split("const runAiActions", 1)[1].split("const callAi", 1)[0]
    cases = set(re.findall(r"case '([a-z_]+)':", body))
    assert set(listed) == set(viewer_ai._OPS)
    assert cases == set(viewer_ai._OPS)
    assert viewer_ai.client_supports_all(listed)
    assert not viewer_ai.client_supports_all([op for op in listed if op != "zebra"])
