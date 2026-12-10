"""グラフの外の LLM 呼び出しのトークン使用量を会話累計へ足す（二重には数えない）。

- 会話の始めの自動メモリー検索（explore へ委譲。src/memory_recall.py）は配下の呼び出しを UsageCollector で足し上げる。
- グラフの中（サブエージェント）の圧縮の要約は app.py の on_chat_model_end でも捕まるので、リスナーでは足さない。
- 3D ビューアの AI（kind=cad_viewer_ai）は累計に足すが、使用量カードは送らない。
"""

from __future__ import annotations

import asyncio
import importlib
import types

import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.runnables import RunnableLambda

import app
from src import context_compaction, memory, memory_recall

_USAGE = {"input_tokens": 30, "output_tokens": 5, "total_tokens": 35}


def _model() -> GenericFakeChatModel:
    return GenericFakeChatModel(messages=iter([AIMessage(content="ok", usage_metadata=dict(_USAGE))]))


def _capture(monkeypatch) -> list[tuple[str, str, dict]]:
    seen: list[tuple[str, str, dict]] = []

    async def _listener(kind, role, usage):
        seen.append((kind, role, dict(usage)))

    monkeypatch.setattr(context_compaction, "_usage_listener", _listener)
    return seen


def test_memory_recall_counts_the_explore_calls(tmp_path, monkeypatch) -> None:
    seen = _capture(monkeypatch)
    memory.create_memory(tmp_path, "monthly-report", "月次レポートの書式", "feedback", "税抜で集計する。", owner="alice")
    dispatch_module = importlib.import_module("src.tools.dispatch_agent")

    class _FakeTool:
        async def ainvoke(self, call, config=None):
            # サブエージェントの LLM 呼び出し 2 回（配下の呼び出しはコールバックで数える）。
            for _ in range(2):
                await _model().ainvoke("hi", config=config)
            return ToolMessage(content="- monthly-report: 税抜で集計する", tool_call_id=call["id"])

    monkeypatch.setattr(dispatch_module, "dispatch_agent", _FakeTool())
    cfg = types.SimpleNamespace(memory_dir=tmp_path, memory_recall_enabled=True, memory_recall_max_results=5, memory_recall_mode="explore")
    messages, _count = asyncio.run(memory_recall.abuild_recall_messages(cfg, "今月の月次レポートを作って", "alice"))
    assert messages
    assert seen == [("memory_recall", "sub", {"input_tokens": 60, "output_tokens": 10, "total_tokens": 70})]


@pytest.mark.asyncio
async def test_compaction_usage_inside_the_graph_is_not_counted_twice(monkeypatch) -> None:
    seen = _capture(monkeypatch)
    response = types.SimpleNamespace(usage_metadata=dict(_USAGE))

    async def _inside(_):
        await context_compaction._record_compaction_usage("summary", "sub", response)
        return "ok"

    # グラフの astream_events の中（サブエージェントの圧縮）: on_chat_model_end で数えるので足さない。
    async for _ev in RunnableLambda(_inside).astream_events("x", version="v2"):
        pass
    assert seen == []
    # UsageCollector が見ている呼び出しの中でも足さない。
    collector = context_compaction.UsageCollector()
    await RunnableLambda(_inside).ainvoke("x", config={"callbacks": [collector.handler]})
    assert seen == []
    # グラフの外（メインの圧縮・ビューアの AI の圧縮）: 足す。
    await context_compaction._record_compaction_usage("summary", "main", response)
    assert seen == [("summary", "main", _USAGE)]


@pytest.mark.asyncio
async def test_record_llm_usage_ignores_empty_usage(monkeypatch) -> None:
    seen = _capture(monkeypatch)
    await context_compaction.record_llm_usage("cad_viewer_ai", "sub", None)
    await context_compaction.record_llm_usage("cad_viewer_ai", "sub", {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0})
    assert seen == []


class _Session:
    def __init__(self, values):
        self._values = values

    def get(self, key, default=None):
        return self._values.get(key, default)

    def set(self, key, value):
        self._values[key] = value


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "card"),
    [("cad_viewer_ai", None), ("memory_recall", "memory_recall")],
)
async def test_app_listener_adds_side_usage(monkeypatch, kind, card) -> None:
    session = _Session({"token_usage_cumulative": {"input": 0, "output": 0, "total": 0}, "token_usage_cumulative_main": None})
    monkeypatch.setattr(app.cl, "user_session", session)
    sent, monthly = [], []

    async def _noop():
        return None

    async def _send(call_usage):
        sent.append(call_usage)

    async def _monthly(usage):
        monthly.append(usage)

    monkeypatch.setattr(app, "_persist_token_usage", _noop)
    monkeypatch.setattr(app, "_send_token_usage", _send)
    monkeypatch.setattr(app, "_record_monthly_usage", _monthly)
    await app._on_compaction_usage(kind, "sub", dict(_USAGE))
    assert session.get("token_usage_cumulative") == {"input": 30, "output": 5, "total": 35}
    assert session.get("token_usage_cumulative_main") is None
    assert monthly == [_USAGE]
    if card is None:
        assert sent == []
    else:
        assert list(sent[0]) == [card] and sent[0][card]["total"] == 35
