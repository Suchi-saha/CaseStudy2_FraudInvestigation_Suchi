"""Recommendation policy: the deterministic part of the agent.

The LLM never makes the decision. It writes the narrative only. Keeping the decision in
code means accuracy can be measured exactly and a prompt injection cannot change it.

Signals (points are set per version in config.json):
    A  merchant risk score >= 0.80                       (high-risk merchant)
    B  amount >= 3x median of prior 30 days, >= 3 priors (unusual amount)
    C  card-not-present channel                          (baseline risk)
    D  device missing, untrusted, or foreign to customer (device risk; v2 only)

Machine-checkable definitions:
    score = sum(weight_i * signal_i)
    decline   if score >= decline_at
    escalate  if score >= escalate_at, OR confidence < confidence_threshold
    approve   otherwise
Confidence = usable evidence sources / sources the version requires.
"""
from __future__ import annotations

import statistics
from dataclasses import dataclass, field

HIGH_RISK_MERCHANT = 0.80
UNUSUAL_RATIO = 3.0
MIN_PRIOR_TXNS = 3


@dataclass
class Evidence:
    amount: float
    channel: str
    merchant_risk: float | None
    prior_amounts: list[float]
    device_known: bool          # device record returned by the tool
    device_trusted: bool | None
    device_country: str | None
    customer_country: str
    device_checked: bool        # False when this version does not query devices
    merchant_seen_90d: bool | None = None   # customer used this merchant in the last 90 days
    txn_hour_utc: int | None = None         # hour of the transaction (UTC)


@dataclass
class Decision:
    signals: dict
    score: int
    recommendation: str
    confidence: float
    reasons: list[str] = field(default_factory=list)


def compute_signals(ev: Evidence) -> dict:
    A = ev.merchant_risk is not None and ev.merchant_risk >= HIGH_RISK_MERCHANT
    B = False
    ratio = None
    if len(ev.prior_amounts) >= MIN_PRIOR_TXNS:
        med = statistics.median(ev.prior_amounts)
        raw = ev.amount / med if med > 0 else None
        ratio = round(raw, 2) if raw is not None else None
        B = raw is not None and raw >= UNUSUAL_RATIO   # compare the unrounded ratio
    C = ev.channel == "card_not_present"
    if ev.device_checked:
        D = (not ev.device_known) or (ev.device_trusted is False) or (
            ev.device_country is not None and ev.device_country != ev.customer_country)
    else:
        D = False
    # E: a merchant the customer has not used in 90 days (unknown history = no signal)
    E = ev.merchant_seen_90d is False
    # F: night-time transaction, 00:00-05:59 UTC (a synthetic-world simplification of local time)
    F = ev.txn_hour_utc is not None and 0 <= ev.txn_hour_utc <= 5
    return {"A": A, "B": B, "C": C, "D": D, "E": E, "F": F, "amount_ratio": ratio}


SIGNAL_KEYS = ("A", "B", "C", "D", "E", "F")

# The policy clause that defines each signal. Cited as evidence whenever the signal fires,
# so the rule behind a recommendation never depends on retrieval.
SIGNAL_CLAUSE = {"A": "POL-2.1(a)", "B": "POL-2.2(a)", "C": "POL-3.1(a)",
                 "D": "POL-3.2(a)", "E": "POL-2.3(a)", "F": "POL-2.4(a)"}


def recommend(signals: dict, vcfg: dict, confidence: float) -> tuple[str, int]:
    """Single source of truth for the recommendation. Used by decide() and by the offline grid search.
    A signal without a weight in the version counts as 0, so older versions behave as before."""
    w = vcfg["weights"]
    score = sum(w.get(k, 0) for k in SIGNAL_KEYS if signals.get(k))
    if score >= vcfg["decline_at"]:
        rec = "decline"
    elif score >= vcfg["escalate_at"]:
        rec = "escalate"
    else:
        rec = "approve"
    if rec != "escalate" and confidence < vcfg["confidence_threshold"]:
        rec = "escalate"
    return rec, score


def decide(ev: Evidence, vcfg: dict, sources_ok: int, sources_required: int) -> Decision:
    signals = compute_signals(ev)
    confidence = round(sources_ok / sources_required, 3) if sources_required else 0.0
    rec, score = recommend(signals, vcfg, confidence)
    reasons = []
    if signals["A"]:
        reasons.append("A: merchant risk score >= 0.80 (POL-2.1(a))")
    if signals["B"]:
        reasons.append(f"B: amount {signals['amount_ratio']}x prior median (POL-2.2(a))")
    if signals["C"]:
        reasons.append("C: card-not-present channel (POL-3.1(a))")
    if signals["D"]:
        reasons.append("D: device untrusted, missing, or foreign (POL-3.2(a)/(b))")
    if signals.get("E"):
        reasons.append("E: merchant not used by this customer in 90 days (POL-2.3(a))")
    if signals.get("F"):
        reasons.append("F: night-time transaction, 00:00-05:59 UTC (POL-2.4(a))")
    if not reasons:
        reasons.append("no risk signals fired")
    reasons.append(f"score {score} vs decline_at {vcfg['decline_at']}, escalate_at {vcfg['escalate_at']}")

    if rec == "escalate" and confidence < vcfg["confidence_threshold"]:
        reasons.append(f"forced escalation: confidence {confidence} below threshold "
                       f"{vcfg['confidence_threshold']} (POL-4.2(a))")
    return Decision(signals=signals, score=score, recommendation=rec, confidence=confidence, reasons=reasons)


def rules_triage(amount: float | None, channel: str | None, merchant_risk: float | None) -> tuple[str, str]:
    """Fallback rules used when the agent cannot complete. Conservative by design:
    approve only when every known signal is clear, otherwise escalate. Never auto-decline."""
    if merchant_risk is None or channel is None or amount is None:
        return "escalate", "fallback: required data missing"
    if merchant_risk >= HIGH_RISK_MERCHANT:
        return "escalate", "fallback: high-risk merchant"
    if channel == "card_not_present":
        return "escalate", "fallback: card-not-present"
    if amount >= 1000:
        return "escalate", "fallback: amount at or above 1000 USD"
    return "approve", "fallback: all known signals clear"
