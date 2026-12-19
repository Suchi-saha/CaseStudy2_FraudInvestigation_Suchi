"""Evidence for the hyperparameters in config.json (brief Section 3 and Section 10: justified by our own measurements).

  python scripts/hyperparam_evidence.py            # offline: confidence threshold, context budget, tool timeout, step counts
  python scripts/hyperparam_evidence.py --live 15  # adds live model runs: LLM latency, grounding, writing temperature

Offline parts use template mode, so they need no API key. Thresholds are chosen on DEV only; TEST is reported for transparency.
Output: reports/hyperparameter_evidence.json
"""
from __future__ import annotations

import argparse
import copy
import json
import pathlib
import statistics
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from fraud_copilot.agent import run_alert  # noqa: E402
from fraud_copilot.config import load_config, resolve  # noqa: E402
from fraud_copilot.tools import AuditLog  # noqa: E402
from run_eval import collect, fetch_alerts, score_offline  # noqa: E402

OUT = ROOT / "reports" / "hyperparameter_evidence.json"
THRESHOLDS = [0.50, 0.60, 0.65, 0.70, 0.75, 0.80, 0.85, 0.90]
BUDGETS = [2000, 3000, 4000, 6000, 8000]


def pct(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(p / 100 * (len(xs) - 1))))]


def offline(cfg, db):
    v = "v4"
    vcfg = cfg["versions"][v]
    out = {"version": v}

    # 1) confidence threshold. Under normal operation every source answers, so confidence is always 1.0 and the
    #    gate cannot bind. It only binds during a partial outage (device down: confidence 3/4 = 0.75). So the
    #    threshold is chosen on DEV under a device outage, the case it exists for. Normal-path sweep kept for the record.
    dev_rows = collect(db, cfg, "dev", v)
    test_rows = collect(db, cfg, "test", v)
    dev_outage = collect(db, cfg, "dev", v, failures={"get_device"})
    sweep, outage_sweep = [], []
    for th in THRESHOLDS:
        c = copy.deepcopy(vcfg)
        c["confidence_threshold"] = th
        d = score_offline(dev_rows, c, cfg["cost_weights"])
        t = score_offline(test_rows, c, cfg["cost_weights"])
        o = score_offline(dev_outage, c, cfg["cost_weights"])
        sweep.append({"threshold": th,
                      "dev_normal": {"fn_rate": round(d["fn_rate"], 4), "fp_rate": round(d["fp_rate"], 4),
                                     "escalation_share": round(d["escalation_share"], 4)},
                      "test_normal": {"fn_rate": round(t["fn_rate"], 4), "fp_rate": round(t["fp_rate"], 4),
                                      "escalation_share": round(t["escalation_share"], 4)}})
        outage_sweep.append({"threshold": th, "dev_device_outage": {
            "fn_rate": round(o["fn_rate"], 4), "fp_rate": round(o["fp_rate"], 4),
            "escalation_share": round(o["escalation_share"], 4), "cost": o["cost"]}})
    # choose the highest threshold whose outage behaviour stays inside the escalation cap and the false-alarm budget
    ok = [s for s in outage_sweep if s["dev_device_outage"]["escalation_share"] <= cfg["max_escalation_share"]
          and s["dev_device_outage"]["fp_rate"] <= cfg["gate"]["max_fp_rate"]]
    out["confidence_threshold_normal_sweep"] = sweep
    out["confidence_threshold_outage_sweep"] = outage_sweep
    out["confidence_threshold_dev_choice"] = max(s["threshold"] for s in ok) if ok else None
    out["confidence_threshold_configured"] = vcfg["confidence_threshold"]
    out["confidence_normal_path_values"] = sorted({round(r["confidence"], 3) for r in dev_rows})

    # 2) per-alert run on TEST: prompt size, tool calls, tool latency
    audit = AuditLog(path=None)
    prompt_chars, tool_calls, tool_ms, steps_hit = [], [], [], 0
    for alert_id, _, _ in fetch_alerts(db, "test"):
        before = len(audit.entries)
        r = run_alert(alert_id, db, cfg, version=v, mode="template", audit=audit)
        entries = audit.entries[before:]
        prompt_chars.append(r["prompt_chars"])
        tool_calls.append(len(entries))
        tool_ms += [e["latency_ms"] for e in entries if e.get("status") == "ok" and "latency_ms" in e]
        steps_hit += r["status"] == "STEP_LIMIT_ESCALATE"
    out["context_budget"] = {
        "configured_chars": cfg["agent"]["context_budget_chars"],
        "prompt_chars_p50": pct(prompt_chars, 50), "prompt_chars_p95": pct(prompt_chars, 95),
        "prompt_chars_max": max(prompt_chars),
        "share_over_budget": {str(b): round(sum(x > b for x in prompt_chars) / len(prompt_chars), 4)
                              for b in BUDGETS},
        "note": "a prompt over budget has its retrieved policy/precedent text cut; tool outputs and untrusted blocks are kept",
    }
    out["tool_timeout"] = {
        "configured_s": cfg["tools"]["timeout_s"],
        "local_latency_ms_p50": round(pct(tool_ms, 50), 3), "local_latency_ms_p99": round(pct(tool_ms, 99), 3),
        "local_latency_ms_max": round(max(tool_ms), 3), "calls_measured": len(tool_ms),
        "headroom_vs_p99": round(cfg["tools"]["timeout_s"] * 1000 / max(pct(tool_ms, 99), 1e-6), 0),
        "note": "measured on local SQLite. The timeout is set for a remote system, which this project does not have, so it is a design choice, not a measurement of a real system",
    }
    out["max_steps"] = {
        "configured": cfg["agent"]["max_steps"],
        "tool_calls_per_alert_max": max(tool_calls), "tool_calls_per_alert_p95": pct(tool_calls, 95),
        "alerts_hitting_step_limit": steps_hit, "alerts": len(tool_calls),
    }
    return out


