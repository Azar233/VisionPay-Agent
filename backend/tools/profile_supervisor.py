"""Three-way, counterbalanced Supervisor comparison, isolated SQLite and paid model calls."""
import argparse
import json
import multiprocessing
import random
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from unittest.mock import patch

from tools import profile_agent as meter


ARMS = ("direct", "llm", "hybrid")


def schedule(cases, seed):
    """Each cohort sees each strategy first, second and last once over three rounds."""
    blocks = {}
    for case in cases:
        blocks.setdefault(case["cohort"], []).append(case["id"])
    if len(blocks) not in (1, 3) or any(len(ids) != 6 for ids in blocks.values()):
        raise ValueError("Expected one or three cohorts of six tasks")
    rng = random.Random(seed)
    names = list(blocks)
    rng.shuffle(names)
    plan = []
    for rnd in range(3):
        for slot in range(len(names)):
            name = names[(slot + rnd) % len(names)]
            ids = blocks[name].copy()
            rng.shuffle(ids)
            for i in range(3):
                plan.append(dict(round=rnd+1, cohort=name, arm=ARMS[(i + (slot if len(names) == 3 else rnd)) % 3], ids=ids))
    return plan


def measure(job):
    folder, rnd, key, arm, split = job
    target = folder / f"r{rnd}-{key}-{arm}.json"
    with patch.object(meter.MultiAgentOrchestrator, "summary_strategy", arm):
        meter.barrier.wait(timeout=120)
        row = meter.profile(split if rnd else "dev", key if rnd else "dev-single-1", target)
    return int(not row["failures"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument("--seed", type=int, default=1801)
    parser.add_argument("--split", choices=["supervision", "tail"], default="supervision")
    args = parser.parse_args()
    root = args.output.resolve()
    cases = json.loads(meter.ev.SOURCES[args.split].read_text(encoding="utf8"))
    plan = schedule(cases, args.seed)
    root.mkdir(parents=True)
    (root / "schedule.json").write_text(json.dumps(plan, indent=2), encoding="utf8")
    ctx = multiprocessing.get_context("spawn")
    with ProcessPoolExecutor(6, mp_context=ctx, initializer=meter.init_worker,
                             initargs=(ctx.Barrier(6),)) as pool:
        list(pool.map(measure, [(root, 0, f"warmup-{i}", "llm", args.split) for i in range(6)]))
        for wave in plan:
            results = list(pool.map(measure, [(root, wave["round"], key, wave["arm"], args.split) for key in wave["ids"]]))
            print(wave["round"], wave["cohort"], wave["arm"], sum(results), flush=True)


if __name__ == "__main__":
    main()
