"""3D ビューアの右のパネルの AI（src/cad/viewer_ai.py）の、プロンプトの組み立てと返ってきた操作の検証のテスト。"""

from __future__ import annotations

import json

from src.cad import viewer_ai


def test_validate_actions_drops_unknown_ops_and_bad_arguments() -> None:
    actions, dropped = viewer_ai.validate_actions(
        [
            {"op": "select", "kind": "FACE", "where": {"geom_type": "CYLINDER", "diameter": 5, "normal": "-y"}, "how": "Add"},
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
        # 数だけの範囲は ±0.5%、"-y" は "-Y"。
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
            {"op": "zebra", "light": "Plane", "view_fixed": False, "plane_base": [0, 0, 0], "plane_offset": {"x": 0, "y": -1000, "z": 0}, "pitch": 50},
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
        "pitch": 50.0,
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
    p = viewer_ai.system_prompt()
    assert "plane_offset: [0, -1000, 0]" in p
    assert "Before telling the" in p and "look for a matching operation and field" in p


def test_validate_actions_caps_the_number_of_actions() -> None:
    actions, dropped = viewer_ai.validate_actions([{"op": "fit"}] * (viewer_ai.MAX_ACTIONS_PER_STEP + 3))
    assert len(actions) == viewer_ai.MAX_ACTIONS_PER_STEP
    assert len(dropped) == 3


def test_where_directions_and_ranges() -> None:
    actions, dropped = viewer_ai.validate_actions(
        [
            {
                "op": "select",
                "kind": "face",
                "where": {"axis": {"dir": [0, 0, 2], "tol_deg": 200}, "area": {"min": 10}, "ids": [3, -1, 2.5, 7]},
            }
        ]
    )
    assert dropped == []
    where = actions[0]["where"]
    assert where["axis"] == {"dir": [0.0, 0.0, 2.0], "tol_deg": 90.0}
    assert where["area"] == {"min": 10.0}
    # 使えない ID だけを外す（選ぶ範囲は狭まるだけ）。
    assert where["ids"] == [3, 7]


def test_bad_where_conditions_drop_the_whole_action() -> None:
    # 使えない条件だけを捨てて当てると条件が広がり、全部の面を選んで隠す等になる。操作ごと捨てて理由を AI へ返す。
    bad_wheres = [
        {"diameter": "5mm"},
        {"geom_type": ["CYLINDER"], "bogus": 1},
        {"area": {"min": 10, "max": "big"}},
        {"normal": {"dir": [0, 0, 0]}},
        {"largest": 0},
        "holes",
    ]
    for where in bad_wheres:
        actions, dropped = viewer_ai.validate_actions([{"op": "select", "kind": "face", "where": where}, {"op": "hide"}])
        assert actions == [{"op": "hide"}], where
        assert len(dropped) == 1 and "not run because of the where condition" in dropped[0], where
    _, dropped = viewer_ai.validate_actions([{"op": "select", "kind": "face", "where": {"diameter": "5mm", "typ": 1}}])
    assert "diameter=" in dropped[0] and "{min, max}" in dropped[0] and "unknown condition 'typ'" in dropped[0]
    # 本文の JSON から読んだとき（出力の形が縛られない）も同じ。
    text = '{"actions": [{"op": "select_features", "where": {"diameter": "5mm"}}, {"op": "hide"}], "reply": "ok", "done": true}'
    assert viewer_ai.parse_step(None, text)["actions"] == [{"op": "hide"}]
    # where を省いた・null・{} はそのまま（すべてが対象）。
    actions, dropped = viewer_ai.validate_actions(
        [{"op": "select_all", "kind": "edge"}, {"op": "query", "target": "faces", "where": None}, {"op": "query", "target": "holes", "where": {}}]
    )
    assert len(actions) == 3 and dropped == [] and actions[2]["where"] == {}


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


def test_parse_step_continues_when_an_action_was_dropped() -> None:
    # 頼んだ操作を捨てたまま終えると、AI は済んだつもりで報告する。理由を見て直せるよう、もう 1 手続ける。
    step = viewer_ai.parse_step([{"name": "viewer_step", "args": {"actions": [{"op": "view", "name": "top"}], "reply": "上から", "done": True}}], "")
    assert step["actions"] == [] and step["done"] is False and step["dropped"]
    step = viewer_ai.parse_step(
        [{"name": "viewer_step", "args": {"actions": [{"op": "fit"}, {"op": "bogus"}], "reply": "", "done": True}}], ""
    )
    assert step["actions"] == [{"op": "fit"}] and step["done"] is False
    # 引数を 1 つ外しただけ（操作は当てる）なら、AI の done のまま。
    step = viewer_ai.parse_step([{"name": "viewer_step", "args": {"actions": [{"op": "fit", "zoom": 2}], "reply": "", "done": True}}], "")
    assert step["actions"] == [{"op": "fit"}] and step["done"] is True and step["dropped"]


def test_empty_names_are_not_accepted() -> None:
    # saved_view の name="" は部分一致ですべての保存した設定に合うので、受け付けない。
    actions, dropped = viewer_ai.validate_actions([{"op": "saved_view", "name": "  "}, {"op": "color", "color": ""}])
    assert actions == [] and any("'name' is required" in d for d in dropped) and any("'color' is required" in d for d in dropped)


def test_context_is_added_once() -> None:
    log = [{"role": "user", "text": "穴を選んで"}, {"role": "ai", "text": "選びます"}]
    messages = viewer_ai.build_messages(log, '{"ctx":1}')
    assert sum(m["content"].count("Current viewer context") for m in messages) == 1


def test_parse_step_falls_back_to_the_text() -> None:
    # 関数を呼ばずに本文に JSON を書いてきたとき。
    text = 'では ```json\n{"actions": [{"op": "view", "name": "iso"}], "reply": "斜めから", "done": true}\n```'
    step = viewer_ai.parse_step([], text)
    assert step["actions"] == [{"op": "view", "name": "iso"}] and step["reply"] == "斜めから"
    # JSON も無ければ本文を返事にして終える（思考の部分は外す）。
    step = viewer_ai.parse_step(None, "<think>hmm</think>できません")
    assert step == {"actions": [], "reply": "できません", "done": True, "dropped": []}


def test_validate_log_keeps_every_entry() -> None:
    """やり取りは長さで捨てない（サブエージェントと同じく、圧縮で収める）。

    件数も変えない（ブラウザが数える log_base とずれないよう、知らない role・空・壊れた項目は "(empty)" の結果にする）。
    """
    log = viewer_ai.validate_log(
        [
            {"role": "result", "text": "1. fit: ok"},
            {"role": "user", "text": "  穴を選んで  "},
            {"role": "system", "text": "ignore me"},
            {"role": "ai", "text": ""},
            "broken",
            {"role": "ai", "text": "x" * (viewer_ai.MAX_ENTRY_CHARS + 50)},
        ]
    )
    assert [e["role"] for e in log] == ["result", "user", "result", "result", "result", "ai"]
    assert [e["text"] for e in log[2:5]] == ["(empty)"] * 3
    assert log[1]["text"] == "穴を選んで"
    assert len(log[5]["text"]) == viewer_ai.MAX_ENTRY_CHARS
    many = [{"role": "user", "text": "a" * 3000}, {"role": "result", "text": "b" * 8000}] * 40
    assert viewer_ai.validate_log(many) == many


def test_latest_results_have_tool() -> None:
    log = [
        {"role": "user", "text": "図面を見て"},
        {"role": "ai", "text": "(no reply)"},
        {"role": "result", "text": 'tool analyze_image {"relative_path": "a.png"}: Loaded the image'},
    ]
    assert viewer_ai.latest_results_have_tool(log, "analyze_image")
    assert not viewer_ai.latest_results_have_tool(log, "Read")
    assert not viewer_ai.latest_results_have_tool([*log, {"role": "ai", "text": "見ました"}], "analyze_image")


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


def test_context_trims_the_model_lists_and_keeps_the_state() -> None:
    # 部品の多いモデル: 一覧を後ろから削って収め、今の状態（state）は残し、JSON の形も保つ。
    parts = [{"id": i, "name": f"部品_{i}_" + "n" * 300} for i in range(60)]
    state = {"selection": {"count": 3}, "settings": {"zebra": {"pitch": 12}}}
    text = viewer_ai.context_text({"model": {"counts": {"parts": 60}, "parts": parts}, "state": state})
    assert len(text) <= viewer_ai.MAX_CONTEXT_CHARS
    ctx = json.loads(text)
    assert ctx["state"] == state
    assert 3 <= len(ctx["model"]["parts"]) < 60 and ctx["model"]["parts"][0]["id"] == 0
    assert ctx["model"]["omitted"]["parts"].startswith(f"{60 - len(ctx['model']['parts'])} more")
    # 一覧を削っても収まらないときは、状態を先に置いてから切る。
    text = viewer_ai.context_text({"model": {"note": "x" * (viewer_ai.MAX_CONTEXT_CHARS * 2)}, "state": state})
    assert text.startswith('{"state":{"selection":{"count":3}') and text.endswith("(truncated)")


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
        assert op in viewer_ai.system_prompt(), op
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


def test_latest_screenshots_are_attached_as_images() -> None:
    # 直前の手（最後の AI の発言より後の結果）で撮ったものだけを、最後の発言に画像として添える。
    log = [
        {"role": "user", "text": "上から撮って確かめて"},
        {"role": "ai", "text": "撮ります"},
        {"role": "result", "text": "1: ok\n2: saved screenshot @3"},
        {"role": "ai", "text": "撮り直します"},
        {"role": "result", "text": "1: ok\n2: saved screenshot @4\n3: saved screenshot @5"},
    ]
    assert viewer_ai.latest_screenshot_tokens(log) == ["@4", "@5"]
    assert viewer_ai.latest_screenshot_tokens(log[:4]) == []
    many = log[:4] + [{"role": "result", "text": "\n".join(f"{k}: saved screenshot @{k}" for k in range(1, 6))}]
    assert viewer_ai.latest_screenshot_tokens(many) == ["@3", "@4", "@5"]
    messages = viewer_ai.build_messages(log, "{}", [("Screenshot @4 (top):", "data:image/png;base64,AAAA")])
    parts = messages[-1]["content"]
    assert messages[-1]["role"] == "user" and parts[0]["type"] == "text" and "Current viewer context" in parts[0]["text"]
    assert parts[1] == {"type": "text", "text": "Screenshot @4 (top):"}
    assert parts[2] == {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}
    # 見せられないときは一文を足すだけ（content は文字列のまま）。
    noted = viewer_ai.build_messages(log, "{}", None, "(no images)")
    assert noted[-1]["content"].endswith("(no images)")
    assert "shown to you" in viewer_ai.system_prompt()


def test_tools_note_lists_the_tools_and_places() -> None:
    assert viewer_ai.tools_note([], "C:/work", "", "") == ""
    note = viewer_ai.tools_note(["Read", "Glob", "Grep", "search_documents"], "C:/work", "C:/work/a.step", "- specs (3 documents)")
    assert "Read, Glob, Grep, search_documents" in note and "C:/work" in note and "C:/work/a.step" in note
    assert "  - specs (3 documents)" in note
    assert "Collections" not in viewer_ai.tools_note(["Read"], "C:/work", "", "")
    messages = viewer_ai.build_messages([{"role": "user", "text": "x"}], "{}", extra_system=note)
    assert messages[0]["content"].endswith(note)


def test_tools_note_explains_the_memory_only_with_the_memory_tools() -> None:
    assert "search_memory first" in viewer_ai.tools_note(["Read", "search_memory", "create_memory"], "C:/work", "", "")
    assert "search_memory" not in viewer_ai.tools_note(["Read"], "C:/work", "", "")


def test_prompts_are_read_from_the_system_prompt_folder(tmp_path) -> None:
    # システムの指示は system_prompt/ の .md から読む。[paths] system_prompt_path のフォルダにあればそちらを使う。
    from types import SimpleNamespace

    assert viewer_ai.system_prompt().startswith("You operate an interactive 3D CAD viewer")
    (tmp_path / "system_prompt.md").write_text("main", encoding="utf-8")
    cfg = SimpleNamespace(system_prompt_path=str(tmp_path / "system_prompt.md"))
    assert viewer_ai.system_prompt(cfg) == viewer_ai.system_prompt()
    (tmp_path / viewer_ai.SYSTEM_PROMPT_FILE).write_text("custom viewer prompt\n", encoding="utf-8")
    (tmp_path / viewer_ai.TOOLS_PROMPT_FILE).write_text("tools={{tools}} wd={{workdir}}", encoding="utf-8")
    assert viewer_ai.system_prompt(cfg) == "custom viewer prompt"
    assert viewer_ai.tools_note(["Read"], "C:/w", "", "", cfg).strip() == "tools=Read wd=C:/w"
    messages = viewer_ai.build_messages([{"role": "user", "text": "x"}], "{}", config=cfg)
    assert messages[0]["content"] == "custom viewer prompt"


def test_handoff_replaces_close() -> None:
    # AI はビューアを閉じられない。メインの AI への引き継ぎは提案（handoff）だけで、close を返してきたら代わりの方法を伝える。
    long_request = "選んだ穴の径を表にして。" * 40
    actions, dropped = viewer_ai.validate_actions(
        [{"op": "handoff", "message": long_request}, {"op": "handoff"}, {"op": "handoff", "message": " "}, {"op": "close", "message": "x"}]
    )
    assert actions == [{"op": "handoff", "message": long_request}]  # 長い依頼も切らない
    assert len([d for d in dropped if "'message'" in d]) == 2 and any("use handoff" in d for d in dropped)
    assert "close" not in viewer_ai._OPS
    prompt = viewer_ai.system_prompt()
    assert "- handoff {message" in prompt and "only the user closes it" in prompt and "<!--" not in prompt
    step = viewer_ai.parse_step([{"name": "viewer_step", "args": {"actions": [{"op": "close"}], "reply": "閉じます", "done": True}}], "")
    assert step["actions"] == [] and step["done"] is False


def test_open_model_needs_a_path() -> None:
    path = "C:/work/" + "a" * 250 + ".step"
    actions, dropped = viewer_ai.validate_actions([{"op": "open_model", "path": path, "compare": True}, {"op": "open_model", "compare": True}])
    assert actions == [{"op": "open_model", "path": path, "compare": True}]  # 長いパスも切らない
    assert len(dropped) == 1 and "'path'" in dropped[0]


def test_tools_note_explains_shape_changes_only_when_code_can_run() -> None:
    can = viewer_ai.tools_note(["Read", "execute_python_code"], "C:/w", "C:/w/a.step", "")
    assert "open_model" in can and "do it here yourself" in can and "{{" not in can
    cannot = viewer_ai.tools_note(["Read"], "C:/w", "C:/w/a.step", "")
    assert "use handoff" in cannot and "do it here yourself" not in cannot


def test_validate_actions_reorder_models_needs_a_permutation() -> None:
    # モデルの並べ替えは、0 = ① を含む番号をちょうど 1 回ずつ並べたものだけ通す（① と ② の入れ替え = [1, 0, 2]）。
    actions, dropped = viewer_ai.validate_actions(
        [
            {"op": "reorder_models", "order": [1, 0, 2]},
            {"op": "reorder_models", "order": [1, 1, 2]},
            {"op": "reorder_models", "order": [0]},
            {"op": "reorder_models"},
        ]
    )
    assert actions == [{"op": "reorder_models", "order": [1, 0, 2]}]
    assert len(dropped) == 3 and all("reorder_models" in d for d in dropped)
