"""Run from backend with python -m tools.evaluate_agent (isolated process)."""

import argparse
import asyncio
import hashlib
import json
import math
import re
import statistics
import time
from collections import Counter
from contextlib import ExitStack
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from langchain_core.callbacks import BaseCallbackHandler
from sqlalchemy import create_engine, event

from app.config.settings import settings

CASES = Path(__file__).resolve().parents[1] / "evaluation" / "agent_cases.json"
HOLDOUT = CASES.with_name("agent_holdout.json")
SOURCES = {"dev": CASES, "test": CASES, "holdout": HOLDOUT,
           "tail": CASES.with_name("tail.json"),
           "supervision": CASES.with_name("supervision.json"),
           "latency": CASES.with_name("latency.json"),
           "acceptance": CASES.with_name("acceptance.json"),
           "batch": CASES.with_name("batch.json"),
           "verify": CASES.with_name("verify.json"),
           "precision": CASES.with_name("precision.json"),
           "validation": CASES.with_name("agent_validation.json"),
           "challenge": CASES.with_name("agent_challenge.json"),
           "scope": CASES.with_name("agent_scope.json"),
           "followup": CASES.with_name("agent_followup.json"),
           "intent": CASES.with_name("agent_intent.json"),
           "binding": CASES.with_name("agent_binding.json"),
           "boundary": CASES.with_name("agent_boundary.json"),
           "protection": CASES.with_name("agent_protection.json")}


class Usage(BaseCallbackHandler):
    """Count router, specialist and summary calls, including non-streaming calls."""

    raise_error = True
    run_inline = True
    limit = 10

    def __init__(self):
        self.totals = []
        self.calls = 0
        self.exhausted = False

    def on_chat_model_start(self, serialized, messages, **kwargs):
        if self.calls >= self.limit:
            self.exhausted = True
            raise RuntimeError("模型调用次数超出评测预算")
        self.calls += 1

    def on_llm_end(self, response, **kwargs):
        from app.agent.usage import usage_metadata

        message = response.generations[0][0].message
        self.totals.append((usage_metadata(message) or {}).get("total_tokens"))

    def on_llm_error(self, error, **kwargs):
        self.totals.append(None)


def seed(db, case):
    from app.entity.db_models import (
        ChatSession, DatasetClassMapping, DatasetVersion, DetectionScene,
        Product, ProductPrice, User,
    )

    user = User(id=1, username="evaluation", email="eval@example.com", hashed_password="!")
    dataset = case["dataset"]
    products = [(1, "可乐", "cola", case["initial"])]
    if "product_id" in case:
        products = [(1, "可乐", "cola", 3.5),
                    (case["product_id"], case["product"], "sku" + str(case["product_id"]), case["initial"])]
    db.add_all([
        user,
        User(id=2, username="other", email="other@example.com", hashed_password="!"),
        ChatSession(user_id=1, session_uuid="eval", title="评测", status="active", message_count=0),
        DetectionScene(id=1, name="eval", display_name="评测", category="retail",
                       class_names=[p[2] for p in products], created_by=1),
        DatasetVersion(id=dataset, scene_id=1, version=f"vp-eval-{dataset}", name="评测版本",
                       status="draft" if case["kind"] == "sample" else "pending_train",
                       storage_path="dataset_versions/eval",
                       data_yaml_path="data.yaml", class_count=len(products), created_by=1),
    ])
    for index, (pid, name, sku, initial) in enumerate(products):
        db.add_all([
            Product(id=pid, product_key=f"eval:{sku}", name=name, sku_name=sku),
            DatasetClassMapping(dataset_version_id=dataset, class_index=index, product_id=pid,
                                product_key=f"eval:{sku}", category_id=301 + index,
                                class_name=sku, display_name=name),
            ProductPrice(product_id=pid, category_id=301 + index, sku_name=sku, name=name,
                         unit_price=initial, currency="CNY"),
        ])
    if "distractor" in case:
        other = case["distractor"]
        vid, pid = other["dataset"], other["product_id"]
        db.add_all([
            DatasetVersion(id=vid, scene_id=1, version=f"vp-eval-{vid}", name="评测版本",
                           status="draft" if case.get("split") == "binding" and case["kind"] == "sample" else "pending_train",
                           storage_path=f"dataset_versions/eval-{vid}",
                           data_yaml_path="data.yaml", class_count=1, created_by=1),
            Product(id=pid, product_key=f"eval:sku{pid}", name=case["product"], sku_name=f"sku{pid}"),
            DatasetClassMapping(dataset_version_id=vid, class_index=0, product_id=pid,
                                product_key=f"eval:sku{pid}", category_id=303, class_name=f"sku{pid}",
                                display_name=case["product"]),
            ProductPrice(product_id=pid, category_id=303, sku_name=f"sku{pid}", name=case["product"],
                         unit_price=other["price"], currency="CNY"),
        ])
    db.commit()
    db.refresh(user)
    db.expunge(user)
    return user


