"""Verify a completed tools.regress_agent run and print aggregate metrics only."""

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path

from tools.evaluate_agent import answer_completeness, score_query, summarize
from tools.regress_agent import DATA, schedule


def load_run(root):
    plan = json.loads((root / "schedule.json").read_text(encoding="utf8"))
    split = plan[0]["split"] if plan else None
    suite_file = root / "suite.txt"
    expected_plan = schedule(suite_file.read_text(encoding="utf8") if suite_file.exists() else split)
    if [{k: v for k, v in task.items() if k != "worker"} for task in plan] != expected_plan:
        raise ValueError("Scheduled cases differ from the current datasets")
    config = None
    groups = defaultdict(list)
    sources = {}
    for task in plan:
        source = task["source"]
        if source not in sources:
            data = json.loads((DATA / source).read_text(encoding="utf8"))
            sources[source] = {case["id"]: case for case in data}
        path = root / "reports" / (task["id"] + ".json")
        report = json.loads(path.read_text(encoding="utf8"))
        settings = {k: report[k] for k in ("architecture", "mode", "model", "temperature", "database",
                                           "vector_store", "routing_mode", "ablation", "call_limit")}
        if config is None:
            config = settings
        row, = report["cases"]
        expected = sources[source][task["id"]]
        if (config != settings or report["cases_sha256"] != task["sha256"]
                or report["split"] != task["split"] or report["mode"] != "live"
                or report["architecture"] != "multi"
                or any(row[k] != v for k, v in expected.items())
                or any(row[k] != v for k, v in score_query(row).items())
                or report["summary"]["passed"] != int(not row["failures"])):
            raise ValueError(f"Inconsistent report for {task['id']}")
        # Re-evaluate field coverage without changing archived strict verdicts.
        # Long replies are clipped in reports, so retain their original full-text measurement.
        for turn in row["turns"]:
            if "answer" in turn and len(turn["reply"]) < 1200:
                turn["answer"] = answer_completeness(row, turn["reply"], kind=row["kind"],
                                                    failures=turn["failures"])
        groups[task["group"]].append(row)
    return config, groups


def metrics(rows):
    stats = summarize(rows)
    turns = [t for r in rows for t in r["turns"]]
    stats.update(
        route_graded=sum(t["route_ok"] is not None for t in turns),
        writes=sum(r["writes"] for r in rows),
        completed=sum(r["completed"] for r in rows),
        model_calls=sum(r["model_calls"] for r in rows),
        known_tokens=sum(r["total_tokens"] or 0 for r in rows),
        missing_usage=sum(r["total_tokens"] is None for r in rows),
        errors=dict(Counter(e for r in rows for e in r["failures"])),
    )
    # Keep the historical pure-query denominator separate from mixed requests.
    mixed = [r for r in rows if r["kind"] == "mixed"]
    if mixed:
        stats["mixed_queries"] = {
            "total": len(mixed),
            "answers_complete": sum(bool(r["turns"] and r["turns"][-1].get("answer", {}).get("complete"))
                                    for r in mixed),
            "facts_correct": sum(score_query(dict(r, kind="multi"))["facts_ok"] for r in mixed),
        }
    return stats


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    args = parser.parse_args()
    config, groups = load_run(args.run)
    rows = [row for group in groups.values() for row in group]
    print(json.dumps({"config": config, "overall": metrics(rows),
                      "groups": {name: metrics(group) for name, group in sorted(groups.items())}},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
