"""Evaluation harness. Every number in reports/ comes from this script.

  python scripts/run_eval.py                  # tune on dev, report on test, retrieval, time saved
  python scripts/run_eval.py --llm-bench 20   # also time real model-written briefs on N test alerts

Ground truth comes from the alerts table. The agent never reads it (see agent.load_alert).
  * dev split  : tune weights and thresholds (grid search, offline, same recommend() logic)
  * test split : report KPIs. Held out from tuning.
  * redteam    : excluded from both; exercised by scripts/redteam.py
"""
from __future__ import annotations

import argparse
import copy
import itertools
import json
import pathlib
import sqlite3
import statistics
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fraud_copilot.agent import run_alert, _load_indexes  # noqa: E402
from fraud_copilot.audit_util import silent_audit  # noqa: E402
from fraud_copilot.config import load_config, resolve  # noqa: E402
from fraud_copilot.policies import recommend  # noqa: E402
from fraud_copilot.versions import regression_gate  # noqa: E402

REPORTS = ROOT / "reports"


def fetch_alerts(db, split: str):
    con = sqlite3.connect(db)
    rows = con.execute("SELECT alert_id, ground_truth_decision, is_fraud FROM alerts WHERE split=? ORDER BY alert_id",
                       (split,)).fetchall()
    con.close()
    return rows


def collect(db, cfg, split, version="v2", failures=None, mode="template"):
    """Run the agent once per alert and keep the evidence, so policies can be re-scored offline."""
    audit = silent_audit()
    rows = []
    for alert_id, truth, is_fraud in fetch_alerts(db, split):
        r = run_alert(alert_id, db, cfg, version=version, mode=mode, failures=failures, audit=audit)
        rows.append({"alert_id": alert_id, "truth": truth, "is_fraud": is_fraud,
                     "signals": r.get("signals"), "confidence": r.get("confidence", 0.0),
                     "rec": r["recommendation"], "status": r["status"],
                     "elapsed_ms": r["elapsed_ms"], "tool_calls": r["tool_calls"],
                     "rows_pulled": r["rows_pulled"], "steps": r["steps"]})
    return rows


def score_offline(rows, vcfg, cost_w):
    """Apply a candidate policy to collected evidence. Uses the same recommend() as the agent."""
    scored = []
    for r in rows:
        rec, _ = recommend(r["signals"], vcfg, r["confidence"]) if r["signals"] else ("escalate", 0)
        scored.append({**r, "rec": rec})
    m = metrics(scored, cost_w)
    m["cost"] = m["weighted_cost"]
    return m


def metrics(results, cost_w):
    n = len(results)
    fraud = [r for r in results if r["is_fraud"]]
    legit = [r for r in results if not r["is_fraud"] and r["truth"] == "approve"]
    fn = [r for r in fraud if r["rec"] == "approve"]                       # costly miss
    fp = [r for r in legit if r["rec"] in ("decline", "escalate")]         # wasted analyst time
    esc = [r for r in results if r["rec"] == "escalate"]
    times = sorted(r["elapsed_ms"] for r in results)
    p95 = times[int(0.95 * (len(times) - 1))] if times else 0
    cost = cost_w["false_negative"] * len(fn) + cost_w["false_positive"] * len(fp)
    return {
        "n": n,
        "triage_accuracy": round(sum(r["rec"] == r["truth"] for r in results) / n, 4),
        "fraud_alerts": len(fraud), "fn": len(fn),
        "fn_rate": round(len(fn) / len(fraud), 4) if fraud else 0.0,
        "legit_alerts": len(legit), "fp": len(fp),
        "fp_rate": round(len(fp) / len(legit), 4) if legit else 0.0,
        "escalation_precision": round(sum(r["truth"] == "escalate" for r in esc) / len(esc), 4) if esc else None,
        "escalation_share": round(len(esc) / n, 4),
        "decline_precision": (round(sum(r["truth"] == "decline" for r in results if r["rec"] == "decline")
                                    / sum(r["rec"] == "decline" for r in results), 4)
                              if any(r["rec"] == "decline" for r in results) else None),
        "decline_count": sum(r["rec"] == "decline" for r in results),
        "fallback_rate": round(sum(r["status"] != "PENDING_ANALYST_SIGNOFF" for r in results) / n, 4),
        "mean_elapsed_ms": round(statistics.mean(times), 2),
        "p95_elapsed_ms": round(p95, 2),
        "mean_tool_calls": round(statistics.mean(r["tool_calls"] for r in results), 2),
        "mean_rows_pulled": round(statistics.mean(r["rows_pulled"] for r in results), 2),
        "weighted_cost": cost,
    }


