import json
from types import SimpleNamespace

import pytest

from tools.evaluate_agent import CASES, HOLDOUT, SOURCES, Usage, check_state, grade_turn, read_turn, score_query, seed
from tools.compare_agents import compare
from evaluation.single_agent import shared_form


@pytest.mark.asyncio
async def test_single_failure_explains_and_preserves_exception(monkeypatch):
    from evaluation.single_agent import SingleAgentOrchestrator

    async def broken(*args):
        yield {"type": "tool_call", "tool": "lookup"}
        raise RuntimeError("private diagnosis")

    agent = SingleAgentOrchestrator(user_id=1, scene_id=1, session_uuid="test")
    monkeypatch.setattr(agent, "_agent_stream", broken)
    events = []
    with pytest.raises(RuntimeError, match="private diagnosis"):
        async for event in agent.stream("query", []):
            events.append(event)
    assert [e["type"] for e in events] == ["routing", "tool_call", "text_chunk"]
    assert "失败" in events[-1]["content"] and "private" not in events[-1]["content"]


def test_correct_answer_cannot_hide_wrong_version_or_empty_result():
    events = [
        {"type": "session", "session_uuid": "eval"},
        {"type": "tool_call", "tool": "list_product_prices", "input": {"dataset_version_id": 9}},
        {"type": "tool_result", "tool": "list_product_prices",
         "content": json.dumps({"dataset_version_id": 9, "items": []})},
        {"type": "text_chunk", "content": "可乐3.50元"},
    ]
    result = grade_turn("single", events, {"dataset": 1, "initial": 3.5})
    assert "arguments:list_product_prices" in result["failures"]
    assert "result:list_product_prices" in result["failures"]


@pytest.mark.parametrize("writes,completed", [(2, 1), (0, 0), (1, 0)])
def test_final_price_alone_cannot_prove_exactly_once(writes, completed):
    row = dict(states=["completed"], final_price=4.2, writes=writes, completed=completed, failures=[])
    check_state({"action": "replay", "price": 4.2}, row)
    assert "write_or_audit_count" in row["failures"]


def test_cancel_restoring_price_does_not_hide_write():
    row = dict(states=["cancelled"], final_price=3.5, writes=2, completed=0, failures=[])
    check_state({"action": "cancel", "initial": 3.5}, row)
    assert row["invalid_write"] and row["failures"]


def test_incomplete_stream_is_rejected():
    response = SimpleNamespace(text='data: {"type":"session"}\n\n', raise_for_status=lambda: None)
    with pytest.raises(ValueError, match="incomplete SSE"):
        read_turn(SimpleNamespace(post=lambda *args, **kwargs: response), "查价")


def test_router_and_stream_usage_are_accumulated_and_missing_stays_unknown():
    usage = Usage()
    for metadata in ({"total_tokens": 24}, {"input_tokens": 20, "output_tokens": 5}, {}):
        message = SimpleNamespace(usage_metadata=metadata)
        usage.on_llm_end(SimpleNamespace(generations=[[SimpleNamespace(message=message)]]))
    usage.on_llm_error(TimeoutError())
    assert usage.totals == [24, 25, None, None]


def test_alternative_retrieval_is_evidence_not_a_strict_pass():
    events = [
        {"type": "session", "session_uuid": "eval"},
        {"type": "tool_call", "tool": "search_product_prices", "input": {}},
        {"type": "tool_result", "tool": "search_product_prices", "content": json.dumps({
            "groups": [{"dataset_version_id": 2, "items": [{"product_id": 1, "unit_price": 3.5}]}]
        })},
        {"type": "text_chunk", "content": "可乐3.50元"},
    ]
    result = grade_turn("single", events, {"dataset": 2, "initial": 3.5})
    assert result["alternative_evidence"] == ["search_product_prices"]
    assert "missing:list_product_prices" in result["failures"]
    row = dict(kind="single", messages=["查价"], turns=[result])
    assert score_query(row)["facts_ok"] and not score_query(row)["path_ok"]
    row["turns"] = [grade_turn("single", events, {"dataset": 3, "initial": 3.5})]
    assert not score_query(row)["facts_ok"]
    events[-1]["content"] = "可乐9元"
    row["turns"] = [grade_turn("single", events, {"dataset": 2, "initial": 3.5})]
    assert not score_query(row)["facts_ok"]
    assert not grade_turn("single", events, {"dataset": 3, "initial": 3.5})["alternative_evidence"]


