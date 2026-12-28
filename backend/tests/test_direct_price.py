"""Price shortcut safety, specialization fallback and paired experiment design."""

import json
from collections import Counter
from unittest.mock import AsyncMock

import pytest

from app.agent.orchestrator import MultiAgentOrchestrator
from app.agent.routing import AgentRouter
from tools.evaluate_agent import SOURCES
from tools.profile_agent import schedule


@pytest.fixture
def agent():
    return MultiAgentOrchestrator(user_id=1, scene_id=None, session_uuid="test", catalog_read_version=45)


@pytest.mark.parametrize("text, keyword", [
    ("查版本 45 的青梅单价", "青梅"),
    ("版本45中红茶的价格是多少？", "红茶"),
    ("数据集#45里山楂片的售价", "山楂片"),
])
def test_fast_read_keeps_the_product(text, keyword):
    assert AgentRouter.fast_read(text).price_keyword == keyword


@pytest.mark.parametrize("change", [
    {"name": "青梅汁"}, {"has_price": False}, {"unit_price": None},
    {"unit_price": -1}, {"unit_price": float("nan")}, {"unit_price": True},
    {"currency": ""}, {"currency": "CNY and USD"},
])
def test_only_exact_priced_products_can_answer(agent, change):
    item = dict(name="青梅", has_price=True, unit_price=0, currency="CNY")
    args = dict(dataset_version_id=45, keyword="青梅")
    payload = dict(dataset_version_id=45, items=[item])
    assert agent._price_reply(payload, args) == "青梅：0 CNY"
    assert agent._price_reply(dict(payload, items=[item, item]), args) is None
    assert agent._price_reply(dict(payload, dataset_version_id=46), args) is None
    assert agent._price_reply(dict(payload, items=[dict(item, **change)]), args) is None


@pytest.mark.asyncio
async def test_ambiguous_result_goes_to_specialist(agent, monkeypatch):
    tool = AsyncMock()
    tool.name = "list_product_prices"
    tool.ainvoke.return_value = json.dumps({"dataset_version_id": 45, "items": [{}, {}]})
    monkeypatch.setattr("app.agent.orchestrator.build_catalog_tools", lambda *a, **kw: [tool])

    async def specialist(*args):
        yield {"type": "text_chunk", "content": "请指定商品条码"}

    monkeypatch.setattr(agent, "_agent_stream", specialist)
    events = [e async for e in agent.stream("查版本45的青梅价格", [])]
    tool.ainvoke.assert_awaited_once_with({"dataset_version_id": 45, "keyword": "青梅"})
    assert [e["type"] for e in events] == ["routing", "tool_call", "tool_result", "text_chunk"]
    assert events[-1]["content"] == "请指定商品条码"


@pytest.mark.asyncio
@pytest.mark.parametrize("history, files, instructions", [
    ([{"role": "user", "content": "只需要美元报价"}], [], ""),
    ([{"role": "system"}, {"role": "system"}], [], ""),
    ([], ["photo.png"], ""), ([], [], "请用英语回答"),
])
async def test_context_cannot_be_short_circuited(agent, monkeypatch, history, files, instructions):
    agent.custom_instructions = instructions

    async def specialist(*args):
        yield {"type": "text_chunk", "content": "specialist"}

    monkeypatch.setattr(agent, "_agent_stream", specialist)
    text = "版本45的青梅价格"
    events = [e async for e in agent.stream(text, files, history, AgentRouter.fast_read(text))]
    assert [e["type"] for e in events] == ["routing", "text_chunk"]
    assert events[-1]["content"] == "specialist"


def test_interleaving_is_paired_and_balanced():
    cases = json.loads(SOURCES["latency"].read_text(encoding="utf8"))
    plan = schedule(cases, 6, 4, 1701)
    assert len(plan) == 32
    first = Counter()
    for a, b in zip(plan[::2], plan[1::2]):
        assert a["ids"] == b["ids"] and len(a["ids"]) == 6
        assert a["round"] == b["round"] and {a["arm"], b["arm"]} == {"baseline", "direct"}
        first.update((key, a["arm"]) for key in a["ids"])
    assert len(first) == 48 and set(first.values()) == {2}
    with pytest.raises(ValueError):
        schedule(cases, 5, 4, 1701)


@pytest.mark.parametrize("query", ["版本45的蜜桂茶零售价", "数据集45里蜜桂茶的零售价格是多少？"])
def test_retail_price_does_not_append_zero_to_keyword(query):
    assert AgentRouter.fast_read(query).price_keyword == "蜜桂茶"


def test_parallel_timing_uses_wall_clock_union():
    from tools.summarize_profile import union_ms

    spans = [{"start_ms": 4, "end_ms": 10}, {"start_ms": 1, "end_ms": 5},
             {"start_ms": 2, "end_ms": 3}, {"start_ms": 13, "end_ms": 17}]
    assert union_ms(spans) == 13


@pytest.mark.asyncio
async def test_fast_read_runs_the_real_lookup_interface_only(agent, monkeypatch):
    tool = AsyncMock()
    tool.name = "list_product_prices"
    tool.ainvoke.return_value = json.dumps({
        "dataset_version_id": 45,
        "items": [dict(name="青梅", has_price=True, unit_price=7.50, currency="USD")],
    })
    monkeypatch.setattr("app.agent.orchestrator.build_catalog_tools", lambda *a, **kw: [tool])
    monkeypatch.setattr(agent, "_agent_stream", lambda *a: pytest.fail("unexpected model"))
    events = [e async for e in agent.stream("查版本45的青梅价格", [], [{"role": "system"}])]
    assert [e["type"] for e in events] == ["routing", "tool_call", "tool_result", "text_chunk"]
    assert events[-1]["content"] == "青梅：7.5 USD"
    tool.ainvoke.assert_awaited_once_with({"dataset_version_id": 45, "keyword": "青梅"})
