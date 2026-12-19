"""Decision-quality check: a lookup table over signal patterns (which of A-F fired), fitted on DEV only.

For each simulator seed:
  1. Collect dev and test evidence with the active version (signals do not depend on weights).
  2. For each signal pattern seen at least MIN_N times on dev, estimate P(fraud | pattern) with smoothing.
     Non-approve when p >= t, where t is chosen on DEV by a grid under the same constraints used for v4:
     false-alarm rate <= gate budget, escalation share <= cap, decline precision >= floor, lowest weighted cost.
     Decline when p >= 0.5, otherwise escalate.
  3. Patterns with fewer dev alerts fall back to the active version's recommendation.
  4. Score on the TEST split with the same metrics as run_eval, and compare with the active version.

Writes reports/pattern_policy.json. Nothing is written to config.json or state/.
"""
from __future__ import annotations

import collections
import json
import pathlib
import statistics
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from fraud_copilot.config import load_config, resolve  # noqa: E402
from run_eval import collect, metrics  # noqa: E402

SEEDS = [42, 7, 101, 2026, 9001, 11, 12, 13, 14, 15]
SEED_DIR = ROOT / "data" / "seeds"
import os
MIN_N = int(os.environ.get("PATTERN_MIN_N", "5"))   # dev alerts a pattern needs before the table uses it
PATTERN_KEYS = "ABCDEF"


def pattern(row):
    s = row["signals"] or {}
    return "".join(k for k in PATTERN_KEYS if s.get(k))


def pattern_rates(dev_rows):
    counts = collections.defaultdict(lambda: [0, 0])   # pattern -> [n, fraud]
    for r in dev_rows:
        counts[pattern(r)][0] += 1
        counts[pattern(r)][1] += bool(r["is_fraud"])
    return {pat: (f + 0.5) / (n + 1) for pat, (n, f) in counts.items() if n >= MIN_N}


def table_at(rates, t):
    return {pat: ("decline" if p >= 0.5 else "escalate") if p >= t else None for pat, p in rates.items()}


def fit_table(dev_rows, cfg, active_rows):
    """Grid over the non-approve threshold t, on DEV, under the v4 constraints. Returns (table, t)."""
    rates = pattern_rates(dev_rows)
    best = None
    for t in [i / 100 for i in range(5, 61, 2)]:
        table = table_at(rates, t)
        m = metrics(apply_table(dev_rows, table), cfg["cost_weights"])
        ok = (m["fp_rate"] <= cfg["gate"]["max_fp_rate"] and m["escalation_share"] <= cfg["max_escalation_share"]
              and (m["decline_precision"] is None or m["decline_precision"] >= cfg["min_decline_precision"]))
        if ok and (best is None or m["weighted_cost"] < best[0]):
            best = (m["weighted_cost"], t, table)
    if best is None:
        return {}, None
    return best[2], best[1]


def apply_table(rows, table):
    out = []
    for r in rows:
        rec = table.get(pattern(r), "__fallback__")
        out.append({**r, "rec": r["rec"] if rec == "__fallback__" else (rec or "approve")})
    return out


def main():
    cfg = load_config()
    main_db = resolve(cfg["data"]["db_path"])
    cost_w = cfg["cost_weights"]
    per_seed = {}
    for seed in SEEDS:
        db = main_db if seed == 42 else SEED_DIR / f"synthetic_seed{seed}.db"
        dev = collect(db, cfg, "dev", "v4")
        test = collect(db, cfg, "test", "v4")
        table, t = fit_table(dev, cfg, dev)
        base = metrics(test, cost_w)
        cand = metrics(apply_table(test, table), cost_w)
        dev_cand = metrics(apply_table(dev, table), cost_w)
        per_seed[seed] = {"active_v4_test": {k: base[k] for k in ("fn_rate", "fp_rate", "weighted_cost", "escalation_share", "decline_precision", "triage_accuracy")},
                          "pattern_table_test": {k: cand[k] for k in ("fn_rate", "fp_rate", "weighted_cost", "escalation_share", "decline_precision", "triage_accuracy")},
                          "pattern_table_dev": {k: dev_cand[k] for k in ("fn_rate", "fp_rate", "weighted_cost", "escalation_share")},
                          "threshold_t": t, "patterns_in_table": len(table)}
        print(f"seed {seed} done", flush=True)

    summary = {}
    for label in ("active_v4_test", "pattern_table_test"):
        summary[label] = {}
        for k in ("fn_rate", "fp_rate", "weighted_cost", "escalation_share", "triage_accuracy"):
            vals = [per_seed[s][label][k] for s in SEEDS if per_seed[s][label][k] is not None]
            summary[label][k] = {"mean": round(statistics.mean(vals), 4), "sd": round(statistics.stdev(vals), 4)}
    out = {"seeds": SEEDS, "min_n": MIN_N, "rule": "non-approve if p >= t (t chosen on dev under v4 constraints); decline if p >= 0.5; fallback to v4 below MIN_N",
           "summary": summary, "per_seed": {str(k): v for k, v in per_seed.items()}}
    out_name = f"pattern_policy_minn{MIN_N}.json"
    (ROOT / "reports" / out_name).write_text(json.dumps(out, indent=2, default=str))
    for label in summary:
        print(label, {k: f"{v['mean']} ± {v['sd']}" for k, v in summary[label].items()})


if __name__ == "__main__":
    main()
