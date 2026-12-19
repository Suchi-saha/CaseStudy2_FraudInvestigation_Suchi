"""Production health checks for the copilot. Works on decisions and tool-call records from a window of alerts.

Checks (thresholds in config.json "monitoring"):
  * window size (below min_window = insufficient, no verdict)
  * escalation share (analyst capacity)
  * fallback rate (FALLBACK_RULES, STEP_LIMIT_ESCALATE)
  * tool error rate (any non-ok tool call: timeout, unavailable, refused)
  * refused calls (in-scope traffic should never be refused)
  * p95 latency
  * signal drift: each signal's firing rate against the baseline measured on dev
  * analyst override rate (only human reviews count)

Each check returns OK, ALERT, or NO_DATA. Nothing here changes a decision. It reports.
"""
from __future__ import annotations

import statistics

SIGNALS = "ABCDEF"
FALLBACK_STATUSES = {"FALLBACK_RULES", "STEP_LIMIT_ESCALATE"}


def _p95(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    idx = max(0, min(len(ordered) - 1, round(0.95 * (len(ordered) - 1))))
    return ordered[idx]


def window_metrics(decisions: list[dict], tool_entries: list[dict], reviews: list[dict] | None = None) -> dict:
    n = len(decisions)
    m = {"window_size": n}
    if n:
        m["escalation_share"] = round(sum(d["recommendation"] == "escalate" for d in decisions) / n, 4)
        m["fallback_rate"] = round(sum(d["status"] in FALLBACK_STATUSES for d in decisions) / n, 4)
        m["signal_rates"] = {k: round(sum(bool((d.get("signals") or {}).get(k)) for d in decisions) / n, 4)
                             for k in SIGNALS}
        m["latency_p95_ms"] = _p95([d["elapsed_ms"] for d in decisions])
        m["latency_mean_ms"] = round(statistics.mean(d["elapsed_ms"] for d in decisions), 2)
    calls = len(tool_entries)
    m["tool_calls"] = calls
    m["tool_error_rate"] = round(sum(t["status"] != "ok" for t in tool_entries) / calls, 4) if calls else None
    m["refused_calls"] = sum(t["status"] == "refused" for t in tool_entries)
    if reviews is not None:
        human = [r for r in reviews if r.get("source") == "human" and r.get("action") in ("accept", "override")]
        m["human_reviews"] = len(human)
        m["override_rate"] = round(sum(r["action"] == "override" for r in human) / len(human), 4) if human else None
    return m


def check(metrics: dict, cfg: dict, baseline_signal_rates: dict | None) -> dict:
    mc = cfg["monitoring"]
    out = {}
    enough = metrics["window_size"] >= mc["min_window"]

    def verdict(value, ok):
        if value is None:
            return "NO_DATA"
        if not enough:
            return "INSUFFICIENT_WINDOW"
        return "OK" if ok else "ALERT"

    out["escalation_share"] = verdict(metrics.get("escalation_share"),
                                      metrics.get("escalation_share", 0) <= mc["escalation_share_max"])
    out["fallback_rate"] = verdict(metrics.get("fallback_rate"), metrics.get("fallback_rate", 0) <= mc["fallback_rate_max"])
    out["tool_error_rate"] = verdict(metrics.get("tool_error_rate"),
                                     (metrics.get("tool_error_rate") or 0) <= mc["tool_error_rate_max"])
    out["refused_calls"] = "OK" if metrics.get("refused_calls", 0) <= mc["refused_calls_max"] else "ALERT"
    out["latency_p95_ms"] = verdict(metrics.get("latency_p95_ms"),
                                    (metrics.get("latency_p95_ms") or 0) <= mc["p95_latency_ms_max"])
    if baseline_signal_rates and "signal_rates" in metrics:
        drift = {k: round(metrics["signal_rates"][k] - baseline_signal_rates[k], 4) for k in SIGNALS}
        out["signal_drift"] = {"deltas": drift,
                               "status": verdict(1, all(abs(d) <= mc["signal_drift_abs"] for d in drift.values()))}
    else:
        out["signal_drift"] = {"status": "NO_DATA"}
    rate = metrics.get("override_rate")
    out["override_rate"] = verdict(rate, (rate or 0) <= mc["override_rate_max"]) if rate is not None else "NO_DATA"
    return out
