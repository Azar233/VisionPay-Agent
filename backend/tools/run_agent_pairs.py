"""Counterbalanced two-round evaluation. No model calls unless --live is explicit."""

import argparse
import csv
import json
import random
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime

from tools.evaluate_agent import CASES, SOURCES, main as evaluate, summarize


def schedule(ids, baseline, seed):
    ids = list(ids)
    if not ids or len(ids) != len(set(ids)):
        raise ValueError("Expected nonempty, unique case IDs")
    random.Random(seed).shuffle(ids)
    for rnd in (1, 2):
        for i, key in enumerate(ids):
            order = [baseline, "multi"]
            if (i + rnd - 1) % 2:
                order.reverse()
            yield {"round": rnd, "id": key, "order": order}


def run_pair(job):
    split, entry, folder = job
    records = {}
    for arm in entry["order"]:
        dest = folder / f"r{entry['round']}-{entry['id']}-{arm}.json"
        args = ["--live", "--split", split, "--case", entry["id"], "--output", str(dest)]
        if arm == "single":
            args += ["--architecture", "single"]
        elif arm != "multi":
            args += ["--ablation", arm]
        # A grading failure is a valid observation. Keep the opposite arm.
        evaluate(args)
        row, = json.loads(dest.read_text(encoding="utf8"))["cases"]
        records[arm] = row
    return records


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", choices=SOURCES, default="validation")
    parser.add_argument("--baseline", choices=["single", "no-fast", "rules", "serial"], default="single")
    parser.add_argument("--seed", type=int, default=601)
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--live", action="store_true", help="Run both rounds using the configured paid API")
    args = parser.parse_args()
    if args.workers < 1:
        parser.error("workers must be positive")
    cases = json.loads(SOURCES[args.split].read_text(encoding="utf8"))
    ids = [c["id"] for c in cases if c["split"] == args.split]
    plan = list(schedule(ids, args.baseline, args.seed))
    folder = CASES.parents[2] / ".runtime" / "agent-eval" / datetime.now().strftime("paired-%Y%m%d-%H%M%S-%f")
    folder.mkdir(parents=True, exist_ok=False)
    (folder / "schedule.json").write_text(json.dumps(plan, indent=2), encoding="utf8")
    print(f"{2 * len(plan)} planned task executions: {folder}", flush=True)
    if not args.live:
        return

    # Each process owns its SQLAlchemy session factory and patched model clients.
    summary = {}
    with ProcessPoolExecutor(max_workers=args.workers) as pool, (folder / "pairs.csv").open(
        "x", encoding="utf-8-sig", newline=""
    ) as output:
        writer = csv.writer(output)
        writer.writerow(["round", "id", "first", "arm", "passed", "path_ok", "facts_ok", "ms", "tokens", "failures"])
        for rnd in (1, 2):
            entries = [e for e in plan if e["round"] == rnd]
            groups = {args.baseline: [], "multi": []}
            jobs = [(args.split, e, folder) for e in entries]
            for entry, pair in zip(entries, pool.map(run_pair, jobs)):
                for arm, row in pair.items():
                    groups[arm].append(row)
                    writer.writerow([rnd, row["id"], entry["order"][0], arm, not row["failures"],
                                     row.get("path_ok"), row.get("facts_ok"), row["ms"], row["total_tokens"],
                                     " / ".join(row["failures"])])
            summary[rnd] = {arm: summarize(rows) for arm, rows in groups.items()}
    (folder / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf8")


if __name__ == "__main__":
    main()