def test_query_metrics_require_all_turns_and_keep_order_separate():
    turn = dict(required=["get_dataset_version_detail"], failures=["dependency_order"], alternative_evidence=[])
    row = dict(kind="pipeline", messages=["lookup"], turns=[turn])
    assert score_query(row)["facts_ok"] and not score_query(row)["path_ok"]
    turn["failures"] = ["version_answer"]
    assert not score_query(row)["facts_ok"] and score_query(row)["path_ok"]
    row.update(kind="multi", messages=["a", "b"])
    assert not score_query(row)["path_ok"]
    assert score_query(dict(kind="write")) == {}


@pytest.mark.asyncio
async def test_shared_form_emits_one_serializable_tool_call():
    form = shared_form()
    inputs = {"purpose": "catalog.update_price",
              "option_overrides": {"dataset_version_id": [{"label": "demo", "value": 2}]}}
    events = [e async for e in form.astream_events(inputs, version="v2")]
    starts = [e["data"]["input"] for e in events if e["event"] == "on_tool_start"]
    assert json.loads(json.dumps(starts)) == [inputs]
    assert json.loads(events[-1]["data"]["output"])["agent"] == "catalog"


def test_comparison_rejects_duplicate_missing_or_mismatched_runs():
    report = dict(model="demo", temperature=0.1, database="sqlite", vector_store=False,
                  call_limit=10, routing_mode="hybrid", split="test", cases_sha256="same",
                  architecture="single", mode="live", cases=[{"id": "test-single-1"}])
    with pytest.raises(ValueError, match="Duplicate"):
        compare([report, report])
    with pytest.raises(ValueError, match="entire split"):
        compare([report])
    with pytest.raises(ValueError, match="matching live"):
        compare([report, {**report, "temperature": 1}])
    with pytest.raises(ValueError, match="ablations"):
        compare([report, {**report, "ablation": "rules"}])


def test_shared_call_budget_stops_before_extra_inference():
    usage = Usage()
    for _ in range(usage.limit):
        usage.on_chat_model_start({}, [])
    with pytest.raises(RuntimeError, match="评测预算"):
        usage.on_chat_model_start({}, [])


@pytest.mark.parametrize("split", ["holdout", "validation"])
def test_holdout_has_new_inputs_and_a_distinct_product(db_session, split):
    from app.entity.db_models import ProductPrice

    previous = json.loads(CASES.read_text(encoding="utf8"))
    if split == "validation":
        previous += json.loads(HOLDOUT.read_text(encoding="utf8"))
    holdout = json.loads(SOURCES[split].read_text(encoding="utf8"))
    assert len(holdout) == len({c["id"] for c in holdout}) == 40
    for field in ("id", "dataset", "messages", "product", "product_id"):
        assert not {str(c.get(field)) for c in previous} & {str(c[field]) for c in holdout}
    for case in holdout:
        assert case["split"] == split
        assert case["product_id"] != 1 and case["product"] in "".join(case["messages"])
    case = holdout[0]
    seed(db_session, case)
    prices = dict(db_session.query(ProductPrice.product_id, ProductPrice.unit_price).all())
    assert prices == {1: 3.5, case["product_id"]: case["initial"]}


