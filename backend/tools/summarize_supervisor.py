"""Audit a counterbalanced Supervisor run. No model access required."""
import argparse
import csv
import hashlib
import json
from pathlib import Path

from tools.summarize_profile import detail, metrics, read

ARMS = ("direct", "llm", "hybrid")


def aggregate(rows):
    totals = metrics(rows)
    for key in ("complete", "fields", "correct", "summary_calls"):
        totals[key] = sum(r[key] for r in rows)
    for merge in ("structured", "llm", "not_run"):
        totals[merge] = sum(r["merge"] == merge for r in rows)
    return totals


def summarize(root):
    plan = read(root / "schedule.json")
    split = "tail" if len(plan) == 9 else "supervision"
    source = Path(__file__).resolve().parents[1] / "evaluation" / f"{split}.json"
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    cases = {c["id"]: c for c in read(source)}
    config = None
    rows = []
    seen = set()
    positions = set()
    for i, wave in enumerate(plan):
        rnd, arm = wave["round"], wave["arm"]
        if len(wave["ids"]) != 6 or rnd != i // (len(cases) // 2) + 1:
            raise ValueError("Unexpected concurrency or round")
        for key in wave["ids"]:
            case = cases[key]
            if case["cohort"] != wave["cohort"]:
                raise ValueError("Mixed cohort")
            seen.add((rnd, arm, key))
            positions.add((i % 3, arm, key))
            path = root / f"r{rnd}-{key}-{arm}.json"
            report = read(path)
            settings = {k: report[k] for k in ("model", "temperature", "database", "architecture",
                                               "routing_mode", "vector_store", "ablation", "call_limit")}
            config = config or settings
            if config != settings or report["cases_sha256"] != digest:
                raise ValueError(f"Changed settings or cases in {path}")
            row = detail(path, arm, rnd, case)
            turn, = report["cases"][0]["turns"]
            merge = turn["merge"] or ("llm" if row["summary_calls"] else "not_run")
            if ((merge == "llm") != bool(row["summary_calls"]) or
                    (merge == "direct" and arm != "direct") or
                    (merge == "structured" and arm != "hybrid")):
                raise ValueError(f"Inconsistent summary trace in {path}")
            missing = set(turn["answer"]["missing"])
            if case["extended"]:
                for field in ("product", "class"):
                    if field + "_answer" in turn["failures"]:
                        missing.add("product_id" if field == "product" else "class_name")
            fields = 5 if case["extended"] else 3
            row.update(direct=merge == "direct", merge=merge, wave=i+1, complete=not missing,
                       fields=fields, correct=fields-len(missing), missing=" ".join(sorted(missing)))
            rows.append(row)
    expected = {(rnd, arm, key) for rnd in (1, 2, 3) for arm in ARMS for key in cases}
    if seen != expected or len(rows) != len(expected) or len(positions) != len(expected):
        raise ValueError("Missing, duplicated or unbalanced tasks")
    with (root / "stages.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)
    result = {"config": config}
    for label in ("all", "parallel", "pipeline", "extended", "r1", "r2", "r3"):
        subset = [r for r in rows if label in ("all", r["cohort"], f"r{r['round']}")]
        if not subset:
            continue
        result[label] = {arm: aggregate([r for r in subset if r["arm"] == arm]) for arm in ARMS}
    (root / "metrics.json").write_text(json.dumps(result, indent=2), encoding="utf8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    summarize(parser.parse_args().root)
