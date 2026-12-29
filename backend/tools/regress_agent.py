"""Run the multi-agent regression once per case from backend. Live calls are billable."""

import argparse
import hashlib
import json
import random
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

DATA = Path(__file__).resolve().parents[1] / "evaluation"


SUITES = ("precision", "verify", "batch", "acceptance", "latency", "supervision", "tail")


def schedule(suite="history"):
    tasks = []
    sources = ([DATA / f"{suite}.json"] if suite in (*SUITES, "robustness") else
               sorted(DATA.glob("agent_*.json")) + sorted((DATA / "supplemental").glob("*.json")))
    if suite in ("full", "full21"):
        sources.extend(DATA / f"{name}.json" for name in SUITES)
    if suite == "full21":
        sources.append(DATA / "contrast.json")
    for source in sources:
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        for case in json.loads(source.read_text(encoding="utf8")):
            group = source.stem if source.parent != DATA or source.stem == "contrast" else case["split"]
            if source.stem == "robustness":
                group = case["cohort"]
            tasks.append(dict(id=case["id"], split=case["split"], source=source.relative_to(DATA).as_posix(),
                              group=group, sha256=digest))
    if not tasks or len({t["id"] for t in tasks}) != len(tasks):
        raise ValueError("Expected non-empty sets with unique case IDs")
    random.Random(1501).shuffle(tasks)
    return tasks


def worker(root, index):
    from tools import evaluate_agent as ev

    original = ev.read_turn
    cards = []

    def capture(*args, **kwargs):
        events = original(*args, **kwargs)
        ui = []
        for event in events:
            if event["type"] == "input_form":
                ui.append(dict(type="input_form", form={**event["form"], "form_id": "local-replay"}))
            elif event["type"] == "confirmation_required":
                op = {k: event["operation"][k] for k in ("action", "risk_level", "status", "impact")}
                ui.append(dict(type="confirmation_required", operation=dict(op, operation_uuid="local-replay")))
        cards.append(ui)
        return events

    ev.read_turn = capture
    for task in json.loads((root / "schedule.json").read_text(encoding="utf8")):
        if task["worker"] != index:
            continue
        cards.clear()
        source = DATA / task["source"]
        if hashlib.sha256(source.read_bytes()).hexdigest() != task["sha256"]:
            raise ValueError("Test data changed during run")
        ev.SOURCES[task["split"]] = source
        target = root / "reports" / (task["id"] + ".json")
        code = ev.main(["--live", "--split", task["split"], "--case", task["id"], "--output", str(target)])
        if code not in (0, 1) or not target.is_file():
            raise RuntimeError(task["id"])
        (root / "cards" / target.name).write_text(json.dumps(cards, ensure_ascii=False), encoding="utf8")
        row, = json.loads(target.read_text(encoding="utf8"))["cases"]
        # A local call cap is a scored failure, not a provider outage.
        interrupted = "stream_error" in row["failures"] and "budget_exhausted" not in row["failures"]
        if row["total_tokens"] is None or interrupted:
            raise RuntimeError(f"Missing model response for {task['id']}. Inspect the run before continuing.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--suite", choices=["history", "full", "full21", "robustness", *SUITES], default="history")
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--worker", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--live", action="store_true", required=True)
    args = parser.parse_args()
    root = args.output.resolve()
    if args.worker is not None:
        return worker(root, args.worker)
    if args.workers < 1:
        parser.error("workers must be positive")
    tasks = schedule(args.suite)
    for i, task in enumerate(tasks):
        task["worker"] = i % args.workers
    root.mkdir(parents=True)
    (root / "suite.txt").write_text(args.suite, encoding="utf8")
    for folder in ("reports", "cards"):
        (root / folder).mkdir()
    (root / "schedule.json").write_text(json.dumps(tasks, indent=2), encoding="utf8")

    def start(index):
        with (root / f"worker-{index}.txt").open("x", encoding="utf8") as log:
            subprocess.run([sys.executable, "-m", "tools.regress_agent", "--live", "--output", str(root),
                            "--worker", str(index)], stdout=log, stderr=subprocess.STDOUT, check=True)

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        list(pool.map(start, range(args.workers)))


if __name__ == "__main__":
    main()
