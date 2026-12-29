import json
from collections import Counter

import pytest

from tools.evaluate_agent import Usage, grade_turn
from tools.regress_agent import DATA, schedule


def test_robustness_is_held_out():
    full = schedule("full21")
    assert [len(schedule(k)) for k in ("history", "full")] == [346, 472]
    assert len(full) == 496
    fresh = schedule("robustness")
    assert Counter(t["group"] for t in fresh) == dict(negation=8, switch=8, ambiguity=8, mixed=8)
    old = [case for source in {t["source"] for t in full}
           for case in json.loads((DATA / source).read_text(encoding="utf8"))]
    new = json.loads((DATA / "robustness.json").read_text(encoding="utf8"))

    def identifiers(cases, key):
        return {obj[key] for case in cases for obj in (case, case.get("distractor", {})) if key in obj}

    for key in ("id", "product", "dataset", "product_id"):
        assert identifiers(new, key).isdisjoint(identifiers(old, key))
    assert {m for c in new for m in c["messages"]}.isdisjoint(m for c in old for m in c["messages"])


def test_text_only_clarification():
    case = dict(split="intent", dataset=123, initial=2.4, distractor=dict(price=3.1))

    def errors(reply, *events):
        stream = [dict(type="session", session_uuid="eval"),
                  dict(type="routing", execution_mode="single", agents=["catalog"]),
                  *events, dict(type="text_chunk", content=reply)]
        return grade_turn("ask", stream, case)["failures"]

    question = "您想选哪个版本？"
    assert not errors(question)
    assert "missing_question" in errors("已有两个版本。")
    assert "quoted_before_clarification" in errors("售价3.10元。" + question)
    assert "lookup_before_clarification" in errors(
        question, dict(type="tool_call", tool="list_product_prices", input={}))
    assert "unexpected_form" in errors(question, dict(type="input_form"))


def test_call_limit_is_enforced():
    usage = Usage()
    for _ in range(usage.limit):
        usage.on_chat_model_start({}, [])
    assert not usage.exhausted
    with pytest.raises(RuntimeError, match="预算"):
        usage.on_chat_model_start({}, [])
    assert usage.exhausted and usage.calls == usage.limit