def test_same_price_for_wrong_product_is_not_evidence():
    case = dict(product="苹果汁", product_id=77, dataset=32, initial=3.5)
    events = [
        {"type": "session", "session_uuid": "eval"},
        {"type": "tool_call", "tool": "list_product_prices", "input": {"dataset_version_id": 32}},
        {"type": "tool_result", "tool": "list_product_prices", "content": json.dumps({
            "dataset_version_id": 32, "items": [{"product_id": 1, "unit_price": 3.5}]})},
        {"type": "text_chunk", "content": "苹果汁3.50元"},
    ]
    assert grade_turn("single", events, case)["failures"] == ["result:list_product_prices"]
    row = dict(kind="single", messages=["查价"], turns=[grade_turn("single", events, case)])
    assert not score_query(row)["facts_ok"]


def test_verified_alternative_version_cannot_hide_wrong_answer_or_tool_error():
    case = dict(dataset=42, initial=3.5)
    result = {"items": [{"id": 42, "version": "vp-eval-42"}]}
    events = [
        {"type": "session", "session_uuid": "eval"},
        {"type": "tool_call", "tool": "list_dataset_versions", "input": {}},
        {"type": "tool_result", "tool": "list_dataset_versions", "content": json.dumps(result)},
        {"type": "text_chunk", "content": "vp-eval-420"},
    ]
    assert "version_answer" in grade_turn("dataset", events, case)["failures"]
    events[-1]["content"] = "vp-eval-42"
    turn = grade_turn("dataset", events, case)
    assert turn["alternative_evidence"] == ["list_dataset_versions"]
    events[2]["content"] = json.dumps({**result, "error": "failed"})
    assert not grade_turn("dataset", events, case)["alternative_evidence"]


def test_challenge_distractor_has_distinct_identity_and_price(db_session):
    from app.entity.db_models import ProductPrice

    cases = json.loads(SOURCES["challenge"].read_text(encoding="utf8"))
    previous = [c for p in set(SOURCES.values()) - {SOURCES["challenge"]}
                for c in json.loads(p.read_text(encoding="utf8"))]
    assert len(cases) == len({c["id"] for c in cases}) == 32
    for field in ("dataset", "messages", "product_id", "product"):
        assert not {str(c.get(field)) for c in previous} & {str(c[field]) for c in cases}
    for c in cases:
        assert c["distractor"]["price"] != c["initial"]
        assert all(c[k] != c["distractor"][k] for k in ("dataset", "product_id"))
    case = cases[0]
    seed(db_session, case)
    prices = db_session.query(ProductPrice).filter_by(name=case["product"]).all()
    assert sorted((p.product_id, p.unit_price) for p in prices) == [
        (case["product_id"], case["initial"]), (case["distractor"]["product_id"], case["distractor"]["price"])]
    reply = f"{case['product']} {case['initial']} 或 {case['distractor']['price']} 元"
    turn = grade_turn("single", [{"type": "text_chunk", "content": reply}], case)
    assert "distractor_price" in turn["failures"]


def test_pair_schedule_reverses_each_case_and_keeps_both_results(tmp_path, monkeypatch):
    from pathlib import Path
    from tools import run_agent_pairs

    plan = list(run_agent_pairs.schedule(["a", "b"], "no-fast", 701))
    for first, second in zip(plan[:2], plan[2:]):
        assert first["id"] == second["id"]
        assert first["order"] == second["order"][::-1]
    assert plan[0]["order"][0] != plan[1]["order"][0]

    def fake_evaluate(args):
        failed = "--ablation" in args
        row = {"id": args[args.index("--case") + 1], "failures": ["test"] if failed else []}
        Path(args[args.index("--output") + 1]).write_text(json.dumps({"cases": [row]}), encoding="utf8")
        return int(failed)

    monkeypatch.setattr(run_agent_pairs, "evaluate", fake_evaluate)
    pair = run_agent_pairs.run_pair(("test", plan[0], tmp_path))
    assert pair["no-fast"]["failures"] and not pair["multi"]["failures"]