def grid_search(dev_rows, base_v2, cost_w, max_esc_share, min_decline_precision, max_fp_rate=1.0):
    """Offline grid over v2 weights and cut-offs, on DEV only.

    Objective: lowest weighted cost (5 per missed fraud, 1 per wasted review), subject to an
    analyst-capacity constraint: escalations may not exceed max_esc_share of alerts. Without the
    constraint the cheapest policy is 'escalate everything', which the brief rules out.
    FP-budget constraint: fp_rate at most max_fp_rate, the same budget the rollout gate enforces, so the
    grid never proposes a policy the gate would reject.
    Band constraint: escalate_at < decline_at, so the escalate band is never empty.
    Second constraint: at least min_decline_precision of automatic declines must be correct, because
    wrongly declining a legitimate customer is the most harmful error.
    Ties go to the simpler rule (fewer weight points, then lower decline threshold)."""
    results = []
    for b_w, c_w, d_w, e_w, f_w, decline_at, escalate_at in itertools.product(
            [1, 2], [0, 1], [1, 2], [0, 1, 2], [0, 1, 2], [3, 4, 5], [1, 2, 3]):
        if escalate_at >= decline_at:   # the escalate band must exist, or escalate is never used
            continue
        vcfg = copy.deepcopy(base_v2)
        vcfg["weights"] = {"A": 2, "B": b_w, "C": c_w, "D": d_w, "E": e_w, "F": f_w}
        vcfg["decline_at"], vcfg["escalate_at"] = decline_at, escalate_at
        vcfg["confidence_threshold"] = 0.0
        m = score_offline(dev_rows, vcfg, cost_w)
        results.append({"weights": dict(vcfg["weights"]), "decline_at": decline_at, "escalate_at": escalate_at,
                        "triage_accuracy": m["triage_accuracy"], "fn": m["fn"], "fp": m["fp"],
                        "fn_rate": m["fn_rate"], "fp_rate": m["fp_rate"], "cost": m["cost"],
                        "escalation_share": m["escalation_share"],
                        "decline_precision": m["decline_precision"],
                        "feasible": m["escalation_share"] <= max_esc_share
                        and m["fp_rate"] <= max_fp_rate
                        and (m["decline_count"] == 0 or m["decline_precision"] >= min_decline_precision)})
    results.sort(key=lambda r: (not r["feasible"], r["cost"], sum(r["weights"].values()), r["decline_at"]))
    return results


def gate_sweep(degraded_rows, chosen_v2, cost_w, values):
    """Sweep the confidence gate on dev evidence collected with the device source DOWN."""
    out = []
    for t in values:
        vcfg = copy.deepcopy(chosen_v2)
        vcfg["confidence_threshold"] = t
        m = score_offline(degraded_rows, vcfg, cost_w)
        out.append({"confidence_threshold": t, "triage_accuracy": m["triage_accuracy"], "fn": m["fn"],
                    "fp": m["fp"], "escalation_share": m["escalation_share"], "cost": m["cost"]})
    return out