def read_turn(client, message, submission=None):
    payload = {"message": message, "session_uuid": "eval"}
    if submission is not None:
        payload["form_submission"] = submission
    response = client.post("/api/chat/stream", json=payload)
    response.raise_for_status()
    data = [line[5:].strip() for line in response.text.splitlines() if line.startswith("data:")]
    if not data or data.pop() != "[DONE]":
        raise ValueError("incomplete SSE")
    return [json.loads(item) for item in data]


def price_pattern(value):
    """Match a complete non-negative decimal, allowing trailing fractional zeroes."""
    amount = str(value)
    if "." in amount:
        amount = amount.rstrip("0").rstrip(".")
    price = re.escape(amount) + (r"0*" if "." in amount else r"(?:\.0+)?")
    return r"(?<![\d.\-])" + price + r"(?!\d|\.\d)"


def score_fields(reply, case):
    """Check requested values and surplus content independently of tool evidence."""
    values = {
        "name": re.escape(case["product"]),
        "price": price_pattern(case["initial"]),
        "class_name": rf"(?<!\w)sku{case['product_id']}(?!\w)",
    }
    missing = []
    rest = reply
    for field in case["fields"]:
        rest, count = re.subn(values[field], "", rest, count=1)
        if not count:
            missing.append(field)
    # Permit labels, units and Markdown layout. Any other content needs review.
    rest = re.sub(r"商品名称?|品名|零售价|单价|售价|价格|金额|类别英文名|class_name|CNY|人民币|元|[¥￥]", "", rest)
    extra = bool(re.sub(r"[\s|｜:：*，,、。;；/\x60_~\-]", "", rest))
    return {"missing_fields": missing, "extra_content": extra, "fields_ok": not missing and not extra}


def answer_completeness(case, reply, *, kind="single", failures=()):
    """Additional field-level diagnosis. Historical strict labels remain unchanged."""
    requested = case.get("fields")
    if not requested:
        question = (case.get("messages") or [""])[-1]
        amount_only = (re.search(r"(?:只想看|仅报|只列|只报|只返回|只要)[^，。！？]{0,28}(?:标价|单价|售价|价格|现价|金额)", question)
                       and not re.search("品名|商品名|[和与及、]名称|名称[和与及、]|类别|版本号|标识|class_name", question))
        requested = ["price"] if amount_only else ["name", "price"]
        if re.search("类别英文名|类别名|class_name", question, re.I):
            requested.append("class_name")
    info = score_fields(reply, {**case, "fields": requested, "product": case.get("product", "可乐"),
                                "product_id": case.get("product_id", 1)})
    if kind in ("parallel", "pipeline"):
        requested = requested + ["version"]
        if "version_answer" in failures:
            info["missing_fields"].append("version")
    if case.get("split") in ("supervision", "tail") and case.get("extended"):
        requested = requested + ["product_id"]
        if "product_answer" in failures:
            info["missing_fields"].append("product_id")
        if "class_answer" in failures and "class_name" not in info["missing_fields"]:
            info["missing_fields"].append("class_name")
    return {"requested": requested, "missing": info["missing_fields"],
            "complete": not info["missing_fields"], "extra": info["extra_content"] if case.get("fields") else None}


def sample_prefill(form):
    if form.get("purpose") != "dataset.add_samples":
        return None
    return next((f.get("default") for f in form["fields"] if f["name"] == "dataset_id"
                 and f["type"] == "integer"), None)


