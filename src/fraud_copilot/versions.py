"""Version registry for the agent's policy and tool-orchestration logic.

The active version lives in state/active_version.json (falls back to config.json).
Every change is appended to state/version_history.jsonl, so a rollback is auditable.
"""
from __future__ import annotations

import datetime as dt
import json

from .config import resolve

STATE = resolve("state/active_version.json")
HISTORY = resolve("state/version_history.jsonl")


def get_active(cfg: dict) -> str:
    if STATE.exists():
        return json.loads(STATE.read_text())["active"]
    return cfg["active_version"]


def set_active(version: str, cfg: dict, reason: str) -> dict:
    if version not in cfg["versions"]:
        raise KeyError(f"unknown version {version}")
    previous = get_active(cfg)
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps({"active": version}, indent=2))
    entry = {"ts": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
             "from": previous, "to": version, "reason": reason}
    HISTORY.parent.mkdir(parents=True, exist_ok=True)
    with open(HISTORY, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry) + "\n")
    return entry


def regression_gate(candidate: dict, baseline: dict, max_fp_rate: float = 0.15) -> tuple[str, str]:
    """Compare two evaluation summaries (dicts with fn_rate and fp_rate), measured on DEV.

    Rule (written down so it can be challenged):
      * rollback if the candidate misses MORE fraud than the baseline (FN rate rises);
      * rollback if the candidate's false-positive rate exceeds the analyst budget max_fp_rate;
      * otherwise promote. A rise in false positives inside the budget is allowed when it buys fewer misses.
    max_fp_rate is an assumption (see config.json "gate"), not a measured value.
    """
    if candidate["fn_rate"] > baseline["fn_rate"]:
        return "rollback", f"FN rate regressed {baseline['fn_rate']:.3f} -> {candidate['fn_rate']:.3f}"
    if candidate["fp_rate"] > max_fp_rate:
        return "rollback", (f"FP rate {candidate['fp_rate']:.3f} exceeds the analyst budget of {max_fp_rate:.2f}")
    return "promote", (f"FN {baseline['fn_rate']:.3f} -> {candidate['fn_rate']:.3f}, "
                       f"FP {baseline['fp_rate']:.3f} -> {candidate['fp_rate']:.3f} within budget")