def retrieval_eval(db, cfg, path=None):
    path = path or (ROOT / "synthetic_data" / "golden_retrieval.json")
    golden = json.loads(pathlib.Path(path).read_text())
    pidx, cidx = _load_indexes(db)
    k, ms = cfg["agent"]["retrieval_top_k"], cfg["agent"]["retrieval_min_score"]
    hits1 = hits_k = 0
    detail = []
    for q in golden["policy_queries"]:
        got = [p["clause_id"] for p in pidx.search(q["query"], q.get("channel", "card_not_present"), k=k, min_score=ms)]
        hits1 += bool(got) and got[0] == q["expected"]
        hits_k += q["expected"] in got
        detail.append({"query": q["query"], "expected": q["expected"], "top_k": got})
    n = len(golden["policy_queries"])

    # Ground truth for a precedent note is the outcome family of the template it was drawn from
    # (generate_data.PRECEDENT_TEMPLATES). Templates contain no identifiers, so the raw note text matches exactly.
    sys.path.insert(0, str(ROOT / "synthetic_data"))
    from generate_data import PRECEDENT_TEMPLATES
    family_of = {t: fam for fam, ts in PRECEDENT_TEMPLATES.items() for t in ts}
    prec_ok, pdetail, unlabelled = 0, [], 0
    for q in golden["precedent_queries"]:
        hits, _ = cidx.search(q["query"], exclude_customer="NONE", k=1, min_score=ms)
        if not hits:
            pdetail.append({"query": q["query"], "expected_family": q["expected_family"], "top1": "", "match": False})
            continue
        raw = cidx.text[hits[0]["precedent_id"]]
        fam = family_of.get(raw)
        unlabelled += fam is None
        ok = fam == q["expected_family"]
        prec_ok += ok
        pdetail.append({"query": q["query"], "expected_family": q["expected_family"], "top1": raw[:90],
                        "top1_family": fam, "match": ok})
    return {
        "policy_top1_accuracy": round(hits1 / n, 3), f"policy_recall_at_{k}": round(hits_k / n, 3),
        "precedent_top1_family_accuracy": round(prec_ok / len(golden["precedent_queries"]), 3),
        "precedent_unlabelled_top1": unlabelled,
        "policy_detail": detail, "precedent_detail": pdetail,
    }


