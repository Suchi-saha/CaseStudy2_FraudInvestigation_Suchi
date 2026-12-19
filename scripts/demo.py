"""Live demonstration of versioning, rollback, fallback and model routing (brief Section 6).

Run it:  python scripts/demo.py
Every scenario injects a real failure through the same code path a production outage would use.
Output: reports/demo_evidence.md and reports/demo_evidence.json

Scenarios:
  1. Versions      v2 vs v4 on the same alerts: which recommendations change
  2. Rollback      promote v4, then roll back to v2 live; the recommendations change back
  3. Fallback      model down / device down / merchant timed out / retriever down / step limit
  4. Model router  routing decisions across test alerts, with live calls for each model
"""
from __future__ import annotations

import copy
import json
import pathlib
import sqlite3
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fraud_copilot.agent import run_alert  # noqa: E402
from fraud_copilot.audit_util import silent_audit  # noqa: E402
from fraud_copilot.config import load_config, resolve  # noqa: E402
from fraud_copilot.versions import get_active, set_active  # noqa: E402

REPORTS = ROOT / "reports"
EVID: dict = {}
MD: list[str] = []


def say(line=""):
    print(line)
    MD.append(line)


def test_alerts(db, n=None, where="1=1"):
    con = sqlite3.connect(db)
    rows = [r[0] for r in con.execute(f"SELECT alert_id FROM alerts WHERE split='test' AND {where} ORDER BY alert_id")]
    con.close()
    return rows[:n] if n else rows


def short(r):
    return {k: r.get(k) for k in ("alert_id", "recommendation", "status", "brief_writer", "model_routed_to",
                                  "steps", "tool_calls", "confidence")}


def scenario_versions(db, cfg, sample):
    say("## 1. Versions: v2 vs v4 on the same alerts\n")
    say("v2: merchant, amount, channel, device. v4: adds night-time and new-merchant signals.\n")
    changed = []
    for a in sample:
        r2 = run_alert(a, db, cfg, version="v2", mode="template", audit=silent_audit())
        r4 = run_alert(a, db, cfg, version="v4", mode="template", audit=silent_audit())
        if r2["recommendation"] != r4["recommendation"]:
            changed.append({"alert_id": a, "v2": r2["recommendation"], "v4": r4["recommendation"]})
    say(f"Alerts sampled: {len(sample)}. Recommendation differs between v2 and v4 on {len(changed)}.")
    for c in changed[:6]:
        say(f"- {c['alert_id']}: v2 -> **{c['v2']}**, v4 -> **{c['v4']}**")
    say()
    EVID["versions"] = {"sampled": len(sample), "changed": len(changed), "examples": changed[:6]}


def scenario_rollback(db, cfg, sample):
    say("## 2. Live rollback: v4 -> v2\n")
    original = get_active(cfg)
    before = {}
    set_active("v4", cfg, "demo: promote v4")
    for a in sample:
        before[a] = run_alert(a, db, cfg, mode="template", audit=silent_audit())["recommendation"]
    say(f"Active version: **{get_active(cfg)}**")
    entry = set_active("v2", cfg, "demo: rollback v4 -> v2 (operator-triggered)")
    say(f"Rollback logged: `{entry['from']} -> {entry['to']}` ({entry['reason']})")
    after = {}
    for a in sample:
        after[a] = run_alert(a, db, cfg, mode="template", audit=silent_audit())["recommendation"]
    flips = [{"alert_id": a, "before_v4": before[a], "after_v2": after[a]} for a in sample if before[a] != after[a]]
    say(f"Active version now: **{get_active(cfg)}**. Recommendations that changed: **{len(flips)}** of {len(sample)}.")
    for f in flips[:6]:
        say(f"- {f['alert_id']}: {f['before_v4']} -> {f['after_v2']}")
    set_active(original, cfg, f"demo: restore active version {original}")
    say(f"\nRestored active version to {original}.\n")
    EVID["rollback"] = {"sampled": len(sample), "changed_on_rollback": len(flips), "examples": flips[:6],
                        "history_file": "state/version_history.jsonl"}


