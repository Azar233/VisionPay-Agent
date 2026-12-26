"""Compare matching live reports from tools.evaluate_agent, including disjoint batches."""

import argparse
import csv
import json
from collections import Counter
from pathlib import Path

from tools.evaluate_agent import SOURCES, score_query, summarize


def compare(reports):
    groups = {"single": {}, "multi": {}}
    keys = ("model", "temperature", "database", "vector_store", "call_limit",
            "routing_mode", "split", "cases_sha256")
    config = {k: reports[0][k] for k in keys}
    for report in reports:
        if report.get("ablation"):
            raise ValueError("Do not mix ablations into the architecture comparison")
        if report["mode"] != "live" or any(report[k] != config[k] for k in keys):
            raise ValueError("Only matching live configurations can be paired")
        bucket = groups[report["architecture"]]
        for row in report["cases"]:
            if row["id"] in bucket:
                raise ValueError(f"Duplicate case: {row['id']}")
            bucket[row["id"]] = row

    source = SOURCES[config["split"]]
    expected = [c for c in json.loads(source.read_text(encoding="utf8")) if c["split"] == config["split"]]
    if any(set(group) != {c["id"] for c in expected} for group in groups.values()):
        raise ValueError("Both groups must cover the entire split")
    pairs = []
    for case in expected:
        pair = {"id": case["id"], "kind": case["kind"], "input": " / ".join(case["messages"])}
        winners = []
        for arch, group in groups.items():
            row = group[case["id"]]
            if any(row[key] != value for key, value in case.items()):
                raise ValueError(f"Different input or initial state: {case['id']}")
            if not row["failures"]:
                winners.append(arch)
            query = score_query(row)
            for key in ("path_ok", "facts_ok"):
                pair[f"{arch}_{key}"] = query.get(key)
            for name in ("ms", "total_tokens", "model_calls", "final_price", "writes", "completed", "invalid_write"):
                pair[f"{arch}_{name}"] = row[name]
            pair[f"{arch}_failures"] = " / ".join(row["failures"])
            pair[f"{arch}_tools"] = " / ".join(c["tool"] for t in row["turns"] for c in t["calls"])
            pair[f"{arch}_alternatives"] = " / ".join(a for t in row["turns"] for a in t["alternative_evidence"])
        pair["passed"] = "both" if len(winners) == 2 else winners[0] if winners else "neither"
        pairs.append(pair)

    result = {"config": config, "paired": Counter(p["passed"] for p in pairs)}
    for arch, group in groups.items():
        rows = list(group.values())
        known = [r["total_tokens"] for r in rows if r["total_tokens"] is not None]
        result[arch] = {**summarize(rows), "tokens_observed": sum(known), "tasks_with_usage": len(known)}
    return result, pairs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reports", nargs="+", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result, pairs = compare([json.loads(p.read_text(encoding="utf8")) for p in args.reports])
    args.output.mkdir(parents=True, exist_ok=False)
    with (args.output / "pairs.csv").open("x", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=pairs[0].keys())
        writer.writeheader()
        writer.writerows(pairs)
    data = json.dumps(result, ensure_ascii=False, indent=2)
    (args.output / "summary.json").write_text(data, encoding="utf8")
    print(data)


if __name__ == "__main__":
    main()
