"""Scope, lookup and mutation boundaries for the phase 20 changes."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.agent.orchestrator import MultiAgentOrchestrator
from app.agent.price_intent import (
    mixed_price_target, parallel_product, price_choice_args, referenced_product, verified_detail_id,
)
from tools.profile_contrast import SOURCE, schedule
from tools.summarize_profile import read

MIXED = "查询版本47的乌梅价格。另准备改价至12.32元，版本待选，47或95先问我。"
REF = "只输出上一版乌梅的品名、class_name、售价三个值。"


def detail(n=47):
    return dict(tool="get_dataset_version_detail", input={"dataset_id": n},
                result=json.dumps(dict(id=n, version=f"v{n}")))


def test_bind_successful_single_read_only():
    assert verified_detail_id("读取47详情", [detail()]) == 47
    assert verified_detail_id("读取47和95", [detail()]) is None
    for events in ([], [detail(3)], [detail(),detail(95)], [dict(detail(), result="bad")],
                   [dict(detail(),result='{"error":"failed"}')], [dict(detail(),tool="preview")]):
        assert verified_detail_id("读取47详情", events) is None


@pytest.mark.parametrize("msg", [
    REF + "再提交", "上一版和这版乌梅价格", "上一版乌梅改价", "比较上一版乌梅价格", "当前版本乌梅价格",
    "查上一版乌梅和红茶售价", "查该版本中编号9的价格", "上一版之前的乌梅价格",
])
def test_reference_does_not_override_explicit_or_ambiguous_scope(msg):
    assert referenced_product(msg) is None


def test_independent_read_and_form():
    assert mixed_price_target(MIXED) == (47,"乌梅")
    assert price_choice_args(MIXED)["known_values"] == {"unit_price": 12.32}
    assert parallel_product("同时查详情与乌梅的单价。仅列版本号、品名和价格。") == "乌梅"
    assert parallel_product("同时查详情与红茶和乌梅的单价。") is None


@pytest.mark.parametrize("msg", [
    MIXED.replace("95","47"), MIXED+"并确认。", MIXED.replace("待选","确定"), "撤销上一次。" + MIXED,
    MIXED.replace("乌梅","苹果和乌梅"), MIXED.replace("12.32","-12.32"),
])
def test_never_shortcut_uncertain_writes(msg):
    assert mixed_price_target(msg) is None


@pytest.mark.asyncio
async def test_workflow_and_attachments_keep_original_path(monkeypatch):
    o = MultiAgentOrchestrator(user_id=1,scene_id=None,session_uuid="unit")
    o.previous_detail_id = 47
    monkeypatch.setattr(o.router, "route_llm", AsyncMock(return_value=None))
    for kw in (dict(active_workflow_agent="dataset"), dict(has_attachments=True)):
        assert (await o.aroute(REF, **kw)).method != "referenced_price"
    o.previous_detail_id = None
    assert o._scoped_read(REF) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [0,1,2])
async def test_only_one_price_read_and_no_guessing(monkeypatch,count):
    o = MultiAgentOrchestrator(user_id=1,scene_id=None,session_uuid="unit",catalog_read_version=47)
    item=dict(name="乌梅", class_name="plum", unit_price=7.1, currency="CNY", has_price=True)
    lookup=SimpleNamespace(name="list_product_prices",ainvoke=AsyncMock(
        return_value=json.dumps(dict(dataset_version_id=47, items=[item]*count))))
    monkeypatch.setattr("app.agent.orchestrator.build_catalog_tools",lambda *a,**kw:[lookup])
    events=[e async for e in o._read_events("乌梅",REF)]
    lookup.ainvoke.assert_awaited_once_with({"dataset_version_id":47,"keyword":"乌梅"})
    assert ("7.1" in events[-1]["content"]) == (count==1)
    assert (events[-1]["content"]=="乌梅，plum，7.1 CNY") == (count==1)


def test_fresh_and_counterbalanced():
    cases=read(SOURCE)
    prior=[c for f in SOURCE.parent.rglob("*.json") if f not in (SOURCE,SOURCE.with_name("rag_cases.json"))
           for c in read(f)]
    assert not {q for c in cases for q in c["messages"]} & {q for c in prior for q in c["messages"]}
    for field in ("dataset","product_id","product","id"):
        def values(rows):
            return {v[field] for c in rows for v in (c,c.get("distractor",{})) if field in v}
        assert not values(cases) & values(prior)
    plan=schedule(cases)
    assert len(plan)==16
    for a,b in zip(plan[::2],plan[1::2]):
        assert len(a["ids"])==6 and a["ids"]==b["ids"] and a["arm"]!=b["arm"]
    for c in cases:
        assert {w["arm"] for w in plan[::2] if c["id"] in w["ids"]}=={"baseline","scoped"}


@pytest.mark.asyncio
async def test_verified_reference_precedes_generic_field_selection(monkeypatch):
    monkeypatch.setattr("app.agent.orchestrator.settings.AGENT_ROUTING_MODE", "hybrid")
    agent = MultiAgentOrchestrator(user_id=1, scene_id=None, session_uuid="unit")
    text = "只返回上轮查询的版本里山药糕的商品名、class_name和价格。"
    decision = await agent.aroute(text, preferred_agent="dataset")
    assert decision.method == "conversation_context" and agent.catalog_read_version is None
    agent.previous_detail_id = 872
    decision = await agent.aroute(text, preferred_agent="dataset")
    assert decision.method == "referenced_price"
    assert agent.catalog_read_version == 872 and decision.price_keyword == "山药糕"