def scenario_fallback(db, cfg):
    say("## 3. Fallback paths (failures injected, not described)\n")
    alert = test_alerts(db, where="1=1")[0]
    baseline = run_alert(alert, db, cfg, version="v4", mode="template", audit=silent_audit())
    rows = []

    def case(name, failures, mode="llm", cfg_override=None):
        c = cfg_override or cfg
        t0 = time.perf_counter()
        r = run_alert(alert, db, c, version="v4", mode=mode, failures=failures, audit=silent_audit())
        wall = round(time.perf_counter() - t0, 2)
        rows.append({"scenario": name, "injected": sorted(failures) if failures else "none",
                     **short(r), "wall_s": wall, "reasons": r["reasons"][:2]})

    case("baseline, all healthy", set())
    case("both models down", {"llm:A", "llm:B"})
    case("routed model down (A)", {"llm:A"})
    case("device lookup down (optional source)", {"get_device"})
    case("merchant lookup hangs (timeout + retries)", {"slow:get_merchant"})
    case("policy retriever down", {"retrieval"})
    tight = copy.deepcopy(cfg)
    tight["agent"]["max_steps"] = 2
    case("step budget of 2 exhausted", set(), mode="template", cfg_override=tight)

    say(f"Alert used: {alert} (v4). Recommendation must stay the same unless the scenario removes evidence.\n")
    say("| Scenario | Injected | Recommendation | Status | Brief writer | Wall time (s) |")
    say("|---|---|---|---|---|---|")
    for r in rows:
        say(f"| {r['scenario']} | {r['injected']} | {r['recommendation']} | {r['status']} | "
            f"{r['brief_writer']} | {r['wall_s']} |")
    say()
    for r in rows:
        say(f"- **{r['scenario']}**: " + "; ".join(str(x) for x in r["reasons"]))
    say()
    EVID["fallback"] = {"alert": alert, "baseline": short(baseline), "scenarios": rows}


def scenario_router(db, cfg):
    say("## 4. Model router simulation\n")
    say("Policy: merchant risk >= 0.80 or amount >= 1000 USD -> Model B (stronger). Otherwise Model A.\n")
    alerts = test_alerts(db)
    routed = {"A": 0, "B": 0}
    reasons = {}
    for a in alerts:
        r = run_alert(a, db, cfg, mode="template", audit=silent_audit())
        k = r["model_routed_to"]
        routed[k] += 1
        reasons[r["route_reason"].split(" ")[0] + " " + r["route_reason"].split(" ")[1]] = \
            reasons.get(r["route_reason"].split(" ")[0] + " " + r["route_reason"].split(" ")[1], 0) + 1
    say(f"Across {len(alerts)} test alerts: Model A = **{routed['A']}**, Model B = **{routed['B']}**.\n")
    say("Live calls (one per routed model, plus one forced failover):\n")
    live = []
    for a in alerts[:3]:
        r = run_alert(a, db, cfg, mode="llm", audit=silent_audit())
        live.append({"alert_id": a, "routed_to": r["model_routed_to"], "writer": r["brief_writer"],
                     "route_reason": r["route_reason"], "grounding": r["grounding"]})
    b_alert = next((a for a in alerts if run_alert(a, db, cfg, mode="template",
                                                  audit=silent_audit())["model_routed_to"] == "B"), None)
    if b_alert:
        r = run_alert(b_alert, db, cfg, mode="llm", failures={"llm:B"}, audit=silent_audit())
        live.append({"alert_id": b_alert, "routed_to": "B (forced down)", "writer": r["brief_writer"],
                     "route_reason": r["route_reason"], "grounding": r["grounding"]})
    for l in live:
        say(f"- {l['alert_id']}: routed to **{l['routed_to']}**, brief written by `{l['writer']}`, "
            f"grounding {l['grounding']} ({l['route_reason']})")
    say()
    EVID["router"] = {"test_alerts": len(alerts), "routed": routed, "live": live}


def main():
    cfg = load_config()
    db = resolve(cfg["data"]["db_path"])
    REPORTS.mkdir(exist_ok=True)
    sample = test_alerts(db, n=200)
    say("# Demo evidence: Case Study 2\n")
    scenario_versions(db, cfg, sample)
    scenario_rollback(db, cfg, sample)
    scenario_fallback(db, cfg)
    scenario_router(db, cfg)
    (REPORTS / "demo_evidence.md").write_text("\n".join(MD) + "\n")
    (REPORTS / "demo_evidence.json").write_text(json.dumps(EVID, indent=2, default=str))
    print(f"\nWrote {REPORTS / 'demo_evidence.md'} and demo_evidence.json")


if __name__ == "__main__":
    main()
