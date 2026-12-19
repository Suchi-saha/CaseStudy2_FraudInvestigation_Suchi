"""Learning loop: analyst overrides trigger a re-tune, and a re-tuned policy is promoted only through the gate.

  python scripts/learn_loop.py

Steps (each is logged to reports/learn_loop.json):
  1. Read reviews for the active version from state/reviews.jsonl.
  2. If there are fewer than min_reviews_before_retune final reviews, do nothing (not enough evidence).
  3. If the override rate is below override_rate_trigger, do nothing (healthy).
  4. Otherwise re-tune on DEV with the same grid and constraints. Propose a candidate only if its dev cost
     is strictly lower than the active version's dev cost.
  5. Run the candidate through the rollout gate on dev. Promote if it passes, otherwise keep the active version.

Overrides only trigger the re-tune. They are not used as labels, because they come from a simulated analyst here.
"""
from __future__ import annotations

import copy
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from fraud_copilot.config import load_config, resolve  # noqa: E402
from fraud_copilot.review import REVIEW_LOG  # noqa: E402
from fraud_copilot.versions import get_active, regression_gate, set_active  # noqa: E402
from fraud_copilot.config import CONFIG_PATH  # noqa: E402
from run_eval import collect, grid_search, score_offline  # noqa: E402

REPORT = ROOT / "reports" / "learn_loop.json"


def _final_reviews(version: str, allow_simulated: bool = False) -> list[dict]:
    if not REVIEW_LOG.exists():
        return []
    rows = [json.loads(l) for l in REVIEW_LOG.read_text().splitlines() if l.strip()]
    rows = [r for r in rows if r.get("version") == version]
    if not allow_simulated:
        # only real analyst reviews may drive a re-tune; rows without a source are treated as unverified
        rows = [r for r in rows if r.get("source") == "human"]
    # one final outcome per alert: the last round that is accept, override, or the cycle-exhaustion record
    final = {}
    for r in rows:
        if r.get("action") in ("accept", "override", "escalate_cycles_exhausted"):
            final[r["alert_id"]] = r
    return list(final.values())


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--allow-simulated", action="store_true",
                    help="also count simulated reviews (demonstrates the mechanism only; not evidence)")
    args = ap.parse_args(argv)
    cfg = load_config()
    db = resolve(cfg["data"]["db_path"])
    loops = cfg["loops"]
    active = get_active(cfg)
    reviews = _final_reviews(active, allow_simulated=args.allow_simulated)
    n = len(reviews)
    overrides = sum(r["action"] == "override" for r in reviews)
    rate = overrides / n if n else 0.0
    out = {"active_version": active, "final_reviews": n, "overrides": overrides,
           "override_rate": round(rate, 4), "trigger": loops["override_rate_trigger"],
           "sources_counted": "human+simulated" if args.allow_simulated else "human only"}

    if n < loops["min_reviews_before_retune"]:
        out["action"] = "no_action_insufficient_reviews"
    elif rate < loops["override_rate_trigger"]:
        out["action"] = "no_action_healthy"
    else:
        out["action"] = "retune"
        dev_rows = collect(db, cfg, "dev", active)
        active_cost = score_offline(dev_rows, cfg["versions"][active], cfg["cost_weights"])["cost"]
        best = grid_search(dev_rows, cfg["versions"][active], cfg["cost_weights"], cfg["max_escalation_share"],
                           cfg["min_decline_precision"], max_fp_rate=cfg["gate"]["max_fp_rate"])[0]
        out["active_dev_cost"] = active_cost
        out["best_dev_cost"] = best["cost"]
        if not best["feasible"] or best["cost"] >= active_cost:
            out["action"] = "retune_no_better_policy"
        else:
            name = f"v{max(int(k[1:]) for k in cfg['versions'] if k[1:].isdigit()) + 1}"
            cand = copy.deepcopy(cfg["versions"][active])
            cand.update({"weights": best["weights"], "decline_at": best["decline_at"],
                         "escalate_at": best["escalate_at"],
                         "description": f"Re-tuned by the learning loop from {active} after override rate {rate:.2f}."})
            raw = json.loads(CONFIG_PATH.read_text())
            raw["versions"][name] = cand
            CONFIG_PATH.write_text(json.dumps(raw, indent=2) + "\n")
            cfg = load_config()
            cand_dev = score_offline(dev_rows, cfg["versions"][name], cfg["cost_weights"])
            act_dev = score_offline(dev_rows, cfg["versions"][active], cfg["cost_weights"])
            decision, reason = regression_gate(
                {"fn_rate": cand_dev["fn_rate"], "fp_rate": cand_dev["fp_rate"]},
                {"fn_rate": act_dev["fn_rate"], "fp_rate": act_dev["fp_rate"]},
                max_fp_rate=cfg["gate"]["max_fp_rate"])
            out.update({"candidate": name, "gate": decision, "gate_reason": reason})
            if decision == "promote":
                set_active(name, cfg, f"learning loop promoted {name} (gate: {reason})")
                out["action"] = f"promoted_{name}"
            else:
                out["action"] = f"rejected_{name}"
    out["active_after"] = get_active(load_config())
    REPORT.parent.mkdir(exist_ok=True)
    REPORT.write_text(json.dumps(out, indent=2, default=str))
    print(json.dumps(out, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
