"""Promote a candidate version, let the regression gate decide, and roll back automatically if it fails.

  python scripts/rollout_gate.py            # candidate = v3 (deliberately regressive)
  python scripts/rollout_gate.py v2         # candidate = any version in config.json
  python scripts/rollout_gate.py v4 --dry-run --against v2
      # decision only: compares candidate with the given baseline on dev, changes NO state

The gate decides on DEV, so the test set stays held out. Test metrics are recorded for reference only.
Writes reports/rollout_gate.json. The change is recorded in state/version_history.jsonl.
"""
from __future__ import annotations

import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from fraud_copilot.config import load_config, resolve  # noqa: E402
from fraud_copilot.versions import get_active, regression_gate, set_active  # noqa: E402
from run_eval import collect, metrics  # noqa: E402


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("candidate", nargs="?", default="v3")
    ap.add_argument("--against", help="baseline version (default: the active version)")
    ap.add_argument("--dry-run", action="store_true", help="decide only; do not promote, roll back or change state")
    args = ap.parse_args(argv)
    candidate = args.candidate
    cfg = load_config()
    db = resolve(cfg["data"]["db_path"])
    baseline = args.against or get_active(cfg)
    if candidate == baseline:
        print(f"{candidate} is the baseline; nothing to gate")
        return 0
    if args.dry_run:
        return _dry_run(cfg, db, candidate, baseline)

    dev_base = metrics(collect(db, cfg, "dev", baseline), cfg["cost_weights"])
    dev_cand = metrics(collect(db, cfg, "dev", candidate), cfg["cost_weights"])
    decision, reason = regression_gate(
        {"fn_rate": dev_cand["fn_rate"], "fp_rate": dev_cand["fp_rate"]},
        {"fn_rate": dev_base["fn_rate"], "fp_rate": dev_base["fp_rate"]},
        max_fp_rate=cfg["gate"]["max_fp_rate"])

    set_active(candidate, cfg, f"promote {candidate} pending gate")
    print(f"Promoted {candidate} (was {baseline}). Gate on dev: {decision.upper()} - {reason}")
    if decision == "rollback":
        set_active(baseline, cfg, f"auto-rollback {candidate} -> {baseline}: {reason}")
        print(f"Automatic rollback: active version is {get_active(cfg)}")

    test_base = metrics(collect(db, cfg, "test", baseline), cfg["cost_weights"])
    test_cand = metrics(collect(db, cfg, "test", candidate), cfg["cost_weights"])
    out = {"baseline": baseline, "candidate": candidate, "gate_decision": decision, "gate_reason": reason,
           "active_after": get_active(cfg),
           "dev": {"baseline": dev_base, "candidate": dev_cand},
           "test_reference_only": {"baseline": test_base, "candidate": test_cand}}
    report = ROOT / "reports" / "rollout_gate.json"
    report.parent.mkdir(exist_ok=True)
    report.write_text(json.dumps(out, indent=2, default=str))
    keys = ("triage_accuracy", "fn_rate", "fp_rate", "escalation_share")
    for k in keys:
        print(f"  {k:16} dev baseline {dev_base[k]:<8} candidate {dev_cand[k]}")
    print(f"Wrote {report}")
    return 0


def _dry_run(cfg, db, candidate, baseline):
    """Same decision as the live gate, computed on dev. No promotion, no rollback, no version_history entry."""
    dev_base = metrics(collect(db, cfg, "dev", baseline), cfg["cost_weights"])
    dev_cand = metrics(collect(db, cfg, "dev", candidate), cfg["cost_weights"])
    decision, reason = regression_gate(
        {"fn_rate": dev_cand["fn_rate"], "fp_rate": dev_cand["fp_rate"]},
        {"fn_rate": dev_base["fn_rate"], "fp_rate": dev_base["fp_rate"]},
        max_fp_rate=cfg["gate"]["max_fp_rate"])
    out = {"mode": "dry_run", "baseline": baseline, "candidate": candidate,
           "gate_decision": decision, "gate_reason": reason, "active_after": get_active(cfg),
           "dev": {"baseline": dev_base, "candidate": dev_cand}}
    report = ROOT / "reports" / f"rollout_gate_dry_{candidate}_vs_{baseline}.json"
    report.parent.mkdir(exist_ok=True)
    report.write_text(json.dumps(out, indent=2, default=str))
    print(f"DRY RUN {candidate} vs {baseline} on dev: {decision.upper()} - {reason}. Active unchanged: {get_active(cfg)}")
    print(f"Wrote {report}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