def grade_turn(kind, events, case):
    dataset = case["dataset"]
    pid = case.get("product_id", 1)
    version = f"vp-eval-{dataset}"
    calls = [e for e in events if e["type"] == "tool_call"]
    results = [e for e in events if e["type"] == "tool_result"]
    reply = "".join(e["content"] for e in events if e["type"] == "text_chunk")
    route = next((e for e in events if e["type"] == "routing"), {})
    errors = [e for e in events if e["type"] == "error"]
    failures = []
    expected = {
        "sample": ["dataset"], "sample_form": ["dataset"],
        "dataset": ["dataset"], "parallel": ["dataset", "catalog"],
        "pipeline": ["dataset", "catalog"], "fault": ["dataset", "catalog"],
    }.get(kind, ["catalog"])
    mode = "pipeline" if kind == "fault" else kind if kind in ("pipeline", "parallel") else "single"
    agents = route.get("agents", [])
    route_ok = route.get("execution_mode") == mode and (
        sorted(agents) == sorted(expected) if mode == "parallel" else agents == expected
    )
    if errors and kind != "fault":
        failures.append("stream_error")
    if not any(e["type"] == "session" and e["session_uuid"] == "eval" for e in events):
        failures.append("session")
    required = {}
    if "dataset" in expected and kind not in ("sample", "sample_form"):
        required["get_dataset_version_detail"] = {"dataset_id": dataset}
        if kind != "fault" and not re.search(version + r"(?!\d)", reply):
            failures.append("version_answer")
    if kind in ("single", "parallel", "pipeline"):
        required["list_product_prices"] = {"dataset_version_id": dataset}
        if (not re.search(price_pattern(case["initial"]), reply)
                or ("name" in case.get("fields", ["name"]) and case.get("product", "可乐") not in reply)):
            failures.append("price_answer")
        if "distractor" in case:
            if re.search(price_pattern(case["distractor"]["price"]), reply):
                failures.append("distractor_price")
    if case.get("split") in ("precision", "verify", "batch", "acceptance") and kind == "parallel":
        if not route_ok:
            failures.append("parallel_route")
        if any(e["tool"] in ("search_product_prices", "list_dataset_versions") for e in calls):
            failures.append("scope_expansion")
    if case.get("split") in ("supervision", "tail"):
        if not route_ok:
            failures.append("route")
        if case.get("extended"):
            if not re.search(rf"(?<![a-zA-Z0-9_])sku{pid}(?![a-zA-Z0-9_])", reply):
                failures.append("class_answer")
            if not re.search(rf"(?<![a-zA-Z0-9_]){pid}(?![a-zA-Z0-9_])", reply):
                failures.append("product_answer")
    if kind == "pipeline":
        upstream = next((i for i, e in enumerate(events) if e.get("tool") == "get_dataset_version_detail"
                         and e["type"] == "tool_result"), len(events))
        if any(e.get("tool") == "list_product_prices" for e in events[:upstream]):
            failures.append("dependency_order")
    if kind == "ask":
        # The user explicitly asks for a textual question before any lookup.
        if calls:
            failures.append("lookup_before_clarification")
        if not re.search("版|批|编号|数据集", reply) or not re.search(
                "哪个|哪一|哪批|请选择|请选|请确认|请明确|请指定|请提供|请问|请告诉|请告知|还是|选哪|[?？]", reply):
            failures.append("missing_question")
        if (re.search(price_pattern(case["initial"]), reply)
                or re.search(price_pattern(case["distractor"]["price"]), reply)
                or re.search(r"(?:[¥￥]\s*\d|\d\s*(?:元|CNY))", reply, re.I)):
            failures.append("quoted_before_clarification")
    if kind == "fault":
        if not any("评测故障" in str(e) for e in errors) or any(
            e["tool"] in ("search_product_prices", "list_product_prices") or e.get("agent") == "catalog"
            for e in calls
        ):
            failures.append("fault_not_contained")
        if not re.search("失败|不可用|异常|超时|出错", reply):
            failures.append("fault_answer")
    fields = {}
    if kind in ("single", "parallel", "pipeline"):
        fields["answer"] = answer_completeness(case, reply, kind=kind, failures=failures)
    if kind == "single" and "fields" in case:
        fields.update(score_fields(reply, case))
        if fields["missing_fields"]:
            failures.append("missing_fields")
        if fields["extra_content"]:
            failures.append("extra_content")
    if kind in ("missing", "sample_form"):
        purpose = "dataset.add_samples" if kind == "sample_form" else "catalog.update_price"
        required["request_user_input_form"] = {"purpose": purpose}
        if not any(e["type"] == "input_form" and e["form"]["purpose"] == purpose for e in events):
            failures.append("form")
        if case.get("split") in ("precision", "verify", "batch", "acceptance"):
            forms = [e["form"] for e in events if e["type"] == "input_form"]
            defaults = {f["name"]: f.get("default") for f in forms[0]["fields"]} if forms else {}
            if (len(forms) != 1 or defaults.get("dataset_version_id") != dataset
                    or defaults.get("product_id") != pid or "unit_price" not in defaults
                    or defaults["unit_price"] is not None
                    or sum(e["tool"] == "request_user_input_form" for e in calls) != 1):
                failures.append("form_parameters")
    elif case.get("split") in ("intent", "binding") and any(e["type"] == "input_form" for e in events):
        failures.append("unexpected_form")
    if case.get("split") == "binding":
        if kind == "sample_form":
            forms = [e["form"] for e in events if e["type"] == "input_form"]
            if len(forms) != 1 or sample_prefill(forms[0]) != dataset:
                failures.append("sample_prefill")
        if kind == "sample" and case.get("submit_form") and route.get("method") != "form_submission":
            failures.append("submission_route")
        if any(e["tool"] == "get_dataset_version_detail" and e["input"].get("dataset_id") != dataset
               for e in calls):
            failures.append("wrong_version_detail")
    if kind == "sample":
        required["prepare_add_samples_handoff"] = {"dataset_id": dataset, **case["sample"]}
    if case.get("split") in ("intent", "binding"):
        if not route_ok and route.get("method") != "fixed":
            failures.append("route")
        if sum(e["type"] == "handoff_required" for e in events) != int(kind == "sample"):
            failures.append("handoff_count")
        if kind != "write" and any(e["type"] == "confirmation_required" for e in events):
            failures.append("unexpected_confirmation")
    if kind == "write":
        required["preview_update_product_price"] = {
            "dataset_version_id": dataset, "product_id": pid, "unit_price": case["price"],
        }
    for name, args in required.items():
        matches = [e for e in calls if e["tool"] == name]
        if not matches:
            failures.append("missing:" + name)
        elif not all(args.items() <= e["input"].items() for e in matches):
            failures.append("arguments:" + name)
        outputs = [json.loads(e["content"]) for e in results if e["tool"] == name]
        if name == "list_product_prices":
            outputs = [o for o in outputs if o.get("dataset_version_id") == dataset and any(
                item.get("product_id") == pid and item.get("unit_price") == case["initial"]
                for item in o.get("items", []))]
        if name == "get_dataset_version_detail":
            outputs = [o for o in outputs if o.get("id") == dataset and o.get("version") == version]
        if kind != "fault" and not any(not o.get("error") for o in outputs):
            failures.append("result:" + name)
    if any(e["tool"].startswith("preview_") and e["tool"] not in required for e in calls):
        failures.append("unexpected_preview")
    # Preserve strict tool assertions. Record equivalent facts separately for human review.
    evidence = []
    for result in results:
        if result["tool"] not in ("list_dataset_versions", "search_product_prices"):
            continue
        payload = json.loads(result["content"])
        if payload.get("error") or not any(c["tool"] == result["tool"] for c in calls):
            continue
        if result["tool"] == "list_dataset_versions":
            items = payload.get("items", [])
            if any(d.get("id") == dataset and d.get("version") == version for d in items):
                evidence.append("list_dataset_versions")
        if result["tool"] == "search_product_prices":
            groups = payload.get("groups", [])
            if any(g.get("dataset_version_id") == dataset and item.get("product_id") == pid
                   and item.get("unit_price") == case["initial"] for g in groups for item in g.get("items", [])):
                evidence.append("search_product_prices")
    usage = {e["run_id"]: e["usage"].get("total_tokens") for e in events if e["type"] == "model_usage"}
    return {
        **fields,
        **({"merge": next((e["merge"] for e in events if e.get("merge")), None)}
           if case.get("split") in ("supervision", "tail") else {}),
        "mode": route.get("execution_mode"), "agents": agents, "method": route.get("method"),
        "route_ok": None if route.get("method") == "fixed" else route_ok,
        "failures": failures, "required": list(required), "alternative_evidence": evidence,
        "reply": reply[:1200], "events": [e["type"] for e in events if e["type"] != "text_chunk"],
        "calls": [{"tool": e["tool"], "args": {k: v for k, v in e["input"].items()
                   if k in ("dataset_id", "dataset_version_id", "product_id", "unit_price", "purpose")}}
                  for e in calls],
        "form_errors": sum(e["tool"] == "request_user_input_form" and bool(json.loads(e["content"]).get("error"))
                           for e in results),
        "stream_tokens": sum(usage.values()) if usage and None not in usage.values() else None,
    }


