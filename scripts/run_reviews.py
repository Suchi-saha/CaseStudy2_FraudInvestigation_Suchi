"""Run the review loop over dev alerts with a SIMULATED analyst, and log every round.

  python scripts/run_reviews.py --n 200 --error-rate 0.10 --reset

The simulated analyst knows the ground-truth label and gets it wrong with probability --error-rate.
That makes the override signal a simulation of analyst disagreement, not a measurement of real analysts.
The agent never sees the label; only the simulated reviewer does.
"""
from __future__ import annotations

import argparse
import pathlib
import random
import sqlite3
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fraud_copilot.config import load_config, resolve  # noqa: E402
from fraud_copilot.review import REVIEW_LOG, review_loop, simulated_analyst  # noqa: E402
from fraud_copilot.tools import AuditLog  # noqa: E402


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=200)
    ap.add_argument("--error-rate", type=float, default=0.10)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--reset", action="store_true")
    args = ap.parse_args(argv)
    cfg = load_config()
    db = resolve(cfg["data"]["db_path"])
    if args.reset and REVIEW_LOG.exists():
        REVIEW_LOG.unlink()
    rng = random.Random(args.seed)
    con = sqlite3.connect(db)
    alerts = con.execute("SELECT alert_id, ground_truth_decision FROM alerts WHERE split='dev' "
                         "ORDER BY alert_id LIMIT ?", (args.n,)).fetchall()
    con.close()
    from fraud_copilot.versions import get_active
    counts = {}
    for alert_id, truth in alerts:
        r = review_loop(alert_id, db, cfg, simulated_analyst(truth, args.error_rate, rng),
                        mode="template", audit=AuditLog(path=None), source="simulated")
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    print(f"Reviewed {len(alerts)} dev alerts with the simulated analyst (error rate {args.error_rate}).")
    for k, v in sorted(counts.items()):
        print(f"  {k}: {v}")
    print(f"Log: {REVIEW_LOG}  (version under review: {get_active(cfg)})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
