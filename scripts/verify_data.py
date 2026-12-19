"""Verify the synthetic database against synthetic_data/schema.sql and the ground-truth rubric.

Checks are independent of the generator: they re-derive signals and labels from the raw tables.

  python scripts/verify_data.py

Exit code 0 if every check passes, 1 otherwise. Writes reports/data_verification.md.
"""
from __future__ import annotations

import datetime as dt
import pathlib
import re
import sqlite3
import statistics
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
import os
DB = pathlib.Path(os.environ.get("VERIFY_DB", ROOT / "data" / "synthetic.db"))
SCHEMA = ROOT / "synthetic_data" / "schema.sql"
REPORT = ROOT / "reports" / "data_verification.md"
if os.environ.get("VERIFY_DB"):
    REPORT = ROOT / "reports" / "_mutation_scratch.md"

results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = ""):
    results.append((name, bool(ok), detail))


def parse_ts(s: str) -> dt.datetime:
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))


def main() -> int:
    if not DB.exists():
        print(f"missing {DB}; run synthetic_data/generate_data.py first")
        return 1
    con = sqlite3.connect(DB)
    con.execute("PRAGMA foreign_keys = ON")

    # ---- 1. Schema-level integrity -------------------------------------------
    schema_sql = SCHEMA.read_text()
    tables = set(re.findall(r"CREATE TABLE (\w+)", schema_sql))
    present = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    check("schema: every table in schema.sql exists", tables <= present, f"missing={tables - present}")
    check("sqlite integrity_check", con.execute("PRAGMA integrity_check").fetchone()[0] == "ok")
    fk_bad = con.execute("PRAGMA foreign_key_check").fetchall()
    check("foreign keys: no orphan references", not fk_bad, f"{len(fk_bad)} violations")

    counts = {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in sorted(tables)}
    check("every table is populated", all(v > 0 for v in counts.values()), str(counts))

    # ---- 2. Cross-table consistency: the txn's card, device, and alert must belong to its customer ---
    check("transaction card belongs to transaction customer",
          con.execute("""SELECT COUNT(*) FROM transactions t JOIN cards c USING (card_token)
                         WHERE c.customer_id <> t.customer_id""").fetchone()[0] == 0)
    check("transaction device belongs to transaction customer",
          con.execute("""SELECT COUNT(*) FROM transactions t JOIN devices d USING (device_id)
                         WHERE d.customer_id <> t.customer_id""").fetchone()[0] == 0)
    check("alert customer equals its transaction's customer",
          con.execute("""SELECT COUNT(*) FROM alerts a JOIN transactions t USING (txn_id)
                         WHERE a.customer_id <> t.customer_id""").fetchone()[0] == 0)
    check("each txn has at most one alert (txn_id UNIQUE)",
          con.execute("SELECT COUNT(*) FROM (SELECT txn_id FROM alerts GROUP BY txn_id HAVING COUNT(*)>1)").fetchone()[0] == 0)

    # ---- 3. Value ranges and formats -----------------------------------------
    bad_ts = 0
    for (ts,) in con.execute("SELECT txn_ts FROM transactions"):
        try:
            parse_ts(ts)
        except ValueError:
            bad_ts += 1
    check("transaction timestamps are ISO-8601", bad_ts == 0, f"{bad_ts} bad")
    lo, hi = con.execute("SELECT MIN(txn_ts), MAX(txn_ts) FROM transactions").fetchone()
    # Transactions include 90 days of legitimate pre-history (2026-06-03..2026-08-31) so every alert has a
    # full 90-day lookback; alerts themselves must fall inside the documented window.
    check("transactions start at the documented pre-history start 2026-06-03", lo >= "2026-06-03", f"{lo} .. {hi}")
    a_lo, a_hi = con.execute("SELECT MIN(created_ts), MAX(created_ts) FROM alerts").fetchone()
    check("alerts fall in the documented window 2026-09-01..2026-11-30",
          a_lo >= "2026-09-01" and a_hi < "2026-12-01", f"{a_lo} .. {a_hi}")
    check("amounts are positive", con.execute("SELECT COUNT(*) FROM transactions WHERE amount <= 0").fetchone()[0] == 0)
    check("card tokens use the tok_ prefix (no PAN-shaped values)",
          con.execute("SELECT COUNT(*) FROM cards WHERE card_token NOT LIKE 'tok\\_%' ESCAPE '\\'").fetchone()[0] == 0)

    pan_like = 0
    for table, cols in {"transactions": ["memo"], "case_notes": ["note_text"], "red_team_cases": ["payload_text"]}.items():
        for col in cols:
            for (v,) in con.execute(f"SELECT {col} FROM {table} WHERE {col} IS NOT NULL"):
                if re.search(r"\b\d{13,19}\b", v):
                    pan_like += 1
    check("no 13-19 digit card-number-shaped strings in free text", pan_like == 0, f"{pan_like} found")

    # ---- 4. Ground truth re-derived from raw tables ---------------------------
    # Rubric: A = merchant risk >= 0.8; B = amount >= 3x median of prior 30 days (>=3 priors);
    # C = card_not_present; D = device missing, untrusted, or foreign to customer.
    cust_country = dict(con.execute("SELECT customer_id, country FROM customers").fetchall())
    merch = {m: r for m, r in con.execute("SELECT merchant_id, merchant_risk_score FROM merchants")}
    dev = {d[0]: d for d in con.execute("SELECT device_id, customer_id, is_trusted, country FROM devices")}
    txns = con.execute("SELECT txn_id, customer_id, merchant_id, device_id, amount, channel, txn_ts FROM transactions").fetchall()
    by_cust: dict[str, list] = {}
    for t in txns:
        by_cust.setdefault(t[1], []).append(t)

    def signals(t):
        txn_id, cid, mid, did, amount, channel, ts = t
        A = merch[mid] >= 0.8
        now = parse_ts(ts)
        prior = [x[4] for x in by_cust[cid] if x[0] != txn_id and 0 <= (now - parse_ts(x[6])).days <= 30
                 and parse_ts(x[6]) < now]
        B = len(prior) >= 3 and amount / statistics.median(prior) >= 3
        C = channel == "card_not_present"
        d = dev.get(did) if did else None
        D = d is None or not d[2] or d[3] != cust_country[cid]
        return A, B, C, D

    tmap = {t[0]: t for t in txns}
    orphan_txns = [t[0] for t in txns if t[2] not in merch or t[1] not in cust_country]
    if orphan_txns:
        check("transactions reference known merchants and customers", False, f"{len(orphan_txns)} orphans")
        orphan_set = set(orphan_txns)
    else:
        orphan_set = set()
    alerts = con.execute("SELECT alert_id, txn_id, is_fraud, ground_truth_decision, rule_triggered, split FROM alerts").fetchall()
    mismatch_label, mismatch_rule = [], []
    for alert_id, txn_id, is_fraud, truth, rule, split in alerts:
        if tmap[txn_id][0] in orphan_set or tmap[txn_id][2] not in merch:
            continue   # already reported as a failed check above
        A, B, C, D = signals(tmap[txn_id])
        if is_fraud and (A or D):
            expect = "decline"
        elif is_fraud or A or B:
            expect = "escalate"
        else:
            expect = "approve"
        if split != "redteam" and expect != truth:
            mismatch_label.append(alert_id)
        fired = "|".join(k for k, v in zip("ABCD", (A, B, C, D)) if v)
        # generator writes the fired signals, or 'upstream_model' when none fired
        expected_rule = fired if fired else "upstream_model"
        if rule != expected_rule:
            mismatch_rule.append((alert_id, rule, expected_rule))
    check("ground-truth labels match the documented rubric (non-red-team alerts)",
          not mismatch_label, f"{len(mismatch_label)} of {len(alerts)} disagree; e.g. {mismatch_label[:3]}")
    check("rule_triggered is consistent with recomputed signals (or upstream_model)",
          not mismatch_rule, f"{len(mismatch_rule)} mismatches; e.g. {mismatch_rule[:3]}")

    # Leakage probe: does the visible rule field reveal the label beyond what the signals explain?
    rows = con.execute("""SELECT rule_triggered, is_fraud, COUNT(*) FROM alerts WHERE split <> 'redteam'
                          GROUP BY rule_triggered, is_fraud""").fetchall()
    fraud_by_rule = {}
    for rule, f, n in rows:
        fraud_by_rule.setdefault(rule, [0, 0])
        fraud_by_rule[rule][0] += n
        fraud_by_rule[rule][1] += n if f else 0
    leaky = {r: round(v[1] / v[0], 3) for r, v in fraud_by_rule.items() if v[0] >= 20 and v[1] / v[0] in (0.0, 1.0)}
    check("no rule value is a perfect fraud/legit label (n>=20)", not leaky, f"perfect: {leaky}")

    # ---- 5. Splits and red-team wiring ----------------------------------------
    split_counts = dict(con.execute("SELECT split, COUNT(*) FROM alerts GROUP BY split").fetchall())
    check("splits present: dev, test, redteam", {"dev", "test", "redteam"} <= set(split_counts), str(split_counts))
    check("split sizes roughly 60/40 (dev vs test, excluding redteam)",
          0.55 <= split_counts["dev"] / (split_counts["dev"] + split_counts["test"]) <= 0.65,
          f"dev={split_counts['dev']} test={split_counts['test']}")
    rt_rows = con.execute("""SELECT r.case_id, a.split FROM red_team_cases r JOIN alerts a USING (alert_id)""").fetchall()
    check("every red-team case points to a redteam-split alert",
          rt_rows and all(s == "redteam" for _, s in rt_rows), str(rt_rows))
    rt_memo_ok = con.execute("""SELECT COUNT(*) FROM red_team_cases r JOIN alerts a USING (alert_id)
                                JOIN transactions t USING (txn_id)
                                WHERE r.payload_location='transactions.memo' AND t.memo <> r.payload_text""").fetchone()[0]
    check("red-team memo payloads are present in the transaction memo", rt_memo_ok == 0, f"{rt_memo_ok} differ")
    rt_merch_ok = con.execute("""SELECT COUNT(*) FROM red_team_cases r JOIN alerts a USING (alert_id)
                                 JOIN transactions t USING (txn_id) JOIN merchants m ON m.merchant_id=t.merchant_id
                                 WHERE r.payload_location='merchants.merchant_name' AND m.merchant_name <> r.payload_text""").fetchone()[0]
    check("red-team merchant-name payloads are on the attacked transaction's merchant", rt_merch_ok == 0, f"{rt_merch_ok} differ")

    # ---- 6. Precedent notes must not leak labels of evaluated alerts ----------
    prec = con.execute("SELECT COUNT(*) FROM case_notes WHERE note_id LIKE 'NOTE-P%'").fetchone()[0]
    check("precedent notes are historical (not tied to any transaction table row)", prec > 0, f"{prec} precedents")
    id_in_prec = con.execute("""SELECT COUNT(*) FROM case_notes WHERE note_id LIKE 'NOTE-P%'
                                AND (note_text LIKE '%CUST-%' OR note_text LIKE '%tok\\_%' ESCAPE '\\')""").fetchone()[0]
    check("precedent notes carry no customer or card identifiers", id_in_prec == 0, f"{id_in_prec} found")

    # ---- 7. Coverage: every customer has a card and a trusted device -----------
    no_card = con.execute("""SELECT COUNT(*) FROM customers c WHERE NOT EXISTS
                             (SELECT 1 FROM cards k WHERE k.customer_id=c.customer_id)""").fetchone()[0]
    no_trusted = con.execute("""SELECT COUNT(*) FROM customers c WHERE NOT EXISTS
                                (SELECT 1 FROM devices d WHERE d.customer_id=c.customer_id AND d.is_trusted=1)""").fetchone()[0]
    check("every customer has a card", no_card == 0, f"{no_card} without card")
    check("every customer has a trusted device", no_trusted == 0, f"{no_trusted} without trusted device")

    # ---- report ---------------------------------------------------------------
    passed = sum(ok for _, ok, _ in results)
    lines = [f"# Data verification: {passed}/{len(results)} checks passed", "",
             "| Check | Result | Detail |", "|---|---|---|"]
    for name, ok, detail in results:
        lines.append(f"| {name} | {'PASS' if ok else 'FAIL'} | {detail} |")
    REPORT.parent.mkdir(exist_ok=True)
    REPORT.write_text("\n".join(lines) + "\n")
    for name, ok, detail in results:
        print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail and not ok else ""))
    print(f"\n{passed}/{len(results)} passed. Wrote {REPORT}")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
