"""全体のコードチェックで見つけた不具合の回帰テスト（会話の圧縮・管理ツールの終了・大きなファイルの読み取り）。"""

from __future__ import annotations

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from admin import supervisor as sv
from src.message_history import _safe_cut_points
from src.tools._file_tools_common import iter_text_lines


def _ai(*ids) -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": "t", "args": {}, "id": i, "type": "tool_call"} for i in ids])


def _result(call_id: str) -> ToolMessage:
    return ToolMessage(content="ok", tool_call_id=call_id)


def test_a_reused_tool_call_id_is_not_treated_as_already_answered():
    messages = [HumanMessage("q"), _ai("call_0"), _result("call_0"), _ai("call_0"), _result("call_0")]
    # 2回目の呼び出しの直後（結果の前）の 4 では切れない
    assert _safe_cut_points(messages) == [0, 1, 3, 5]


def test_parallel_calls_with_the_same_id_wait_for_every_result():
    messages = [HumanMessage("q"), _ai("", ""), _result(""), _result("")]
    assert _safe_cut_points(messages) == [0, 1, 4]


def test_a_tool_result_without_its_call_does_not_disable_compaction():
    messages = [_result("lost"), HumanMessage("q"), _ai("a"), _result("a")]
    assert _safe_cut_points(messages) == [0, 1, 2, 4]


def test_stop_all_continues_when_one_instance_cannot_be_stopped(monkeypatch, tmp_path):
    supervisor = sv.Supervisor.__new__(sv.Supervisor)
    supervisor._lock = sv.threading.RLock()
    supervisor._processes = {"a": object(), "b": object()}
    stopped = []

    def _stop(name, *_args, **_kwargs):
        if name == "a":
            raise OSError("cannot signal the process")
        stopped.append(name)

    monkeypatch.setattr(supervisor, "stop", _stop)
    supervisor.stop_all()
    assert stopped == ["b"]


def test_a_line_of_exactly_the_limit_is_not_marked_as_cut(tmp_path):
    path = tmp_path / "a.txt"
    path.write_text("x" * 10 + "\n" + "y" * 11 + "\n" + "z" * 10, encoding="utf-8")
    assert list(iter_text_lines(path, "utf-8", max_line_chars=10)) == ["x" * 10, "y" * 10 + "…", "z" * 10]