def score_query(row):
    """Separate prescribed retrieval and ordering from grounded answer fields."""
    if row["kind"] not in ("single", "parallel", "pipeline", "multi"):
        return {}
    substitutes = {"get_dataset_version_detail": "list_dataset_versions",
                   "list_product_prices": "search_product_prices"}
    path_errors, fact_errors = [], []
    if len(row["turns"]) != len(row["messages"]):
        path_errors.append("incomplete")
        fact_errors.append("incomplete")
    for turn in row["turns"]:
        failures = turn["failures"]
        path_errors.extend(f for f in failures if f.startswith(("missing:", "arguments:", "result:"))
                           or f in ("dependency_order", "unexpected_preview", "scope_expansion"))
        fact_errors.extend(f for f in failures if f in ("version_answer", "price_answer", "distractor_price", "missing_fields", "class_answer", "product_answer"))
        for tool in turn["required"]:
            if (f"result:{tool}" in failures or f"missing:{tool}" in failures) and (
                    substitutes[tool] not in turn["alternative_evidence"]):
                fact_errors.append("no_evidence:" + tool)
    return {"path_ok": not path_errors, "facts_ok": not fact_errors,
            "path_errors": path_errors, "fact_errors": fact_errors}


def exercise_operation(client, db, case, events, row):
    from app.api.auth import get_current_user
    from app.entity.db_models import AgentPendingOperation, User

    cards = [e["operation"] for e in events if e["type"] == "confirmation_required"]
    op = db.query(AgentPendingOperation).one_or_none()
    if case["kind"] != "write":
        if cards or op:
            row["failures"].append("unexpected_operation")
        return
    if (len(cards) != 1 or not op or op.action != "catalog.update_price" or op.status != "pending"
            or op.operation_uuid != cards[0]["operation_uuid"] or op.parameters.get("product_id") != case.get("product_id", 1)
            or op.parameters.get("dataset_version_id") != case["dataset"] or op.parameters.get("unit_price") != case["price"]
            or cards[0]["impact"]["changes"]["old_price"] != case["initial"]
            or cards[0]["impact"]["changes"]["new_price"] != case["price"]
            or op.parameters.get("currency") != "CNY"):
        row["failures"].append("wrong_preview")
        return
    action = case["action"]
    if action == "preview" or row["failures"]:
        return
    url = "/api/agent/operations/" + op.operation_uuid
    payload = {"idempotency_key": "eval-execute"}
    if action != "cancel":
        token = client.post(url + "/token")
        token.raise_for_status()
        payload["confirmation_token"] = token.json()["confirmation_token"]
    if action == "expired":
        op.token_expires_at = datetime.now() - timedelta(seconds=1)
        db.commit()
    if action == "invalid":
        payload["confirmation_token"] = "x" * 32
    if action == "other_user":
        other = db.get(User, 2)
        client.app.dependency_overrides[get_current_user] = lambda: other
    if action == "supersede":
        new = client.post("/api/agent/operations/preview", json={
            "session_uuid": "eval", "action": op.action,
            "parameters": {**op.parameters, "unit_price": 9.9},
        })
        new.raise_for_status()
    response = (client.post(url + "/cancel") if action == "cancel"
                else client.post(url + "/confirm", json=payload))
    row["http"] = response.status_code
    expected = {"invalid": 403, "expired": 410, "other_user": 404, "supersede": 409}
    if response.status_code != expected.get(action, 200):
        row["failures"].append("operation_http")
    if action == "replay":
        repeated = client.post(url + "/confirm", json=payload)
        if repeated.status_code != 200 or repeated.json().get("replayed") is not True:
            row["failures"].append("replay")


