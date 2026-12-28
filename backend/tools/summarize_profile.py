"""Verify and summarize an existing tools.profile_agent run without calling a model."""
import argparse
import csv
import hashlib
import json
import math
import statistics
from pathlib import Path


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


def union_ms(spans):
    """Overlapping parallel calls of a stage only count once toward elapsed time."""
    total = end = 0.0
    for span in sorted(spans, key=lambda s: s["start_ms"]):
        total += max(0, span["end_ms"] - max(end, span["start_ms"]))
        end = max(end, span["end_ms"])
    return total


def detail(path, arm, rnd, case):
    report = read(path)
    spans = read(path.with_suffix(".spans.json"))
    row, = report["cases"]
    if any(row[k] != v for k, v in case.items()) or report["mode"] != "live":
        raise ValueError(f"Unexpected task or mode in {path}")
    model = [s for s in spans if s["stage"] in ("router", "specialist", "summary")]
    if (row["total_tokens"] is None or len(model) != row["model_calls"]
            or sum(s["total_tokens"] for s in model) != row["total_tokens"]):
        raise ValueError(f"Cannot reconcile model usage for {path}")
    calls = [c for turn in row["turns"] for c in turn["calls"]]
    tools = [s for s in spans if s["stage"] == "tool"]
    hit = row["model_calls"] == 0 and any(c["tool"] == "list_product_prices" for c in calls)
    result = dict(round=rnd, arm=arm, id=row["id"], cohort=row["cohort"], kind=row["kind"],
                  strict=not row["failures"], facts=row["facts_ok"], path=row["path_ok"],
                  invalid=row["invalid_write"], writes=row["writes"], ms=row["ms"],
                  tokens=row["total_tokens"], calls=row["model_calls"], direct=hit,
                  tool_calls=len(calls), errors=" / ".join(row["failures"]))
    for stage in ("router", "specialist", "summary"):
        part = [s for s in model if s["stage"] == stage]
        result[stage + "_calls"] = len(part)
        for field in ("input_tokens", "output_tokens", "total_tokens"):
            result[f"{stage}_{field}"] = sum(s[field] for s in part)
    for stage in ("route_wall", "specialist", "tool", "summary_wall"):
        result[stage + "_ms"] = round(union_ms([s for s in spans if s["stage"] == stage]), 3)
    if sorted(s["tool"] for s in tools) != sorted(c["tool"] for c in calls):
        result["tool_ms"] = None
    return result


def metrics(rows):
    times = sorted(r["ms"] for r in rows)
    result = dict(n=len(rows), p50=statistics.median(times), p95=times[math.ceil(.95 * len(times)) - 1],
                  mean_ms=statistics.mean(times), missing_tool_time=sum(r["tool_ms"] is None for r in rows))
    for field in ("strict", "facts", "path", "invalid", "writes", "direct", "tokens", "calls", "tool_calls"):
        result[field] = sum(r[field] for r in rows)
    for key in rows[0]:
        if key.endswith("_tokens"):
            result[key] = sum(r[key] for r in rows)
        if key.endswith("_ms"):
            values = [r[key] for r in rows if r[key] is not None]
            result[key] = statistics.mean(values) if values else None
    return result


def summarize(root):
    source = Path(__file__).resolve().parents[1] / "evaluation" / "latency.json"
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    cases = {c["id"]: c for c in read(source)}
    plan = read(root / "schedule.json")
    settings_file = root / "config.json"
    run = read(settings_file) if settings_file.exists() else {}
    if run.get("simple_only"):
        cases = {k: c for k, c in cases.items() if c["cohort"] == "simple"}
    rows = []
    config = None
    for wave in plan:
        rnd, arm = wave["round"], wave["arm"]
        for key in wave["ids"]:
            path = root / f"r{rnd}-{key}-{arm}.json"
            report = read(path)
            settings = {k: report[k] for k in ("model", "temperature", "database", "architecture",
                                               "routing_mode", "vector_store", "ablation", "call_limit")}
            config = config or settings
            if config != settings or report["cases_sha256"] != digest:
                raise ValueError(f"Settings or test set changed in {path}")
            rows.append(detail(path, arm, rnd, cases[key]))
    rounds = sorted({row["round"] for row in rows})
    if not rounds or rounds != list(range(1, run.get("rounds", len(rounds)) + 1)):
        raise ValueError("Incomplete rounds")
    expected = {(rnd, arm, key) for rnd in rounds for key in cases for arm in ("baseline", "direct")}
    if len(rows) != len(expected) or {(r["round"], r["arm"], r["id"]) for r in rows} != expected:
        raise ValueError("Missing or duplicated task")
    with (root / "stages.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)
    summary = {"config": config}
    for group in ["all", "simple", "control", "compound"]:
        subset = [row for row in rows if group == "all" or row["cohort"] == group]
        if not subset:
            continue
        summary[group] = {arm: metrics([r for r in subset if r["arm"] == arm]) for arm in ("baseline", "direct")}
    summary["rounds"] = {rnd: {arm: metrics([r for r in rows if r["round"] == rnd and r["arm"] == arm])
                               for arm in ("baseline", "direct")} for rnd in rounds}
    (root / "metrics.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf8")
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    print(json.dumps(summarize(parser.parse_args().run)["all"], indent=2))