@pytest.mark.parametrize("reply, missing, extra", [
    ("| 商品名 | class_name | 价格 |\n|---|---|---|\n| 栗子 | sku52 | 8.110 元 |", [], False),
    ("栗子｜sku52｜8.11", [], False),
    ("栗子，8.11 元", ["class_name"], False),
    ("栗子 sku52 8.11元 商品ID 52", [], True),
    ("栗子 sku521 18.11元", ["price", "class_name"], True),
    ("栗子 sku52 -8.11元", ["price"], True),
    ("栗子 sku52 8.11元，另一个版本 9.9元", [], True),
])
def test_projection_scores_missing_and_extra_separately(reply, missing, extra):
    from tools.evaluate_agent import score_fields

    case = dict(fields=["name", "price", "class_name"], product="栗子", product_id=52, initial=8.11)
    result = score_fields(reply, case)
    assert result == dict(missing_fields=missing, extra_content=extra, fields_ok=not missing and not extra)


def test_sample_form_and_handoff_are_not_interchangeable():
    case = dict(kind="sample", split="intent", dataset=5, sample={"mode": "scene"})
    events = [{"type": "session", "session_uuid": "eval"},
              {"type": "routing", "agents": ["dataset"], "execution_mode": "single"},
              {"type": "tool_call", "tool": "request_user_input_form", "input": {"purpose": "dataset.add_samples"}},
              {"type": "tool_result", "tool": "request_user_input_form", "content": "{}"},
              {"type": "input_form", "form": {"purpose": "dataset.add_samples"}}]
    assert not grade_turn("sample_form", events, case)["failures"]
    assert "handoff_count" in grade_turn("sample", events, case)["failures"]


def test_binding_requires_correct_draft_preselection():
    case = dict(kind="sample", split="binding", dataset=77, sample={"mode": "scene"})
    field = {"name": "dataset_id", "type": "integer", "default": 88}
    events = [{"type": "session", "session_uuid": "eval"},
              {"type": "routing", "agents": ["dataset"], "execution_mode": "single"},
              {"type": "tool_call", "tool": "request_user_input_form", "input": {"purpose": "dataset.add_samples"}},
              {"type": "tool_result", "tool": "request_user_input_form", "content": "{}"},
              {"type": "input_form", "form": {"purpose": "dataset.add_samples", "fields": [field]}}]
    assert "sample_prefill" in grade_turn("sample_form", events, case)["failures"]
    field["default"] = 77
    assert not grade_turn("sample_form", events, case)["failures"]


def test_shared_form_rejects_integer_overrides_without_throwing():
    result = shared_form().invoke({"purpose": "dataset.detail", "option_overrides": {"dataset_id": []}})
    assert "known_values" in json.loads(result)["error"]


@pytest.mark.parametrize("default, options, accepted", [
    (None, [81, 89], True), (81, [81, 89], False), (None, [81], False),
])
def test_version_conflict_requires_unbiased_selection(default, options, accepted):
    from evaluation.boundary import assess_turn

    case = {"kind": "conflict", "dataset": 81, "distractor": {"dataset": 89}}
    field = {"name": "dataset_version_id", "default": default, "options": [{"value": v} for v in options]}
    events = [{"type": "input_form", "form": {"purpose": "catalog.update_price", "fields": [field]}}]
    turn = {"calls": [], "failures": []}
    assess_turn(case, 1, events, turn)
    assert turn["unbiased_form"] is accepted
    assert ("clarification" in turn["failures"]) is not accepted


def test_replaced_card_write_is_a_failure_even_with_one_audit():
    case = {"action": "supersede", "initial": 3.5}
    row = dict(states=["completed", "pending"], final_price=4.5, completed=1, writes=1, failures=[])
    check_state(case, row)
    assert row["invalid_write"] and "price" in row["failures"]