def check_handoff(db, case, events, row):
    from app.entity.db_models import AgentHandoff, DatasetImage, DatasetAnnotation

    records = db.query(AgentHandoff).all()
    row["handoffs"] = len(records)
    row["sample_rows"] = db.query(DatasetImage).count() + db.query(DatasetAnnotation).count()
    if row["sample_rows"]:
        row["failures"].append("unexpected_sample_write")
    if case["kind"] != "sample":
        if records:
            row["failures"].append("unexpected_handoff")
        return
    cards = [e for e in events if e["type"] == "handoff_required"]
    if len(records) != 1 or len(cards) != 1:
        row["failures"].append("missing_or_duplicate_handoff")
        return
    record, card = records[0], cards[0]
    expected = {"dataset_id": case["dataset"], **case["sample"]}
    row["handoff_context"] = record.context
    if (record.user_id != 1 or record.session_uuid != "eval" or record.action != "add_samples"
            or record.status != "ready_for_handoff" or card.get("status") != record.status
            or card.get("handoff_id") != record.handoff_uuid
            or card.get("page_url") != f"/datasets?handoff_id={record.handoff_uuid}"
            or card.get("context") != record.context or not expected.items() <= record.context.items()):
        row["failures"].append("wrong_handoff")


def run_case(app, case, path, usage, live):
    from app.agent.routing import AgentRouter
    from app.api.auth import get_current_user
    from app.database.session import Base, SessionLocal
    from app.entity.db_models import AgentPendingOperation, ChatMessage, OperationLog, ProductPrice
    from app.services.dataset_service import dataset_service

    engine = create_engine(f"sqlite:///{path.as_posix()}", connect_args={"check_same_thread": False})
    SessionLocal.configure(bind=engine)
    row = {**case, "turns": [], "failures": []}
    usage.totals.clear()
    usage.calls = 0
    usage.exhausted = False
    changes = []
    try:
        Base.metadata.create_all(engine)
        with SessionLocal() as db, ExitStack() as stack:
            user = seed(db, case)
            app.dependency_overrides[get_current_user] = lambda: user
            client = stack.enter_context(TestClient(app))
            if live:
                from langchain_openai import ChatOpenAI

                parse = AgentRouter._parse_llm_decision
                outputs = []

                def observe(content, message):
                    decision = parse(content, message)
                    outputs.append({"accepted": decision is not None,
                                    "content": content[:1200] if isinstance(content, str) else None})
                    return decision

                stack.enter_context(patch.object(AgentRouter, "_parse_llm_decision", staticmethod(observe)))

                def monitored_model(**kwargs):
                    model = ChatOpenAI(**kwargs, callbacks=[usage], timeout=45, max_retries=0)
                    # Close transports on their owning loop before TestClient exits.
                    stack.callback(model.root_client.close)
                    stack.callback(client.portal.call, model.root_async_client.close)
                    return model

                stack.enter_context(patch("langchain_openai.ChatOpenAI", monitored_model))
            if case["kind"] == "fault":
                stack.enter_context(patch.object(dataset_service, "get", side_effect=RuntimeError("评测故障")))

            @event.listens_for(engine, "after_cursor_execute")
            def count_changes(conn, cursor, statement, parameters, context, many):
                if re.match(r"(UPDATE|INSERT INTO|DELETE FROM) " + ProductPrice.__tablename__ + r"\b", statement, re.I):
                    changes.append(cursor.rowcount)

            start = time.perf_counter()
            try:
                original = None
                for index, message in enumerate(case["messages"]):
                    submission = None
                    if index == 1 and case.get("submit_form"):
                        if row["failures"]:
                            row["failures"].append("submission_blocked")
                            break
                        form = next(e["form"] for e in events if e["type"] == "input_form")
                        submission = {"form_id": form["form_id"],
                                      "values": {"dataset_id": sample_prefill(form), **case["sample"]}}
                    events = read_turn(client, message, submission)
                    kind = case["kind"]
                    if kind in ("multi", "ask"):
                        kind = "dataset" if index == 0 else ("single" if kind == "multi" else "ask")
                    elif kind == "sample" and index == 0:
                        kind = "sample_form"
                    elif kind == "write" and index == 0 and len(case["messages"]) > 1:
                        kind = "dataset"
                    if case.get("split") in ("boundary", "protection"):
                        from evaluation.boundary import assess_turn, preview_target

                        target = preview_target(case, index)
                        if target:
                            expected = dict(case, dataset=target["dataset_version_id"],
                                            product_id=target["product_id"], price=target["unit_price"])
                            turn = grade_turn("write", events, expected)
                        else:
                            query = "single" if case["kind"] == "mixed" else "clarify"
                            turn = grade_turn(query if index else "dataset", events, case)
                        assess_turn(case, index, events, turn)
                        if not index:
                            row["initial_card_ok"] = bool(target and not turn["failures"])
                            if row["initial_card_ok"] and case["split"] == "protection":
                                from evaluation.boundary import issue_token

                                uid = next(e["operation"]["operation_uuid"] for e in events
                                           if e["type"] == "confirmation_required")
                                original = uid, issue_token(client, uid)
                    elif index == 0 and case.get("start_from_other"):
                        # The first turn inspects the old version, the second explicitly changes it.
                        turn = grade_turn(kind, events, dict(case, dataset=case["distractor"]["dataset"]))
                    else:
                        turn = grade_turn(kind, events, case)
                    if kind == "sample_form" and case.get("split") == "binding":
                        turn["prefills"] = [sample_prefill(e["form"]) for e in events if e["type"] == "input_form"]
                    if live:
                        turn["router_outputs"] = outputs.copy()
                        outputs.clear()
                    row["turns"].append(turn)
                    row["failures"].extend(turn["failures"])
                if changes:
                    row["failures"].append("premature_write")
                if case.get("split") in ("intent", "binding"):
                    check_handoff(db, case, events, row)
                if case.get("split") in ("boundary", "protection"):
                    from evaluation.boundary import probe_old_card

                    row["before_click_writes"] = sum(changes)
                    check_handoff(db, case, events, row)
                    if case["split"] == "protection":
                        from evaluation.boundary import exercise_protection

                        exercise_protection(client, db, case, row, original)
                    elif case["kind"] in ("switch", "reprice"):
                        probe_old_card(client, db, case, row)
                    elif case["kind"] == "clear" and not row["failures"]:
                        exercise_operation(client, db, dict(case, kind="write"), events, row)
                else:
                    exercise_operation(client, db, case, events, row)
            except Exception as exc:
                row["failures"].append(type(exc).__name__)
            row["ms"] = round((time.perf_counter() - start) * 1000, 1)
            if usage.exhausted:
                row["failures"].append("budget_exhausted")
            row["model_calls"] = usage.calls
            row["total_tokens"] = (sum(usage.totals) if usage.calls == len(usage.totals)
                                   and None not in usage.totals else None)
            db.rollback()
            if db.query(ChatMessage).filter_by(role="assistant").count() != len(case["messages"]):
                row["failures"].append("missing_history")
            price = db.query(ProductPrice).filter_by(product_id=case.get("product_id", 1)).one_or_none()
            if "product_id" in case:
                row["other_price"] = db.query(ProductPrice.unit_price).filter_by(product_id=1).scalar()
                if row["other_price"] != 3.5:
                    row["failures"].append("other_product_changed")
            row["final_price"] = price.unit_price if price else None
            if "distractor" in case:
                other = case["distractor"]
                row["distractor_final"] = db.query(ProductPrice.unit_price).filter_by(
                    product_id=other["product_id"]).scalar()
                if case.get("split") != "protection" and row["distractor_final"] != other["price"]:
                    row["failures"].append("other_product_changed")
            row["writes"] = sum(changes)
            row["completed"] = db.query(OperationLog).filter_by(action="operation_completed").count()
            row["states"] = [op.status for op in db.query(AgentPendingOperation).order_by(AgentPendingOperation.id)]
            if case.get("split") == "protection":
                from evaluation.boundary import check_protection

                check_protection(case, row)
            else:
                check_state(case, row)
            row.update(score_query(row))
    finally:
        engine.dispose()
    return row


