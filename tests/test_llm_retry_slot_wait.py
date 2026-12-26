"""通信エラー後の再試行で、空きスロット待ちに上限を付ける処理（[llm].retry_slot_wait_max_seconds）のテスト。

背景: タイムアウトで接続を切っても、推論サーバーが元のリクエスト（画像のエンコード等）を続けてスロットを
使い続けると、再試行前の空き待ちが無期限に続き、エラーも出ないまま止まって見えた。
"""

import asyncio
from types import SimpleNamespace

import httpx
import pytest
from langchain_core.messages import AIMessage, HumanMessage

from src import context_compaction, llm, subagent
from src.config import LLMEndpoint
from src.llm.routing import SlotCounts

_ENDPOINTS = (LLMEndpoint(base_url="http://busy/v1", api_key="dummy", model="m", provider="llama_cpp"),)


async def _select():
    return await llm._select_endpoint("sub", _ENDPOINTS, "round_robin", busy_poll_interval_seconds=0.01)


@pytest.fixture
def busy(monkeypatch):
    """既定では常に満杯の接続先。state["free_after"] 回目の確認から空きにできる。"""
    state = {"calls": 0, "free_after": None}

    async def _probe(base_url: str, timeout_seconds: float) -> SlotCounts:
        state["calls"] += 1
        free = state["free_after"] is not None and state["calls"] >= state["free_after"]
        return SlotCounts(free=1 if free else 0, total=1)

    monkeypatch.setattr(llm.routing, "_probe_llama_cpp_slots_available", _probe)
    # 失敗した接続先を避ける記録・選択の記録はプロセス全体で共有のため、他のテストへ残さない。
    monkeypatch.setattr(subagent, "mark_last_endpoint_failed", lambda role: None)
    monkeypatch.setattr(context_compaction, "mark_last_endpoint_failed", lambda role: None)
    monkeypatch.setattr(llm.routing, "_LAST_SELECTED_INDEX", {})
    monkeypatch.setattr(llm.routing, "_ROUND_ROBIN_COUNTERS", {})
    return state


@pytest.mark.asyncio
async def test_gives_up_after_limit_and_clears_wait_display(busy) -> None:
    waits: list[bool] = []
    token = llm.set_llm_wait_listener(waits.append)
    try:
        with pytest.raises(llm.RetrySlotWaitTimeout):
            with llm.limit_slot_wait(0.05):
                await asyncio.wait_for(_select(), timeout=5)
    finally:
        llm.reset_llm_wait_listener(token)
    assert busy["calls"] >= 2
    assert waits[0] is True and waits[-1] is False


@pytest.mark.asyncio
async def test_picks_endpoint_when_freed_within_limit(busy) -> None:
    busy["free_after"] = 3
    with llm.limit_slot_wait(5):
        assert await _select() is _ENDPOINTS[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", [None, 0])
async def test_no_limit_outside_retry_or_when_zero(busy, limit) -> None:
    """通常の順番待ち（ブロックの外）と 0 の指定では、無期限に待つこと。"""
    if limit is None:
        with llm.limit_slot_wait(0.01):
            pass  # 抜けた後に上限が残らないこと
        task = asyncio.create_task(_select())
    else:
        with llm.limit_slot_wait(limit):
            task = asyncio.create_task(_select())
    await asyncio.sleep(0.15)
    assert not task.done()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


class _FailingModel:
    def bind_tools(self, tools, tool_choice=None):
        return self

    async def ainvoke(self, messages):
        raise httpx.ReadTimeout("no chunk")


async def _build_busy_model(config, role):
    await _select()
    raise AssertionError("unreachable")


@pytest.mark.asyncio
async def test_subagent_retry_stops_with_timeout_error(busy, monkeypatch) -> None:
    async def _invoke(model, messages, config, tools):
        return await model.ainvoke(messages)

    monkeypatch.setattr(subagent, "_invoke_with_empty_response_retry", _invoke)
    monkeypatch.setattr(subagent, "build_model", _build_busy_model)
    config = SimpleNamespace(retry_slot_wait_max_seconds=0.05)
    # run_subagent は TimeoutError を「打ち切り」として扱う。
    with pytest.raises(TimeoutError, match="no free slot"):
        await asyncio.wait_for(subagent._invoke_with_timeout_retry(_FailingModel(), [], config, [], 3), timeout=5)


@pytest.mark.asyncio
async def test_compaction_is_skipped_when_slot_wait_times_out(busy, monkeypatch, tmp_path) -> None:
    prompt = tmp_path / "prompt.md"
    prompt.write_text("summarize", encoding="utf-8")
    monkeypatch.setattr(context_compaction, "build_model", _build_busy_model)
    config = SimpleNamespace(
        context_compaction_keep_recent_iterations=1,
        context_compaction_prompt_path=prompt,
        context_compaction_summary_source_max_chars=2000,
        graph_connection_error_max_retries=3,
        retry_slot_wait_max_seconds=0.05,
    )
    messages = [HumanMessage(content="q1"), AIMessage(content="a1"), HumanMessage(content="q2"), AIMessage(content="a2")]
    result = await asyncio.wait_for(context_compaction.maybe_compact(messages, _FailingModel(), config, role="main"), 5)
    assert result is None
