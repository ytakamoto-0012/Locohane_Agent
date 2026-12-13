"""app.py の _ends_turn_after_tool() のテスト（ツールの結果の印でメインの AI を呼ばずにターンを終える）。

3D ビューアを、メインの AI への指示が無いまま閉じたとき（src/tools/cad_viewer.py の _closed_without_request）に使う。
"""

from langchain_core.messages import ToolMessage

from app import _ends_turn_after_tool
from src.tools.cad_viewer import END_TURN_ARTIFACT_KEY


def _event(artifact, run_id: str = "run-1", parent_ids: list[str] | None = None) -> dict:
    msg = ToolMessage(content="{}", tool_call_id="call_1", name="show_cad_viewer", artifact=artifact)
    return {"run_id": run_id, "parent_ids": parent_ids or [], "data": {"output": msg}}


def test_ends_the_turn_only_with_the_mark() -> None:
    assert _ends_turn_after_tool(_event({END_TURN_ARTIFACT_KEY: True}), set()) is True
    assert _ends_turn_after_tool(_event(None), set()) is False
    assert _ends_turn_after_tool(_event({"image_url": "data:image/png;base64,QUJD"}), set()) is False
    # 文字列の結果（Error: 等）は ToolMessage でないこともある。
    assert _ends_turn_after_tool({"run_id": "r", "parent_ids": [], "data": {"output": "Error: x"}}, set()) is False


def test_calls_inside_a_sub_agent_do_not_end_the_turn() -> None:
    event = _event({END_TURN_ARTIFACT_KEY: True}, parent_ids=["dispatch-1"])
    assert _ends_turn_after_tool(event, {"dispatch-1"}) is False
