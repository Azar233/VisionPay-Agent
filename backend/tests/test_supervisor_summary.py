"""Checks for the Supervisor shortcut, field grading and counterbalanced experiment."""
import json
from collections import Counter

import pytest

from app.agent.orchestrator import MultiAgentOrchestrator
from tools.evaluate_agent import SOURCES, grade_turn
from tools.profile_supervisor import ARMS, schedule
from tools.summarize_profile import metrics

QUESTION = "并行查询版本45详情和绿茶单价。仅返回完整版本号、品名和价格。"


@pytest.fixture
def agent():
    return MultiAgentOrchestrator(user_id=1, scene_id=None, session_uuid="test", catalog_read_version=45)


def evidence(**overrides):
    detail = dict(id=45, version="v45")
    item = dict(name="绿茶", has_price=True, unit_price=0, currency="CNY")
    prices = dict(dataset_version_id=45, version="v45", items=[item])
    prices.update(overrides)
    return {key: [dict(type="tool_result", tool=name, content=json.dumps(data))]
            for key, name, data in [("dataset", "get_dataset_version_detail", detail),
                                    ("catalog", "list_product_prices", prices)]}


@pytest.mark.asyncio
async def test_hybrid_uses_live_result_and_direct_uses_only_drafts(agent):
    async def run():
        return [event async for event in agent._supervisor_summary(
            {"dataset": "版本", "catalog": "草稿"}, evidence(), ["dataset", "catalog"], QUESTION, [])]

    event, = await run()
    assert event["merge"] == "structured"
    assert event["content"] == "v45 · 绿茶：0 CNY"
    agent.summary_strategy = "direct"
    event, = await run()
    assert event["content"] == "【dataset】\n版本\n\n【catalog】\n草稿"


@pytest.mark.parametrize("change", [
    dict(version="v46"), dict(dataset_version_id=46), dict(is_default_scope=True),
    dict(error="unavailable"), dict(items=[]), dict(items=[dict(name="绿茶")]*2),
    dict(items=[dict(name="绿茶", has_price=False, unit_price=3, currency="CNY")]),
    dict(items=[dict(name="茶", has_price=True, unit_price=3, currency="CNY")]),
])
def test_inconsistent_evidence_needs_supervisor(agent, change):
    assert agent._structured_summary(evidence(**change), QUESTION, None) is None


@pytest.mark.parametrize("event", ["input_form", "confirmation_required", "error", "tool_result"])
def test_additional_event_needs_supervisor(agent, event):
    data = evidence()
    data["catalog"].append(dict(type=event))
    assert agent._structured_summary(data, QUESTION, None) is None


def test_non_projection_needs_supervisor(agent):
    for question in [QUESTION + "还要商品 ID", "请解释。" + QUESTION, QUESTION.replace("绿茶", "绿茶和红茶")]:
        assert agent._structured_summary(evidence(), question, None) is None
    assert agent._structured_summary(evidence(), QUESTION, [{"role": "user"}]) is None
    agent.custom_instructions = "表格"
    assert agent._structured_summary(evidence(), QUESTION, None) is None


def test_sku_does_not_substitute_for_product_id():
    case = json.loads(SOURCES["supervision"].read_text(encoding="utf8"))[-1]
    text = f"vp-eval-{case['dataset']} {case['product']} {case['initial']} sku{case['product_id']}"
    turn = grade_turn(case["kind"], [dict(type="text_chunk", content=text)], case)
    assert "product_answer" in turn["failures"]
    assert turn["answer"]["missing"] == ["product_id"]
    assert not turn["answer"]["complete"]
    assert "class_answer" not in turn["failures"]


@pytest.mark.parametrize("split", ["supervision", "tail"])
def test_balanced_positions_and_new_tasks(split):
    cases = json.loads(SOURCES[split].read_text(encoding="utf8"))
    plan = schedule(cases, 1801)
    assert len(plan) == len(cases) * 3 // 2 and all(len(w["ids"]) == 6 for w in plan)
    for case in cases:
        positions = Counter((i % 3, w["arm"]) for i, w in enumerate(plan) if case["id"] in w["ids"])
        assert positions == {(pos, arm): 1 for pos in range(3) for arm in ARMS}


def test_tail_keeps_failures():
    template = dict.fromkeys("strict facts path invalid writes direct tokens calls tool_calls tool_ms".split(), 0)
    assert metrics([dict(template, ms=i) for i in range(1, 55)])["p95"] == 52


@pytest.mark.parametrize("pid,label", [(0, "green"), (4, ""), (False, "green"), (4, "green|tea"), (None, None)])
def test_five_fields_require_real_id_and_class(agent, pid, label):
    question = "分头查版本45详情与绿茶单价。请返回版本号、品名、商品 ID、类别英文名和价格。"
    item = dict(name="绿茶", has_price=True, unit_price=5, currency="CNY", product_id=pid, class_name=label)
    assert agent._structured_summary(evidence(items=[item]), question, []) is None
    item.update(product_id=403, class_name="green")
    assert agent._structured_summary(evidence(items=[item]), question, []) == (
        "v45 · 绿茶：5 CNY · 商品 ID 403 · class_name green"
    )


@pytest.mark.parametrize("prefix", ["对比版本46，", "查红茶单价，再", "按八折换算，", "请用 JSON，"])
def test_mixed_requests_are_not_projected(agent, prefix):
    assert agent._structured_summary(evidence(), prefix + QUESTION, None) is None