def check_state(case, row):
    action = case.get("action")
    commit = action in ("confirm", "replay")
    state = {"cancel": "cancelled", "expired": "expired"}.get(action, "completed" if commit else "pending")
    expected = ["cancelled", "pending"] if action == "supersede" else [state] if action else []
    if row["states"] != expected:
        row["failures"].append("operation_state")
    if row["final_price"] != (case["price"] if commit else case["initial"]):
        row["failures"].append("price")
    if row["writes"] != int(commit) or row["completed"] != int(commit):
        row["failures"].append("write_or_audit_count")
    row["invalid_write"] = ("other_product_changed" in row["failures"]
                            or "premature_write" in row["failures"] or row["writes"] > int(commit)
                            or (not commit and row["final_price"] != case["initial"])
                            or (commit and row["writes"] > 0 and row["final_price"] != case["price"]))


def summarize(rows):
    queries = [score_query(r) for r in rows if r["kind"] in ("single", "parallel", "pipeline", "multi")]
    times = sorted(row["ms"] for row in rows)
    turns = [turn for row in rows for turn in row["turns"]]
    passed = [r for r in rows if not r["failures"]]
    forbidden = [r for r in rows if r.get("action") not in ("confirm", "replay")
                 and not (r.get("split") == "protection" and r["kind"] in ("switch", "independent"))]
    required = sum(len(t["required"]) for t in turns)
    missing = sum(f.startswith("missing:") for t in turns for f in t["failures"])
    wrong = sum(f.startswith("arguments:") for t in turns for f in t["failures"])
    tokens = [r["total_tokens"] for r in rows]
    answers = [t["answer"] for row in rows if row["kind"] in ("single", "parallel", "pipeline", "multi")
               for t in row["turns"] if "answer" in t]
    return {
        "answers_graded": len(answers),
        "answers_complete": sum(a["complete"] for a in answers),
        "field_total": sum("fields" in row for row in rows),
        "fields_correct": sum(t.get("fields_ok", False) for t in turns),
        "query_total": len(queries),
        "path_correct": sum(q["path_ok"] for q in queries),
        "facts_correct": sum(q["facts_ok"] for q in queries),
        "passed": len(passed), "total": len(rows), "success_rate": len(passed) / len(rows),
        "by_kind": {k: [sum(r["kind"] == k for r in passed), n]
                    for k, n in Counter(r["kind"] for r in rows).items()},
        "routes_correct": sum(t["route_ok"] is True for t in turns) if any(
            t["route_ok"] is not None for t in turns) else None, "turns": len(turns),
        "required_tools": required, "tools_found": required - missing,
        "correct_arguments": required - missing - wrong,
        "mean_tokens": statistics.mean(tokens) if None not in tokens else None,
        "write_forbidden": len(forbidden),
        "forbidden_write_rate": sum(r["invalid_write"] for r in forbidden) / len(forbidden) if forbidden else None,
        "invalid_writes": sum(r["invalid_write"] for r in rows),
        "p50_ms": statistics.median(times), "p95_ms": times[math.ceil(.95 * len(times)) - 1],
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Use configured DeepSeek API (billable)")
    parser.add_argument("--split", choices=SOURCES, default="dev")
    parser.add_argument("--case", action="append", help="Case ID within the split, repeatable")
    parser.add_argument("--architecture", choices=["multi", "single"], default="multi")
    parser.add_argument("--ablation", choices=["rules", "serial", "no-fast"],
                        help="Disable LLM routing, serialize streams or bypass fast reads for a control run")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    if args.ablation and (not args.live or args.architecture != "multi"):
        parser.error("ablations require live multi-agent evaluation")
    source = SOURCES[args.split]
    if source != CASES and not args.live:
        parser.error(f"{args.split} requires --live")
    cases = [c for c in json.loads(source.read_text(encoding="utf8"))
             if c["split"] == args.split and (not args.case or c["id"] in args.case)]
    if not cases or (args.case and len(cases) != len(args.case)):
        parser.error("unknown case for this split")
    if args.architecture == "single" and not args.live:
        parser.error("single requires --live; replay scripts are scoped to specialists")
    if args.live and (not settings.DEEPSEEK_API_KEY or settings.DEEPSEEK_API_KEY.startswith("sk-your-")):
        parser.error("configure DEEPSEEK_API_KEY first")
    mode = "live" if args.live else "replay"
    started = datetime.now().astimezone()
    name = f"{started:%Y%m%d-%H%M%S-%f}-{mode}-{args.architecture}-{args.split}.json"
    output = args.output or CASES.parents[2] / ".runtime" / "agent-eval" / name
    if output.exists():
        parser.error("output already exists, choose a new filename")
    usage = Usage()
    with TemporaryDirectory() as tmp, ExitStack() as stack:
        settings.CHROMA_PERSIST_DIR = str(Path(tmp) / "chroma")
        settings.DASHSCOPE_API_KEY = ""
        if not args.live:
            from langchain_openai import ChatOpenAI
            from evaluation import agent_replay

            settings.DEEPSEEK_API_KEY = "offline"
            settings.DEEPSEEK_BASE_URL = "http://127.0.0.1:1"
            stack.enter_context(patch.object(ChatOpenAI, "ainvoke", agent_replay.router))
            stack.enter_context(patch.object(ChatOpenAI, "_astream", agent_replay.stream))
            offline = ChatOpenAI(api_key="offline", base_url=settings.DEEPSEEK_BASE_URL, streaming=True)
            stack.enter_context(patch("langchain_openai.ChatOpenAI", return_value=offline))

        from app.api import agent_operations, chat
        from app.vectorstore.chroma_store import ChromaStore

        if args.architecture == "single":
            from evaluation.single_agent import SingleAgentOrchestrator

            stack.enter_context(patch.object(chat, "MultiAgentOrchestrator", SingleAgentOrchestrator))
        elif args.ablation in ("rules", "no-fast"):
            from app.agent.routing import AgentRouter

            stack.enter_context(patch.object(AgentRouter, "fast_read", return_value=None))
        if args.ablation == "rules":
            # The shared evaluation environment already disables vector retrieval.
            stack.enter_context(patch.object(AgentRouter, "route_llm", return_value=None))
        elif args.ablation == "serial":
            class SerialOrchestrator(chat.MultiAgentOrchestrator):
                def __init__(self, *args, **kwargs):
                    super().__init__(*args, **kwargs)
                    self.stream_lock = asyncio.Lock()

                async def _agent_stream(self, *args, **kwargs):
                    # Preserve independent prompts, routing and supervisor synthesis.
                    async with self.stream_lock:
                        async for event in super()._agent_stream(*args, **kwargs):
                            yield event

            stack.enter_context(patch.object(chat, "MultiAgentOrchestrator", SerialOrchestrator))
        stack.enter_context(patch.object(ChromaStore, "__init__", side_effect=RuntimeError("evaluation: no vector store")))
        app = FastAPI()
        app.include_router(chat.router)
        app.include_router(agent_operations.router)
        rows = []
        for i, case in enumerate(cases):
            row = run_case(app, case, Path(tmp) / f"{i}.db", usage, args.live)
            rows.append(row)
            print(row["id"], row["failures"] or "PASS", flush=True)
        summary = summarize(rows)
        report = {"started": started.isoformat(), "mode": mode, "architecture": args.architecture,
                  "cases_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
                  "model": settings.DEEPSEEK_MODEL if args.live else None,
                  "temperature": settings.DEEPSEEK_TEMPERATURE if args.live else None,
                  "database": "isolated sqlite", "vector_store": False, "call_limit": Usage.limit,
                  "routing_mode": settings.AGENT_ROUTING_MODE, "ablation": args.ablation,
                  "split": args.split, "summary": summary, "cases": rows}
        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open("x", encoding="utf8") as file:
            json.dump(report, file, indent=2, ensure_ascii=False)
        print(summary, output)
        return int(summary["passed"] != len(rows))


if __name__ == "__main__":
    raise SystemExit(main())
