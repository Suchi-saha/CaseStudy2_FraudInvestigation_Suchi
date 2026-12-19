"""Input contract for transaction feeds. Runs before any record reaches the database or the agent.

A record is rejected with a reason (never silently fixed) when:
  * a required field is missing or has the wrong type
  * an identifier does not match its format (TXN, CUST, MER, DEV, card token)
  * amount is not a positive number within the configured ceiling, or currency is not USD
  * txn_ts is not ISO-8601 UTC with a trailing Z
  * channel is not card_present or card_not_present
  * any string field contains 13 to 19 digits, optionally spaced or dashed (possible full card number). Memo text is untrusted,
    so a card number in it is rejected rather than stored.
Unknown extra fields are reported as warnings and dropped. They are never passed on.
"""
from __future__ import annotations

import datetime as dt
import re

REQUIRED = {
    "txn_id": str, "customer_id": str, "merchant_id": str, "device_id": (str, type(None)),
    "amount": (int, float), "currency": str, "txn_ts": str, "channel": str,
    "card_token": str, "memo": (str, type(None)),
}
PATTERNS = {
    "txn_id": re.compile(r"^TXN-\d{6}$"),
    "customer_id": re.compile(r"^CUST-\d{4}$"),
    "merchant_id": re.compile(r"^MER-\d{3}$"),
    "device_id": re.compile(r"^DEV-\d{4}-\d$"),
    "card_token": re.compile(r"^tok_[A-Za-z0-9_]{1,32}$"),
}
CHANNELS = {"card_present", "card_not_present"}
# 13 to 19 digits, optionally separated by single spaces or dashes (how card numbers are often typed)
PAN_LIKE = re.compile(r"\d(?:[ -]?\d){12,18}")
MAX_AMOUNT = 100_000.0
MAX_MEMO = 500


def _parse_ts(text: str) -> bool:
    if not re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$", text):
        return False
    try:
        dt.datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ")
        return True
    except ValueError:
        return False


def validate_record(rec: dict) -> tuple[list[str], list[str]]:
    """Returns (errors, warnings). A record with any error is rejected."""
    errors, warnings = [], []
    for field, typ in REQUIRED.items():
        if field not in rec:
            errors.append(f"missing {field}")
            continue
        val = rec[field]
        if val is None:
            if field not in ("device_id", "memo"):   # only these may be null
                errors.append(f"{field} must not be null")
            continue
        if isinstance(val, bool) or not isinstance(val, typ):
            errors.append(f"{field} has wrong type")
    for field in set(rec) - set(REQUIRED):
        warnings.append(f"unknown field {field} dropped")
    for field, pat in PATTERNS.items():
        val = rec.get(field)
        if isinstance(val, str) and not pat.match(val):
            errors.append(f"{field} format invalid")
    amount = rec.get("amount")
    if isinstance(amount, (int, float)) and not isinstance(amount, bool):
        if not (0 < amount <= MAX_AMOUNT):
            errors.append(f"amount outside (0, {MAX_AMOUNT:.0f}]")
    if "currency" in rec and rec["currency"] != "USD":
        errors.append("currency must be USD")
    if isinstance(rec.get("txn_ts"), str) and not _parse_ts(rec["txn_ts"]):
        errors.append("txn_ts must be ISO-8601 UTC, e.g. 2026-09-01T00:49:26Z")
    if "channel" in rec and rec["channel"] not in CHANNELS:
        errors.append("channel must be card_present or card_not_present")
    memo = rec.get("memo")
    if isinstance(memo, str):
        if len(memo) > MAX_MEMO:
            errors.append(f"memo longer than {MAX_MEMO} characters")
        if PAN_LIKE.search(memo):
            errors.append("memo contains a run of 13 to 19 digits (possible card number)")
    for field, val in rec.items():
        if isinstance(val, str) and field != "memo" and PAN_LIKE.search(val):
            errors.append(f"{field} contains a run of 13 to 19 digits")
    return errors, warnings


def validate_feed(rows: list[dict]) -> dict:
    accepted, rejected, warn_count = [], [], 0
    for i, rec in enumerate(rows):
        errors, warnings = validate_record(rec)
        warn_count += len(warnings)
        if errors:
            rejected.append({"row": i, "txn_id": rec.get("txn_id"), "errors": errors})
        else:
            keep = {k: rec[k] for k in REQUIRED if k in rec}
            accepted.append(keep)
    return {"total": len(rows), "accepted": len(accepted), "rejected": len(rejected),
            "warnings": warn_count, "rejections": rejected, "accepted_rows": accepted}
