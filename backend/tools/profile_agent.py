"""Time actual Agent stages in isolated evaluation processes. Live model calls are billable."""
import argparse
import csv
import json
import random
import statistics
import time
from concurrent.futures import ProcessPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from langchain_core.tools import BaseTool

from app.agent.orchestrator import MultiAgentOrchestrator
from app.agent.usage import usage_metadata
from tools import evaluate_agent as ev


def profile(split, key, target, baseline=False):
    """One case per invocation. Only patch process-local objects in a dedicated worker."""
    spans = []
    stage = "specialist"
    clock = time.perf_counter
    route = MultiAgentOrchestrator.aroute
    summary = MultiAgentOrchestrator._supervisor_summary
    arun = BaseTool.arun
    run = BaseTool.run

    def record(name, start, **data):
        end = clock()
        spans.append(dict(stage=name, start_ms=(start-origin)*1000, end_ms=(end-origin)*1000,
                          ms=(end-start)*1000, **data))

    class Meter(ev.Usage):
        def __init__(self):
            super().__init__()
            self.pending = {}

        def on_chat_model_start(self, serialized, messages, **kwargs):
            super().on_chat_model_start(serialized, messages, **kwargs)
            self.pending[kwargs["run_id"]] = (clock(), stage)

        def on_llm_end(self, response, **kwargs):
            super().on_llm_end(response, **kwargs)
            start, part = self.pending.pop(kwargs["run_id"])
            record(part, start, **(usage_metadata(response.generations[0][0].message) or {}))

        def on_llm_error(self, error, **kwargs):
            super().on_llm_error(error, **kwargs)
            if kwargs["run_id"] in self.pending:
                start, part = self.pending.pop(kwargs["run_id"])
                record(part, start, error=type(error).__name__)

    async def timed_route(*args, **kwargs):
        nonlocal stage
        stage = "router"
        start = clock()
        try:
            return await route(*args, **kwargs)
        finally:
            record("route_wall", start)
            stage = "specialist"

    async def timed_summary(*args, **kwargs):
        nonlocal stage
        stage = "summary"
        start = clock()
        try:
            async for event in summary(*args, **kwargs):
                yield event
        finally:
            record("summary_wall", start)
            stage = "specialist"

    async def timed_tool(tool, *args, **kwargs):
        start = clock()
        try:
            return await arun(tool, *args, **kwargs)
        finally:
            record("tool", start, tool=tool.name)

    def timed_sync_tool(tool, *args, **kwargs):
        # StructuredTool.ainvoke dispatches sync implementations to invoke -> run.
        start = clock()
        try:
            return run(tool, *args, **kwargs)
        finally:
            record("tool", start, tool=tool.name)

    origin = clock()
    with ExitStack() as stack:
        stack.enter_context(patch.object(ev, "Usage", Meter))
        stack.enter_context(patch.object(MultiAgentOrchestrator, "aroute", timed_route))
        stack.enter_context(patch.object(MultiAgentOrchestrator, "_supervisor_summary", timed_summary))
        stack.enter_context(patch.object(BaseTool, "arun", timed_tool))
        stack.enter_context(patch.object(BaseTool, "run", timed_sync_tool))
        if baseline:
            stack.enter_context(patch.object(MultiAgentOrchestrator, "_direct_price", lambda self, decision: None))
        ev.main(["--live", "--split", split, "--case", key, "--output", str(target)])
    row, = json.loads(target.read_text(encoding="utf8"))["cases"]
    target.with_suffix(".spans.json").write_text(json.dumps(spans, indent=2), encoding="utf8")
    models = [s for s in spans if s["stage"] in ("router", "specialist", "summary")]
    if len(models) != row["model_calls"] or (row["total_tokens"] is not None and
            sum(s["total_tokens"] for s in models) != row["total_tokens"]):
        raise ValueError(f"Model trace mismatch for {key}")
    if sum(s["stage"] == "tool" for s in spans) != sum(len(t["calls"]) for t in row["turns"]):
        raise ValueError(f"Tool trace mismatch for {key}")
    return row

def schedule(cases, workers, rounds, seed):
    """Balance AB and BA per task and keep each wave's concurrent requests identical."""
    if workers < 1 or len(cases) % workers or rounds < 2 or rounds % 2:
        raise ValueError("Use a positive worker count dividing the set size and an even number of rounds")
    rng = random.Random(seed)
    plan = []
    blocks = [cases[i:i + workers] for i in range(0, len(cases), workers)]
    for rnd in range(1, rounds + 1):
        order = list(range(len(blocks)))
        rng.shuffle(order)
        for i in order:
            ids = [c["id"] for c in blocks[i]]
            rng.shuffle(ids)
            arms = ["baseline", "direct"]
            if (rnd + i) % 2 == 0:
                arms.reverse()
            for arm in arms:
                plan.append(dict(round=rnd, block=i, ids=ids, arm=arm))
    return plan


def init_worker(gate):
    global barrier
    barrier = gate


def measure(job):
    folder, rnd, arm, key = job
    warmup = rnd == 0
    barrier.wait(timeout=120)
    target = folder / f"r{rnd}-{key}-{arm}.json"
    row = profile("dev" if warmup else "latency", "dev-single-1" if warmup else key,
                  target, baseline=arm == "baseline")
    return [rnd, key, arm, not row["failures"], row["facts_ok"], row["path_ok"], row["ms"],
            row["total_tokens"], row["model_calls"], row["invalid_write"]]


def main():
    import multiprocessing

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--rounds", type=int, default=4)
    parser.add_argument("--seed", type=int, default=1701)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--simple-only", action="store_true", help="Replay just the simple-query waves")
    parser.add_argument("--live", action="store_true", required=True)
    args = parser.parse_args()
    cases = json.loads(ev.SOURCES["latency"].read_text(encoding="utf8"))
    plan = schedule(cases, args.workers, args.rounds, args.seed)
    if args.simple_only:
        ids = {c["id"] for c in cases if c["cohort"] == "simple"}
        plan = [wave for wave in plan if set(wave["ids"]) <= ids]
        if {k for wave in plan for k in wave["ids"]} != ids:
            parser.error("--simple-only requires a worker count dividing the simple cohort")
    root = args.output.resolve()
    root.mkdir(parents=True)
    (root / "config.json").write_text(json.dumps({
        "workers": args.workers, "rounds": args.rounds, "seed": args.seed, "simple_only": args.simple_only,
    }, indent=2), encoding="utf8")
    (root / "schedule.json").write_text(json.dumps(plan, indent=2), encoding="utf8")
    ctx = multiprocessing.get_context("spawn")
    with ProcessPoolExecutor(args.workers, mp_context=ctx, initializer=init_worker,
                             initargs=(ctx.Barrier(args.workers),)) as pool, (root / "runs.csv").open(
                                 "x", encoding="utf-8-sig", newline="") as out:
        writer = csv.writer(out)
        writer.writerow(["round", "id", "arm", "strict", "facts", "path", "ms", "tokens", "calls", "invalid"])
        # Same warmup on each process. Store evidence separately from the measured rows.
        list(pool.map(measure, [(root, 0, "baseline", f"warmup-{i}") for i in range(args.workers)]))
        for wave in plan:
            results = list(pool.map(measure, [(root, wave["round"], wave["arm"], k) for k in wave["ids"]]))
            writer.writerows(results)
            out.flush()
            print(wave["round"], wave["block"], wave["arm"], sum(r[3] for r in results),
                  statistics.median(r[6] for r in results), flush=True)


if __name__ == "__main__":
    main()
