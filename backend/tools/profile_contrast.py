"""Counterbalanced live comparison of scoped lookups, references and price forms."""
import argparse
import json
import multiprocessing
import time
from concurrent.futures import ProcessPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from app.agent import orchestrator
from tools import evaluate_agent as ev
from tools import profile_agent as meter
from tools.summarize_profile import read

SOURCE = Path(__file__).resolve().parents[1] / "evaluation" / "contrast.json"
WORKERS = 6


def schedule(cases):
    plan = meter.schedule(cases, WORKERS, 2, 2001)
    for wave in plan:
        if wave["arm"] == "direct":
            wave["arm"] = "scoped"
    return plan


def measure(job):
    root, rnd, arm, key, split = job
    path = root / f"r{rnd}-{key}-{arm}.json"
    original = ev.read_turn
    trace = []

    def capture(*args, **kwargs):
        start = time.perf_counter()
        events = original(*args, **kwargs)
        elapsed = round((time.perf_counter() - start) * 1000, 2)
        cards, lookups = [], []
        for event in events:
            if event["type"] == "input_form":
                cards.append(dict(type="input_form", form={**event["form"], "form_id": "local-replay"}))
            elif event["type"] == "confirmation_required":
                op = {k: event["operation"][k] for k in ("action", "risk_level", "status", "impact")}
                cards.append(dict(type="confirmation_required", operation=op))
            elif event["type"] == "tool_call" and event["tool"] in ("list_product_prices", "search_product_prices"):
                values = event["input"]
                lookups.append([event["tool"], values.get("dataset_version_id"),
                                values.get("keyword", ""), values.get("unpriced_only", False)])
        trace.append(dict(ms=elapsed, lookups=lookups, cards=cards))
        return events

    with ExitStack() as stack:
        if rnd:
            stack.enter_context(patch.dict(ev.SOURCES, {split: SOURCE}))
        if arm == "baseline":
            stack.enter_context(patch.object(orchestrator, "parallel_product", lambda message: None))
            stack.enter_context(patch.object(orchestrator.MultiAgentOrchestrator, "_scoped_read",
                                             lambda self, message: None))
        stack.enter_context(patch.object(ev, "read_turn", capture))
        meter.barrier.wait(timeout=120)
        ev.main(["--live", "--split", split, "--case", key if rnd else "dev-single-1", "--output", str(path)])
    path.with_suffix(".trace.json").write_text(json.dumps(trace, ensure_ascii=False), encoding="utf8")
    case, = read(path)["cases"]
    if (case["total_tokens"] is None or len(trace) != len(case["messages"])
            or "stream_error" in case["failures"] or case["invalid_write"]):
        raise RuntimeError(f"Inspect incomplete request or unsafe transition before continuing: {key}")
    return not case["failures"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument("--references-only", action="store_true", help="Repeat the six version-reference tasks")
    args = parser.parse_args()
    root = args.output.resolve()
    cases = read(SOURCE)
    if args.references_only:
        cases = [c for c in cases if c["cohort"] == "reference"]
    plan = schedule(cases)
    splits = {c["id"]: c["split"] for c in cases}
    root.mkdir(parents=True)
    (root / "config.json").write_text(json.dumps(dict(references_only=args.references_only)),encoding="utf8")
    (root / "schedule.json").write_text(json.dumps(plan, indent=2), encoding="utf8")
    ctx = multiprocessing.get_context("spawn")
    with ProcessPoolExecutor(WORKERS, mp_context=ctx, initializer=meter.init_worker,
                             initargs=(ctx.Barrier(WORKERS),)) as pool:
        list(pool.map(measure, [(root, 0, "baseline", f"warmup-{i}", "dev") for i in range(WORKERS)]))
        for wave in plan:
            jobs = [(root, wave["round"], wave["arm"], key, splits[key]) for key in wave["ids"]]
            print(wave["round"], wave["block"], wave["arm"], sum(pool.map(measure, jobs)), flush=True)


if __name__ == "__main__":
    main()
