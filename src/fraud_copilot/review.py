"""Human review loop (diagram layer 4: Review -> Rejection loop, max 3 cycles -> Manual authoring).

Each alert goes through at most max_review_cycles rounds:
  1. The agent produces a brief and recommendation.
  2. The analyst either accepts, rejects with a comment, or overrides the recommendation.
  3. A rejection sends the comment back as wording guidance and the agent writes again (cycle + 1).
  4. An override ends the loop with the analyst's decision.
  5. If cycles run out, the alert goes to a senior analyst (ESCALATED_TO_SENIOR).

Every round is appended to state/reviews.jsonl. Overrides are the feedback signal for the learning loop
(scripts/learn_loop.py). A reviewer can change the decision, but the agent cannot.

Reviewer = any callable taking the agent output and returning
    {"action": "accept" | "reject" | "override", "comment": str, "decision": "approve"|"decline"|"escalate"|None}
A simulated analyst (simulated_analyst) is provided for the demo and tests. It is NOT a real reviewer.
"""
from __future__ import annotations

import datetime as dt
import json
import random
from typing import Callable

from .agent import run_alert
from .config import resolve
from .tools import AuditLog

REVIEW_LOG = resolve("state/reviews.jsonl")
ACTIONS = {"accept", "reject", "override"}
DECISIONS = {"approve", "decline", "escalate"}


def _record(entry: dict, log_path) -> None:
    entry["ts"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, default=str) + "\n")


def review_loop(alert_id: str, db_path, cfg: dict, reviewer: Callable[[dict], dict],
                version: str | None = None, mode: str = "llm", audit: AuditLog | None = None,
                log_path=REVIEW_LOG, source: str = "human") -> dict:
    """source: 'human' for real analyst reviews, 'simulated' for the simulated analyst. The learning loop
    only acts on human reviews unless it is run with --allow-simulated."""
    max_cycles = cfg["loops"]["max_review_cycles"]
    feedback = None
    history = []
    final, status = None, None
    for cycle in range(1, max_cycles + 1):
        out = run_alert(alert_id, db_path, cfg, version=version, mode=mode, audit=audit,
                        analyst_feedback=feedback)
        verdict = reviewer(out)
        action = verdict.get("action")
        if action not in ACTIONS:
            raise ValueError(f"reviewer returned unknown action {action!r}")
        if action == "override" and verdict.get("decision") not in DECISIONS:
            raise ValueError("override needs a decision: approve, decline or escalate")
        rec = {"source": source, "alert_id": alert_id, "version": out["version"], "cycle": cycle,
               "system_recommendation": out["recommendation"], "brief_writer": out["brief_writer"],
               "action": action, "comment": verdict.get("comment", ""), "decision": verdict.get("decision")}
        _record(dict(rec), log_path)
        history.append(rec)
        if action == "accept":
            final, status = out["recommendation"], "ACCEPTED"
            break
        if action == "override":
            final, status = verdict["decision"], "OVERRIDDEN_BY_ANALYST"
            break
        feedback = verdict.get("comment") or "please cite the signals that fired"   # rejection -> rewrite
    else:
        final, status = "escalate", "ESCALATED_TO_SENIOR"
        _record({"source": source, "alert_id": alert_id, "version": out["version"], "cycle": max_cycles + 1,
                 "action": "escalate_cycles_exhausted", "system_recommendation": out["recommendation"],
                 "brief_writer": out["brief_writer"], "comment": "", "decision": "escalate"}, log_path)
    return {"alert_id": alert_id, "final_decision": final, "status": status,
            "cycles_used": len(history), "history": history, "last_brief": out.get("brief_text", "")}


def simulated_analyst(truth: str, error_rate: float, rng: random.Random) -> Callable[[dict], dict]:
    """SIMULATION ONLY. Knows the ground-truth label and gets it wrong with probability error_rate.

    Rules: a brief that is not model-written or cites nothing is rejected once (wording), then accepted.
    A recommendation that differs from what this analyst believes is overridden.
    """
    state = {"rejected_once": False}   # one instance per alert, so the single rejection is per alert

    def reviewer(out: dict) -> dict:
        believed = truth
        if rng.random() < error_rate:
            believed = rng.choice(sorted(d for d in DECISIONS if d != truth))   # sorted: set order varies by hash seed
        thin = out.get("brief_writer") not in ("model_A", "model_B") or not out.get("cited_ids")
        if thin and not state["rejected_once"]:
            state["rejected_once"] = True
            return {"action": "reject", "comment": "brief should cite the policy clause behind each signal"}
        if out["recommendation"] != believed:
            return {"action": "override", "decision": believed, "comment": "recommendation disagrees with my review"}
        return {"action": "accept", "comment": ""}
    return reviewer
