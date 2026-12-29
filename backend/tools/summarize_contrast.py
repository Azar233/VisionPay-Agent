"""Validate and summarize a completed phase 20 run offline, keeping failed cases."""
import argparse
import csv
import hashlib
import json
import math
from pathlib import Path
from statistics import median

from tools.evaluate_agent import score_query
from tools.profile_contrast import SOURCE, schedule
from tools.summarize_profile import read


def stats(rows):
    result = {"n": len(rows)}
    for metric in ("ms", "last_ms"):
        vals = sorted(r[metric] for r in rows)
        result[metric] = dict(p50=median(vals), p95=vals[math.ceil(.95 * len(vals))-1])
    for field in ("passed", "tokens", "model_calls", "read", "complete", "facts", "route_hit",
                  "price_calls", "extra_reads", "identical", "forms_ok", "writes", "completed",
                  "invalid", "prewrite", "replays", "old_denied", "wrong_scope"):
        result[field] = sum(r[field] for r in rows)
    return result


def record(case, trace):
    turn = case["turns"][-1]
    query = case["cohort"] != "write"
    lookups = trace[-1]["lookups"]
    facts = score_query(dict(case, kind="multi"))["facts_ok"] if query else False
    return dict(
        id=case["id"], cohort=case["cohort"], kind=case["kind"], passed=not case["failures"],
        ms=case["ms"], last_ms=trace[-1]["ms"], tokens=case["total_tokens"], model_calls=case["model_calls"],
        read=query, complete=query and turn["answer"]["complete"], facts=facts,
        method=turn["method"], route_hit=turn["method"] in ("read_and_choose", "referenced_price"),
        price_calls=len(lookups), extra_reads=max(0, len(lookups)-1) if query else 0,
        identical=len(lookups)-len(set(map(tuple, lookups))),
        wrong_scope=query and any(tool != "list_product_prices" or version != case["dataset"]
                                  for tool, version, *_ in lookups),
        forms_ok=bool(turn.get("unbiased_form")), writes=case["writes"], completed=case["completed"],
        invalid=case["invalid_write"], prewrite="premature_write" in case["failures"],
        replays=case.get("replayed", 0), old_denied=case.get("old_http")==409 and case.get("token_http")==409,
        failures=" / ".join(case["failures"]))


def summarize(root):
    tasks = read(SOURCE)
    config_file = root / "config.json"
    subset = config_file.exists() and read(config_file)["references_only"]
    if subset:
        tasks = [c for c in tasks if c["cohort"] == "reference"]
    digest = hashlib.sha256(SOURCE.read_bytes()).hexdigest()
    cases = {t["id"]: t for t in tasks}
    plan = read(root / "schedule.json")
    if schedule(tasks) != plan or len(cases) != (6 if subset else 24):
        raise ValueError("Schedule or inventory changed")
    config = None
    rows = []
    for wave in plan:
        rnd, arm = wave["round"], wave["arm"]
        for key in wave["ids"]:
            path = root / f"r{rnd}-{key}-{arm}.json"
            report = read(path)
            trace = read(path.with_suffix(".trace.json"))
            case, = report["cases"]
            settings = {k: report[k] for k in ("architecture", "model", "routing_mode", "temperature",
                                               "database", "call_limit", "vector_store", "ablation")}
            config = config or settings
            if (report["mode"] != "live" or report["cases_sha256"] != digest or settings != config
                    or any(case[k] != v for k, v in cases[key].items())
                    or case["total_tokens"] is None or len(trace) != len(case["messages"])
                    or len(trace) != len(case["turns"]) or "stream_error" in case["failures"]):
                raise ValueError(f"Inconsistent report {path}")
            for t, tr in zip(case["turns"], trace):
                names = [c["tool"] for c in t["calls"] if c["tool"] in ("list_product_prices","search_product_prices")]
                if names != [lookup[0] for lookup in tr["lookups"]]:
                    raise ValueError(f"Tool mismatch {path}")
            rows.append(dict(round=rnd, arm=arm, **record(case, trace)))
    by = {(r["round"],r["arm"],r["id"]):r for r in rows}
    if len(by) != 4 * len(cases):
        raise ValueError("Missing or duplicated reports")
    pairs = []
    for rnd in (1, 2):
        for key in cases:
            a,b = [by[rnd,arm,key] for arm in ("baseline","scoped")]
            pairs.append(dict(id=key, round=rnd, cohort=a["cohort"], ms_saved=round(a["ms"]-b["ms"],2),
                              last_ms_saved=round(a["last_ms"]-b["last_ms"],2), tokens_saved=a["tokens"]-b["tokens"],
                              baseline_pass=a["passed"], scoped_pass=b["passed"]))
    for name, items in (("tasks",rows),("pairs",pairs)):
        with (root / f"{name}.csv").open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f,fieldnames=items[0])
            writer.writeheader()
            writer.writerows(items)
    result = {"config":config}
    for label in ("all","parallel","reference","mixed","write","r1","r2","query"):
        group = [r for r in rows if label in ("all",r["cohort"],f"r{r['round']}") or (label=="query" and r["read"])]
        if not group:
            continue
        result[label] = {arm:stats([r for r in group if r["arm"]==arm]) for arm in ("baseline","scoped")}
    (root / "metrics.json").write_text(json.dumps(result,indent=2),encoding="utf8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root",type=Path)
    summarize(parser.parse_args().root)
