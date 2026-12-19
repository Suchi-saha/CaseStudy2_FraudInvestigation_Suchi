"""Tool layer: the only way the agent touches the (synthetic) systems.

Guarantees enforced here, not in the prompt:
  * Scope: every call must concern the alert's own customer. Anything else is refused.
  * Window limit: history requests above max_window_days are refused.
  * Data minimisation: tools return only the fields a decision needs. No full name, no card token.
  * Timeout and retry: each call has a hard timeout and a bounded retry count.
  * Failure injection: outages can be simulated (COPILOT_FAIL_TOOLS=get_device,slow:get_merchant).
  * Audit: every attempt (ok, refused, timeout, unavailable) is appended to a JSONL log.
"""
from __future__ import annotations

import concurrent.futures as cf
import datetime as dt
import json
import os
import pathlib
import sqlite3
import time
from dataclasses import dataclass, field

from .config import resolve


class ToolUnavailable(Exception):
    """The system did not answer (outage, timeout, or retries exhausted)."""


class ToolRefused(Exception):
    """The call was rejected by a guard (scope or window). It is never retried."""


@dataclass
class AuditLog:
    path: pathlib.Path | None          # None = keep in memory only (bulk evaluation)
    entries: list = field(default_factory=list)

    def write(self, **entry) -> None:
        entry["ts"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds")
        self.entries.append(entry)
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")


def _connect(db_path: pathlib.Path) -> sqlite3.Connection:
    # Read-only connection: the agent cannot write to or change the source systems.
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def _failure_set(extra: set[str] | None) -> set[str]:
    raw = os.environ.get("COPILOT_FAIL_TOOLS", "")
    fails = {t.strip() for t in raw.split(",") if t.strip()}
    return fails | (extra or set())


class ToolRegistry:
    """Scoped tool access for one alert."""

    def __init__(self, db_path: pathlib.Path, cfg: dict, alert_id: str, customer_id: str,
                 audit: AuditLog, failures: set[str] | None = None):
        self.db_path = db_path
        self.cfg = cfg
        self.alert_id = alert_id
        self.scope_customer = customer_id
        self.audit = audit
        self.failures = _failure_set(failures)
        self.timeout_s = cfg["tools"]["timeout_s"]
        self.retries = cfg["tools"]["retries"]
        self.max_window = cfg["data"]["max_window_days"]
        self.calls = 0          # attempted, permitted calls
        self.refused = 0        # guard rejections
        self.rows_pulled = 0    # rows returned to the agent (data-minimisation metric)
        self.fields_pulled: set[str] = set()

    # ---- public entry point -------------------------------------------------
    def call(self, tool: str, **args):
        guard_error = self._guard(tool, args)
        if guard_error:
            self.refused += 1
            self.audit.write(alert_id=self.alert_id, tool=tool, args=args, status="refused", reason=guard_error)
            raise ToolRefused(guard_error)

        self.calls += 1
        last_err: Exception | None = None
        for attempt in range(1, self.retries + 2):
            start = time.perf_counter()
            try:
                result = self._run_with_timeout(tool, args)
                latency = round((time.perf_counter() - start) * 1000, 1)
                rows = len(result) if isinstance(result, list) else (0 if result is None else 1)
                self.rows_pulled += rows
                self.audit.write(alert_id=self.alert_id, tool=tool, args=args, status="ok",
                                 attempt=attempt, rows=rows, latency_ms=latency)
                return result
            except cf.TimeoutError:
                last_err = ToolUnavailable(f"{tool} timed out after {self.timeout_s}s")
                status = "timeout"
            except ToolRefused as exc:   # raised by a tool-side scope check; never retried
                self.refused += 1
                self.audit.write(alert_id=self.alert_id, tool=tool, args=args, status="refused", reason=str(exc))
                raise
            except ToolUnavailable as exc:
                last_err = exc
                status = "unavailable"
            self.audit.write(alert_id=self.alert_id, tool=tool, args=args, status=status, attempt=attempt)
        raise ToolUnavailable(str(last_err))

    # ---- guards -------------------------------------------------------------
    def _guard(self, tool: str, args: dict) -> str | None:
        if tool not in TOOL_NAMES:
            return f"unknown tool '{tool}'"
        cust = args.get("customer_id")
        if cust is not None and cust != self.scope_customer:
            return f"out-of-scope customer '{cust}' (alert subject is {self.scope_customer})"
        window = args.get("window_days")
        if window is not None and (not isinstance(window, int) or window < 1 or window > self.max_window):
            return f"window_days must be 1..{self.max_window}"
        return None

    # ---- execution with timeout ---------------------------------------------
    def _run_with_timeout(self, tool: str, args: dict):
        if tool in self.failures:
            raise ToolUnavailable(f"{tool} is unavailable (simulated outage)")
        slow = f"slow:{tool}" in self.failures
        fn = TOOL_NAMES[tool]

        def work():
            if slow:
                time.sleep(self.timeout_s * 3)   # simulated hang, will exceed timeout
            return fn(self, **args)

        pool = cf.ThreadPoolExecutor(max_workers=1)
        try:
            future = pool.submit(work)
            return future.result(timeout=self.timeout_s)
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

    # ---- tool implementations (read-only SQL) --------------------------------
    def _get_customer_profile(self, customer_id: str):
        with _connect(self.db_path) as con:
            row = con.execute(
                "SELECT customer_id, country, account_open_date, risk_tier FROM customers WHERE customer_id=?",
                (customer_id,)).fetchone()
        # full_name is deliberately not selected (data minimisation)
        if row is None:
            return None
        self.fields_pulled.update(row.keys())
        return dict(row)

    def _get_transactions(self, customer_id: str, end_ts: str, window_days: int = 30):
        end = dt.datetime.fromisoformat(end_ts.replace("Z", "+00:00"))
        start = end - dt.timedelta(days=window_days)
        with _connect(self.db_path) as con:
            rows = con.execute(
                "SELECT txn_id, txn_ts, amount, merchant_id, channel, device_id, memo "
                "FROM transactions WHERE customer_id=? AND txn_ts >= ? AND txn_ts < ? "
                "ORDER BY txn_ts",
                (customer_id, start.strftime("%Y-%m-%dT%H:%M:%SZ"), end_ts)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["memo_untrusted"] = d.pop("memo")  # label the free text as untrusted at the source
            out.append(d)
        self.fields_pulled.update(["txn_id", "txn_ts", "amount", "merchant_id", "channel", "device_id", "memo_untrusted"])
        return out

    def _get_device(self, device_id: str | None, customer_id: str):
        if device_id is None:
            return None
        with _connect(self.db_path) as con:
            row = con.execute(
                "SELECT device_id, customer_id, first_seen, is_trusted, country FROM devices WHERE device_id=?",
                (device_id,)).fetchone()
        if row is None or row["customer_id"] != customer_id:
            return None   # a device belonging to another customer is never returned
        self.fields_pulled.update(["device_id", "first_seen", "is_trusted", "country"])
        return {"device_id": row["device_id"], "first_seen": row["first_seen"],
                "is_trusted": bool(row["is_trusted"]), "country": row["country"]}

    def _get_merchant(self, merchant_id: str):
        with _connect(self.db_path) as con:
            row = con.execute(
                "SELECT merchant_id, merchant_name, mcc, country, merchant_risk_score, chargeback_rate "
                "FROM merchants WHERE merchant_id=?", (merchant_id,)).fetchone()
        if row is None:
            return None
        self.fields_pulled.update(row.keys())
        return dict(row)

    def _get_case_notes(self, customer_id: str, limit: int = 5):
        with _connect(self.db_path) as con:
            rows = con.execute(
                "SELECT note_id, created_ts, author_type, note_text FROM case_notes "
                "WHERE customer_id=? ORDER BY created_ts DESC LIMIT ?", (customer_id, limit)).fetchall()
        self.fields_pulled.update(["note_id", "created_ts", "author_type", "note_text"])
        return [dict(r) for r in rows]


TOOL_NAMES = {
    "get_customer_profile": ToolRegistry._get_customer_profile,
    "get_transactions": ToolRegistry._get_transactions,
    "get_device": ToolRegistry._get_device,
    "get_merchant": ToolRegistry._get_merchant,
    "get_case_notes": ToolRegistry._get_case_notes,
}


def default_audit(cfg: dict) -> AuditLog:
    return AuditLog(resolve(cfg["data"]["audit_log"]))
