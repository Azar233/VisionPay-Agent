"""Read-only fast routes, experiment controls and complete regression inventory."""
import json
from collections import Counter
from unittest.mock import AsyncMock, Mock

import pytest

from app.agent.orchestrator import MultiAgentOrchestrator
from app.agent.routing import RouteDecision
from app.agent.tools.catalog_tools import price_query_version
from tools.evaluate_agent import SOURCES
from tools.profile_routes import plan_for
from tools.regress_agent import schedule

PARALLEL = "同时查询版本45详情与绿茶单价。仅返回版本号、品名和价格。"
PIPELINE = "先查版本45详情，成功后再读绿茶售价。列出版本号、品名、商品 ID、class_name 和价格。"


@pytest.fixture
def agent(monkeypatch):
    monkeypatch.setattr("app.agent.orchestrator.settings.AGENT_ROUTING_MODE", "hybrid")
    instance = MultiAgentOrchestrator(user_id=1, scene_id=None, session_uuid="test", catalog_read_version=45)
    instance.router.route_llm = AsyncMock(return_value=RouteDecision.single("catalog", "llm", 1, "fallback"))
    return instance


@pytest.mark.asyncio
@pytest.mark.parametrize("question,mode", [(PARALLEL, "parallel"), (PIPELINE, "pipeline")])
async def test_read_projection_skips_only_planner(agent, question, mode):
    assert price_query_version(question) == 45
    decision = await agent.aroute(question)
    assert decision.method == "projection"
    assert decision.agents == ["dataset", "catalog"]
    assert decision.execution_mode == mode
    agent.router.route_llm.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("context", [
    {"preferred_agent": "catalog"}, {"active_workflow_agent": "dataset"}, {"has_attachments": True}
])
async def test_context_blocks_shortcut(agent, context):
    assert (await agent.aroute(PARALLEL, **context)).method != "projection"


@pytest.mark.parametrize("question", [
    "确认改价后" + PARALLEL, "删除样品并" + PARALLEL, "同时" + PIPELINE,
    "查询库存并" + PARALLEL, "参考版本31，" + PARALLEL, "请不要并行，" + PARALLEL,
    "先查绿茶单价再读版本45详情。只列版本号、品名和价格。",
    "先查版本45详情，失败后再查绿茶单价。只列版本号、品名和价格。",
    PARALLEL + "再提交改价预览。", PARALLEL.replace("同时", ""),
])
def test_ambiguous_or_unsafe_request_requires_planning(agent, question):
    assert agent._projection_route(question) is None


def test_projection_requires_bound_scope_and_no_custom_instructions(agent):
    agent.catalog_read_version = None
    assert agent._projection_route(PARALLEL) is None
    agent.catalog_read_version = 45
    agent.choose_price_version = True
    assert agent._projection_route(PARALLEL) is None
    agent.choose_price_version = False
    agent.custom_instructions = "用英文回答"
    assert agent._projection_route(PARALLEL) is None


def test_full_inventory_and_counterbalanced_pairs():
    history = {t["id"] for t in schedule()}
    added = {t["id"] for name in ("precision", "verify", "batch", "acceptance", "latency", "supervision", "tail")
             for t in schedule(name)}
    assert history.isdisjoint(added)
    assert {t["id"] for t in schedule("full")} == history | added
    assert len(history) == 346 and len(added) == 126
    cases = [c for name in ("supervision", "tail") for c in json.loads(SOURCES[name].read_text("utf8"))]
    plan = plan_for(cases)
    assert len(plan) == 16
    for a, b in zip(plan[::2], plan[1::2]):
        assert a["ids"] == b["ids"] and len(a["ids"]) == 6
        assert {a["arm"], b["arm"]} == {"baseline", "projection"}
    for case in cases:
        assert Counter(w["arm"] for w in plan[::2] if case["id"] in w["ids"]) == {"baseline": 1, "projection": 1}


@pytest.mark.parametrize("tokens,failures", [(None, []), (1200, ["stream_error"])])
def test_interrupted_profile_stops_before_next_wave(monkeypatch, tmp_path, tokens, failures):
    from tools import profile_routes

    monkeypatch.setattr(profile_routes.meter, "barrier", Mock(), raising=False)
    monkeypatch.setattr(profile_routes.meter, "profile", Mock(return_value={
        "failures": failures, "total_tokens": tokens,
    }))
    with pytest.raises(RuntimeError, match="Incomplete model response"):
        profile_routes.run_case((tmp_path, 1, "projection", "tail-01", "tail"))