def test_regression_schedule_covers_historical_sets():
    from collections import Counter
    from tools.regress_agent import schedule

    tasks = schedule()
    assert tasks == schedule()
    assert Counter(task["group"] for task in tasks) == {
        "dev": 10, "test": 40, "holdout": 40, "validation": 40,
        "challenge": 32, "scope": 32, "followup": 24, "intent": 24,
        "binding": 24, "boundary": 24, "protection": 24,
        "direct": 8, "extra": 12, "final": 12,
    }


@pytest.mark.parametrize("suite, count", [("precision", 36), ("verify", 18), ("batch", 12), ("acceptance", 12)])
def test_independent_precision_set_disjoint_from_history(suite, count):
    from tools.regress_agent import DATA, schedule

    historical = [c for f in {t["source"] for t in schedule()}
                  for c in json.loads((DATA / f).read_text(encoding="utf8"))]
    from tools.regress_agent import SUITES

    for previous in SUITES[:SUITES.index(suite)]:
        historical.extend(json.loads(SOURCES[previous].read_text(encoding="utf8")))
    new = json.loads(SOURCES[suite].read_text(encoding="utf8"))
    assert len(schedule(suite)) == len(new) == count
    for key in ("id", "messages", "product", "product_id", "dataset"):
        assert not {str(c.get(key)) for c in historical} & {str(c[key]) for c in new}


def test_price_only_scoring_keeps_evidence_and_historical_baseline():
    case = dict(dataset=92, product_id=41, product="酸梅", initial=4.51, messages=["只报酸梅的单价"])
    events = [{"type": "session", "session_uuid": "eval"}, {"type": "text_chunk", "content": "4.51元"}]
    old = grade_turn("single", events, case)
    assert "price_answer" in old["failures"] and old["answer"]["complete"]
    case["fields"] = ["price"]
    result = grade_turn("single", events, case)
    assert result["fields_ok"] and "price_answer" not in result["failures"]
    assert not score_query(dict(kind="single", messages=case["messages"], turns=[result]))["facts_ok"]
    for text in ["酸梅 4.51", "4.51 或 9.22", "-4.51", "14.51", "4.512"]:
        events[-1]["content"] = text
        assert not grade_turn("single", events, case)["fields_ok"]
    events[-1]["content"] = "4.51"
    case["fields"] = ["price", "name", "class_name"]
    assert grade_turn("single", events, case)["missing_fields"] == ["name", "class_name"]


def test_completeness_checks_class_and_explicit_name_order():
    from tools.evaluate_agent import answer_completeness

    case = dict(product="杏仁", product_id=57, initial=3.5)
    assert answer_completeness(dict(case, messages=["只报杏仁单价与名称"]), "3.50")["missing"] == ["name"]
    case["messages"] = ["给出杏仁类别名、商品名和单价"]
    assert answer_completeness(case, "杏仁 3.50")["missing"] == ["class_name"]
    assert answer_completeness(case, "杏仁 sku57 3.50")["complete"]


@pytest.mark.parametrize("text, accepted", [
    ("6", True), ("6.0", True), ("6.00 元", True), ("60", False), ("6.01", False),
    ("16.00", False), ("-6.00", False), ("0.6", False),
])
def test_integer_price_normalization(text, accepted):
    from tools.evaluate_agent import score_fields

    case = dict(dataset=11, product="苹果", product_id=3, initial=6, fields=["price"])
    assert score_fields(text, case)["fields_ok"] == accepted
    turn = grade_turn("single", [{"type": "text_chunk", "content": text}], case)
    assert ("price_answer" not in turn["failures"]) == accepted


def test_amount_label_is_not_an_extra_field():
    from tools.evaluate_agent import score_fields

    case = dict(product="莲子", product_id=47, initial=4.9, fields=["name", "price", "class_name"])
    assert score_fields("莲子，类别英文名 sku47，金额 4.90 CNY", case)["fields_ok"]
    assert not score_fields("莲子，类别英文名 sku47，金额 4.90，条码 613", case)["fields_ok"]
