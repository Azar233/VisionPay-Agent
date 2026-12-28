"""Pair two routing paths with identical hybrid summarization. Live calls are billable."""
import argparse
import csv
import hashlib
import json
import math
import multiprocessing
from concurrent.futures import ProcessPoolExecutor
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch

from tools import profile_agent as meter
from tools.summarize_profile import detail, metrics, read

WORKERS = 6
ARMS = ("baseline", "projection")


def plan_for(cases):
    plan = meter.schedule(cases, workers=WORKERS, rounds=2, seed=1901)
    for wave in plan:
        if wave["arm"] == "direct":
            wave["arm"] = "projection"
    return plan


def run_case(job):
    root, rnd, arm, key, split = job
    target = root / f"r{rnd}-{key}-{arm}.json"
    # Never switch off the price tool, evidence checks or hybrid Supervisor in either arm.
    control = patch.object(meter.MultiAgentOrchestrator, "_projection_route",
                           lambda self, message: None) if arm == "baseline" else nullcontext()
    with control:
        meter.barrier.wait(timeout=120)
        row = meter.profile(split, key if rnd else "dev-single-1", target)
    if row["total_tokens"] is None or any("stream_error" in err for err in row["failures"]):
        raise RuntimeError(f"Incomplete model response for {key}. Stop before starting another wave.")
    return not row["failures"]


def compare(root, cases, plan):
    root.mkdir(parents=True)
    (root / "schedule.json").write_text(json.dumps(plan, indent=2), encoding="utf8")
    ctx = multiprocessing.get_context("spawn")
    with ProcessPoolExecutor(WORKERS, mp_context=ctx, initializer=meter.init_worker,
                             initargs=(ctx.Barrier(WORKERS),)) as pool:
        list(pool.map(run_case, [(root, 0, "baseline", f"warmup-{i}", "dev") for i in range(WORKERS)]))
        for wave in plan:
            jobs = [(root, wave["round"], wave["arm"], key, cases[key]["split"]) for key in wave["ids"]]
            print(wave["round"], wave["arm"], sum(pool.map(run_case, jobs)), flush=True)


def aggregate(rows):
    result = metrics(rows)
    result.pop("direct")  # profile_agent's single-agent price shortcut is not the treatment here.
    for field in ("complete", "structured", "fast_route", "router_calls"):
        result[field] = sum(row[field] for row in rows)
    result["route_p95_ms"] = sorted(r["route_wall_ms"] for r in rows)[math.ceil(.95 * len(rows)) - 1]
    return result


def analyze(root, cases, plan):
    if read(root / "schedule.json") != plan:
        raise ValueError("Schedule changed")
    rows = []
    settings = None
    for wave in plan:
        rnd, arm = wave["round"], wave["arm"]
        for key in wave["ids"]:
            case = cases[key]
            path = root / f"r{rnd}-{key}-{arm}.json"
            raw = read(path)
            config = {k: raw[k] for k in ("model", "temperature", "database", "architecture",
                                           "routing_mode", "vector_store", "ablation", "call_limit")}
            settings = settings or config
            digest = hashlib.sha256(meter.ev.SOURCES[case["split"]].read_bytes()).hexdigest()
            if settings != config or raw["cases_sha256"] != digest:
                raise ValueError(f"Configuration or data changed in {path}")
            row = detail(path, arm, rnd, case)
            turn, = raw["cases"][0]["turns"]
            row.update(fast_route=turn["method"] == "projection", structured=turn["merge"] == "structured",
                       complete=turn["answer"]["complete"])
            if arm == "baseline" and row["fast_route"]:
                raise ValueError(f"Unexpected shortcut in {path}")
            rows.append(row)
    with (root / "stages.csv").open("w", encoding="utf-8-sig", newline="") as out:
        writer = csv.DictWriter(out, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)
    result = {"config": settings}
    for label in ("all", "parallel", "pipeline", "r1", "r2"):
        group = [r for r in rows if label in ("all", r["kind"], f"r{r['round']}")]
        result[label] = {a: aggregate([r for r in group if r["arm"] == a]) for a in ARMS}
    (root / "metrics.json").write_text(json.dumps(result, indent=2), encoding="utf8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--live", action="store_true", help="Otherwise verify an existing run offline")
    args = parser.parse_args()
    root = args.output.resolve()
    tasks = [case for split in ("supervision", "tail") for case in read(meter.ev.SOURCES[split])]
    cases = {c["id"]: c for c in tasks}
    if len(cases) != len(tasks):
        raise ValueError("Duplicate task IDs")
    plan = plan_for(tasks)
    if args.live:
        compare(root, cases, plan)
    analyze(root, cases, plan)


if __name__ == "__main__":
    main()