def live(cfg, db, n):
    out = {"n_alerts": n}
    alerts = [a[0] for a in fetch_alerts(db, "test")][:n]

    # 3) LLM timeout / latency and grounding, at the configured temperatures
    audit = AuditLog(path=None)
    rows = [run_alert(a, db, cfg, mode="llm", audit=audit) for a in alerts]
    el = [r["elapsed_ms"] for r in rows]
    out["llm_latency_ms"] = {"p50": round(pct(el, 50)), "p95": round(pct(el, 95)), "max": round(max(el)),
                             "mean": round(statistics.mean(el))}
    out["writer_counts"] = {w: sum(r["brief_writer"] == w for r in rows) for w in {r["brief_writer"] for r in rows}}
    out["repair_cycles_mean"] = round(statistics.mean(r["repair_cycles_used"] for r in rows), 3)

    # 4) writing temperature: 0.0 vs the configured 0.3, two repeats each
    temps = {}
    for t in (0.0, 0.3):
        c = copy.deepcopy(cfg)
        c["llm"]["temperature_writing"] = t
        repeats_same, repairs, passes = 0, [], 0
        for a in alerts:
            rep = [run_alert(a, db, c, mode="llm", audit=AuditLog(path=None)) for _ in range(2)]
            repeats_same += rep[0]["brief_text"] == rep[1]["brief_text"]
            for r in rep:
                repairs.append(r["repair_cycles_used"])
                passes += r["grounding"] == "pass"
        temps[str(t)] = {"grounding_pass_rate": round(passes / (2 * len(alerts)), 3),
                         "identical_brief_on_repeat": round(repeats_same / len(alerts), 3),
                         "repair_cycles_mean": round(statistics.mean(repairs), 3)}
    out["temperature"] = temps
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", type=int, default=0, help="N test alerts for live model runs (0 = offline only)")
    args = ap.parse_args(argv)
    cfg = load_config()
    db = resolve(cfg["data"]["db_path"])
    result = offline(cfg, db)
    if args.live:
        result["live"] = live(cfg, db, args.live)
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(result, indent=2, default=str))
    print(f"Wrote {OUT}")
    print(json.dumps({k: v for k, v in result.items() if not k.startswith("confidence_threshold_")}, indent=2, default=str)[:3000])
    return 0


if __name__ == "__main__":
    sys.exit(main())
