"""Robustness check across simulator seeds. Same configuration on every seed, NO re-tuning.

  python scripts/multi_seed.py

v2 and v4 weights/cut-offs were chosen on seed 42 dev. Here they are applied unchanged to other seeds'
TEST splits. Writes reports/multi_seed.json with mean and SD per version.
"""
from __future__ import annotations

import json
import pathlib
import statistics
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "synthetic_data"))

import generate_data  # noqa: E402
from fraud_copilot.config import load_config, resolve  # noqa: E402
from run_eval import collect, metrics  # noqa: E402

SEEDS = [42, 7, 101, 2026, 9001, 11, 12, 13, 14, 15]   # 42 = main database (tuned on it); the rest are never tuned on
VERSIONS = ["v1", "v2", "v4"]
SEED_DIR = ROOT / "data" / "seeds"
KEYS = ["triage_accuracy", "fn_rate", "fp_rate", "escalation_share", "decline_precision", "weighted_cost"]


def main():
    cfg = load_config()
    main_db = resolve(cfg["data"]["db_path"])
    SEED_DIR.mkdir(parents=True, exist_ok=True)
    per_seed = {}
    for seed in SEEDS:
        db = main_db if seed == 42 else SEED_DIR / f"synthetic_seed{seed}.db"
        if seed != 42 and not db.exists():
            generate_data.generate(db, seed=seed)
        per_seed[seed] = {}
        for v in VERSIONS:
            per_seed[seed][v] = metrics(collect(db, cfg, "test", v), cfg["cost_weights"])
        print(f"seed {seed} done", flush=True)

    summary = {}
    for v in VERSIONS:
        summary[v] = {}
        for k in KEYS:
            vals = [per_seed[s][v][k] for s in SEEDS if per_seed[s][v][k] is not None]
            summary[v][k] = {"mean": round(statistics.mean(vals), 4),
                             "sd": round(statistics.stdev(vals), 4) if len(vals) > 1 else 0.0,
                             "min": round(min(vals), 4), "max": round(max(vals), 4)}
    out = {"seeds": SEEDS, "versions": VERSIONS, "note": "no re-tuning on any seed; test split only",
           "summary": summary, "per_seed": {str(s): {v: {k: per_seed[s][v][k] for k in KEYS} for v in VERSIONS}
                                            for s in SEEDS}}
    (ROOT / "reports" / "multi_seed.json").write_text(json.dumps(out, indent=2))
    for v in VERSIONS:
        print(v, {k: f"{summary[v][k]['mean']} ± {summary[v][k]['sd']}" for k in KEYS})


if __name__ == "__main__":
    main()