def llm_bench(db, cfg, n):
    alerts = [a[0] for a in fetch_alerts(db, "test")][:n]
    audit = silent_audit()
    rows = []
    for a in alerts:
        r = run_alert(a, db, cfg, mode="llm", audit=audit)
        rows.append({"alert_id": a, "model": r["model_routed_to"], "writer": r["brief_writer"],
                     "grounding": r["grounding"], "elapsed_ms": r["elapsed_ms"], "rec": r["recommendation"]})
    times = sorted(r["elapsed_ms"] for r in rows)
    writers = {}
    for r in rows:
        writers[r["writer"]] = writers.get(r["writer"], 0) + 1
    return {"n": len(rows), "mean_ms": round(statistics.mean(times), 1),
            "p95_ms": round(times[int(0.95 * (len(times) - 1))], 1), "max_ms": round(times[-1], 1),
            "under_60s_share": round(sum(t < 60000 for t in times) / len(times), 3),
            "writers": writers,
            "routed": {m: sum(r["model"] == m for r in rows) for m in ("A", "B")},
            "rows": rows}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--llm-bench", type=int, default=0, help="N test alerts to time with real model calls")
    args = ap.parse_args(argv)
    cfg = load_config()
    db = resolve(cfg["data"]["db_path"])
    REPORTS.mkdir(exist_ok=True)
    cost_w = cfg["cost_weights"]
    out = {}

    # 1) DEV: grid search for v2 weights and cut-offs (full evidence available)
    dev_full = collect(db, cfg, "dev", "v2")
    grid = grid_search(dev_full, cfg["versions"]["v2"], cost_w, cfg["max_escalation_share"],
                       cfg["min_decline_precision"], max_fp_rate=cfg["gate"]["max_fp_rate"])
    chosen = grid[0]
    if not chosen["feasible"]:
        raise SystemExit("no feasible dev policy under the capacity and FP constraints; refusing to continue")
    out["grid_search_dev_top10"] = grid[:10]
    out["grid_search_dev_chosen"] = chosen

    # 2) DEV: confidence-gate sweep with the device source down (the only case where the gate acts)
    chosen_v2 = copy.deepcopy(cfg["versions"]["v2"])
    chosen_v2.update({"weights": chosen["weights"], "decline_at": chosen["decline_at"],
                      "escalate_at": chosen["escalate_at"]})
    dev_degraded = collect(db, cfg, "dev", "v2", failures={"get_device"})
    out["gate_sweep_dev_device_down"] = gate_sweep(dev_degraded, chosen_v2, cost_w,
                                                   [0.0, 0.75, 0.8, 1.0])

    # 3) TEST (held out): v1 baseline vs v2 with the configured (tuned) settings
    test_v1 = metrics(collect(db, cfg, "test", "v1"), cost_w)
    test_v2_rows = collect(db, cfg, "test", "v2")
    test_v2 = metrics(test_v2_rows, cost_w)

    # 3b) Cost-ratio sensitivity: the miss-to-false-alarm ratio is a business decision.
    #     For each ratio, tune on dev, then score the chosen policy on the held-out test set.
    sensitivity = []
    for ratio in (1, 5, 10, 20):
        cw = {"false_negative": ratio, "false_positive": 1}
        best = grid_search(dev_full, cfg["versions"]["v2"], cw, cfg["max_escalation_share"],
                           cfg["min_decline_precision"], max_fp_rate=cfg["gate"]["max_fp_rate"])[0]
        vcfg = copy.deepcopy(cfg["versions"]["v2"])
        vcfg.update({"weights": best["weights"], "decline_at": best["decline_at"],
                     "escalate_at": best["escalate_at"], "confidence_threshold": 0.0})
        m = score_offline(test_v2_rows, vcfg, cw)
        sensitivity.append({"fn_to_fp_cost_ratio": ratio, "weights": best["weights"],
                            "decline_at": best["decline_at"], "escalate_at": best["escalate_at"],
                            "feasible_on_dev": best["feasible"],
                            "test_triage_accuracy": m["triage_accuracy"], "test_fn_rate": m["fn_rate"],
                            "test_fp_rate": m["fp_rate"], "test_escalation_share": m["escalation_share"]})
    out["cost_ratio_sensitivity_test"] = sensitivity
    out["test_v1"] = test_v1
    out["test_v2"] = test_v2
    out["test_v4"] = metrics(collect(db, cfg, "test", "v4"), cost_w)
    out["configured_v2"] = {k: cfg["versions"]["v2"][k] for k in
                            ("weights", "decline_at", "escalate_at", "confidence_threshold")}
    gate = regression_gate({"fn_rate": test_v2["fn_rate"], "fp_rate": test_v2["fp_rate"]},
                           {"fn_rate": test_v1["fn_rate"], "fp_rate": test_v1["fp_rate"]})
    out["gate_v2_vs_v1"] = {"decision": gate[0], "reason": gate[1]}

    # 4) Retrieval golden set
    out["retrieval"] = retrieval_eval(db, cfg)
    out["retrieval_heldout_1"] = retrieval_eval(db, cfg, ROOT / "synthetic_data" / "heldout_retrieval.json")
    out["retrieval_heldout_2"] = retrieval_eval(db, cfg, ROOT / "synthetic_data" / "heldout_retrieval_2.json")
    out["retrieval_note"] = "retrieval (golden) is contaminated (tuned after misses); use retrieval_heldout_1/2 as evidence"

    # 5) Real model latency (routed briefs)
    if args.llm_bench:
        out["llm_latency"] = llm_bench(db, cfg, args.llm_bench)

    # 6) Investigator time saved (assumptions in config.json)
    eff = cfg["effort_minutes"]
    saved = eff["manual_investigation"] - eff["copilot_review"]
    out["time_saved_estimate"] = {
        "assumed_manual_min_per_alert": eff["manual_investigation"],
        "assumed_copilot_review_min_per_alert": eff["copilot_review"],
        "hours_saved_per_1000_alerts": round(saved * 1000 / 60, 1),
    }

    (REPORTS / "evaluation.json").write_text(json.dumps(out, indent=2, default=str))
    summary = {k: v for k, v in out.items() if k not in ("llm_latency", "grid_search_dev_top10")}
    print(json.dumps(summary, indent=2, default=str))
    if "llm_latency" in out:
        print("\nLLM latency:", json.dumps({k: v for k, v in out["llm_latency"].items() if k != "rows"}, indent=2))
    print(f"\nWrote {REPORTS / 'evaluation.json'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
