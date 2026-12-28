"""Price intent boundaries, including explicit replacement vs independent cards."""
import json

import pytest

from app.agent.price_intent import needs_price_choice, withdrawal, withdraw_price_card
from app.agent.tools.interaction_tools import build_interaction_tools
from app.entity.db_models import AgentPendingOperation, ChatMessage, ChatSession
from app.services.agent_confirmation_service import AgentConfirmationError, agent_confirmation_service
from tools.evaluate_agent import seed


@pytest.mark.parametrize("message", [
    "请不要取消上一张卡，再给另一版开一张",
    "保留原请求，另外改价",
    "追加一张改价预览",
    "如何撤回旧卡？",
    "取消上一张订单",
    "旧卡不要撤销，另外生成一张。",
])
def test_not_a_replacement(message):
    assert not withdrawal(message)


def test_ambiguous_price_form_discards_read_identity(monkeypatch):
    from app.agent.tools import interaction_tools

    assert needs_price_choice("先查现价，改价版本还没定")
    assert not needs_price_choice("选定版本81，目标价8元")
    choices = [{"label": "A", "value": 81}, {"label": "B", "value": 91}]
    monkeypatch.setitem(interaction_tools._DYNAMIC_OPTION_RESOLVERS, "dataset_version_id", lambda: choices)
    tool, = build_interaction_tools("catalog", choose_version=True)
    form = json.loads(tool.invoke({
        "purpose": "catalog.update_price",
        "known_values": {"dataset_version_id": 81, "product_id": 25, "unit_price": 8.5},
        "option_overrides": {"dataset_version_id": choices[:1]},
    }))
    assert form["known_values"] == {"unit_price": 8.5}
    fields = {f["name"]: f for f in form["fields"]}
    assert fields["dataset_version_id"]["options"] == choices
    assert "default" not in fields["product_id"] and "default" not in fields["dataset_version_id"]


def test_targeted_withdrawal_preserves_independent_cards(db_session):
    db = db_session
    seed(db, dict(kind="write", dataset=81, initial=3.5, product_id=11, product="苹果",
                  distractor=dict(dataset=91, product_id=12, price=4.5)))
    session = db.query(ChatSession).filter_by(session_uuid="eval").one()
    cards = []
    for version, product in [(81, 11), (91, 12)]:
        preview = agent_confirmation_service.create_preview(
            db, user_id=1, username=None, session_uuid="eval", action="catalog.update_price",
            parameters={"dataset_version_id": version, "product_id": product, "unit_price": 7.25},
        )
        cards.append(preview)
    db.add(ChatMessage(session_id=session.id, role="assistant", content="两张预览",
                       tool_calls={"confirmations": [{"action": c["action"], "operation_uuid": c["operation_uuid"]}
                                                    for c in cards]}))
    db.commit()
    db.expire_all()
    assert not withdraw_price_card(db, session, "撤回上一张卡")[0]
    assert db.query(AgentPendingOperation).filter_by(status="pending").count() == 2
    ok, text = withdraw_price_card(db, session, "取消版本81的改价")
    assert ok and "已取消" in text
    assert db.query(AgentPendingOperation).filter_by(status="pending").one().operation_uuid == cards[1]["operation_uuid"]
    with pytest.raises(AgentConfirmationError, match="cancelled"):
        agent_confirmation_service.confirm(
            db, user_id=1, username=None, operation_uuid=cards[0]["operation_uuid"],
            confirmation_token=cards[0]["confirmation_token"], idempotency_key="old",
        )


@pytest.mark.asyncio
async def test_choice_fallback_does_not_transfer_read_values(monkeypatch):
    from app.agent.price_intent import price_choice_form
    from app.agent.tools import interaction_tools

    monkeypatch.setitem(interaction_tools._DYNAMIC_OPTION_RESOLVERS, "dataset_version_id", lambda: [])
    form = await price_choice_form("查81版本的现价是否8元，改价到12.50元的目标版本待选。")
    assert form["known_values"] == {"unit_price": 12.5}
    assert not needs_price_choice("不确定价格，帮我查现价")


def test_revised_price_form_is_sent_and_saved_once(client, db_session, monkeypatch):
    from app.api import chat
    from app.agent.routing import RouteDecision
    from tools.evaluate_agent import read_turn

    user = seed(db_session, dict(kind="write", dataset=81, initial=3.5))
    monkeypatch.setitem(client.app.dependency_overrides, chat.get_current_user, lambda: user)
    monkeypatch.setattr(chat.settings, "DEEPSEEK_API_KEY", "offline")

    async def route(self, *args, **kwargs):
        return RouteDecision.single("catalog", "test", 1, "test")

    async def stream(self, *args, **kwargs):
        for i, values in enumerate([{"target_price": 8.37}, {"unit_price": 8.37}]):
            yield {"type": "input_form", "agent": "catalog", "form": {
                "purpose": "catalog.update_price", "form_id": str(i), "known_values": values,
            }}

    monkeypatch.setattr(chat.MultiAgentOrchestrator, "aroute", route)
    monkeypatch.setattr(chat.MultiAgentOrchestrator, "stream", stream)
    events = read_turn(client, "改价版本未定，先让我选，调价为8.37元。")
    form, = [e["form"] for e in events if e["type"] == "input_form"]
    assert form["known_values"] == {"unit_price": 8.37}
    db_session.expire_all()
    assert db_session.query(ChatMessage).filter_by(role="assistant").one().tool_calls["input_form"] == form


@pytest.mark.parametrize("text", [
    "版本61商品7改价，请生成表单收集金额",
    "给版本61的7号商品打开改价表单",
    "请为商品编号7调价，数据集61，给我填单界面",
])
def test_blank_price_form_target(text):
    from app.agent.price_intent import price_form_target

    assert price_form_target(text) == {"dataset_version_id": 61, "product_id": 7}


@pytest.mark.parametrize("text", [
    "版本61商品7改价表单怎么填？",
    "版本61商品7不要打开改价表单",
    "版本61商品7改价表单，先查价",
    "版本61商品7改价，金额8.90，给出表单",
    "撤销版本61商品7改价表单",
    "版本61和62有冲突，给我改价表单",
    "版本61商品7改价表单和样品补录",
    "版本61商品7的改价表单，另一个版本也要",
])
def test_mixed_or_uncertain_intent_keeps_planner(text):
    from app.agent.price_intent import price_form_target

    assert price_form_target(text) is None
