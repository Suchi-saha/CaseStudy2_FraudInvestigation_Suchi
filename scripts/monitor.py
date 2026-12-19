"""Production health monitor. Runs the copilot over a window of alerts and checks the window against thresholds.

  python scripts/monitor.py --baseline            # signal rates on DEV -> reports/monitor_baseline.json
  python scripts/monitor.py --split test --n 200  # one monitoring window -> reports/monitor.json

Each window appends its decisions to logs/decisions.jsonl and its tool calls to logs/tool_calls.jsonl.
Template mode is used (no model calls), so latency here is the pipeline's own latency, not the LLM's.
Overrides are read from state/reviews.jsonl (human reviews only). Thresholds: config.json "monitoring".
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sqlite3
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fraud_copilot.agent import run_alert  # noqa: E402
from fraud_copilot.config import load_config, resolve  # noqa: E402
from fraud_copilot.monitor import check, window_metrics  # noqa: E402
from fraud_copilot.tools import AuditLog  # noqa: E402
from fraud_copilot.review import REVIEW_LOG  # noqa: E402
from fraud_copilot.versions import get_active  # noqa: E402

LOGS = ROOT / "logs"
REPORTS = ROOT / "reports"


def run_window(db, cfg, split, n, version, audit):
    con = sqlite3.connect(db)
    ids = [r[0] for r in con.execute(
        "SELECT alert_id FROM alerts WHERE split=? ORDER BY alert_id LIMIT ?", (split, n))]
    con.close()
    decisions = []
    for aid in ids:
        r = run_alert(aid, db, cfg, version=version, mode="template", audit=audit)
        decisions.append({"alert_id": aid, "recommendation": r["recommendation"], "status": r["status"],
                          "signals": r.get("signals"), "elapsed_ms": r["elapsed_ms"]})
    return decisions


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--baseline", action="store_true", help="measure signal rates on dev and save them")
    ap.add_argument("--split", default="test")
    ap.add_argument("--n", type=int, default=200)
    args = ap.parse_args(argv)
    cfg = load_config()
    db = resolve(cfg["data"]["db_path"])
    version = get_active(cfg)
    REPORTS.mkdir(exist_ok=True)
    LOGS.mkdir(exist_ok=True)

    if args.baseline:
        decisions = run_window(db, cfg, "dev", 10**9, version, AuditLog(path=None))
        m = window_metrics(decisions, [])
        out = {"split": "dev", "version": version, "window_size": m["window_size"],
               "signal_rates": m["signal_rates"], "escalation_share": m["escalation_share"],
               "fallback_rate": m["fallback_rate"]}
        (REPORTS / "monitor_baseline.json").write_text(json.dumps(out, indent=2))
        print(json.dumps(out, indent=2))
        return 0

    baseline_path = REPORTS / "monitor_baseline.json"
    baseline = json.loads(baseline_path.read_text())["signal_rates"] if baseline_path.exists() else None
    audit = AuditLog(path=LOGS / "tool_calls.jsonl")
    decisions = run_window(db, cfg, args.split, args.n, version, audit)
    with open(LOGS / "decisions.jsonl", "a", encoding="utf-8") as fh:
        for d in decisions:
            fh.write(json.dumps({**d, "version": version, "split": args.split}, default=str) + "\n")
    reviews = []
    if REVIEW_LOG.exists():
        reviews = [json.loads(l) for l in REVIEW_LOG.read_text().splitlines() if l.strip()]
        reviews = [r for r in reviews if r.get("version") == version]
    metrics = window_metrics(decisions, audit.entries, reviews)
    verdicts = check(metrics, cfg, baseline)
    out = {"version": version, "split": args.split, "metrics": metrics, "checks": verdicts,
           "baseline_present": baseline is not None}
    (REPORTS / "monitor.json").write_text(json.dumps(out, indent=2, default=str))
    alerts = [k for k, v in verdicts.items() if v == "ALERT" or (isinstance(v, dict) and v.get("status") == "ALERT")]
    print(json.dumps(out["checks"], indent=2, default=str))
    print("ALERTS:", alerts or "none")
    return 0


if __name__ == "__main__":
    sys.exit(main())
