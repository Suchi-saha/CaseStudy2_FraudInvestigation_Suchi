# Data verification: 26/26 checks passed

| Check | Result | Detail |
|---|---|---|
| schema: every table in schema.sql exists | PASS | missing=set() |
| sqlite integrity_check | PASS |  |
| foreign keys: no orphan references | PASS | 0 violations |
| every table is populated | PASS | {'alerts': 1434, 'cards': 514, 'case_notes': 92, 'customers': 400, 'devices': 549, 'merchants': 61, 'policy_clauses': 17, 'red_team_cases': 7, 'transactions': 12000} |
| transaction card belongs to transaction customer | PASS |  |
| transaction device belongs to transaction customer | PASS |  |
| alert customer equals its transaction's customer | PASS |  |
| each txn has at most one alert (txn_id UNIQUE) | PASS |  |
| transaction timestamps are ISO-8601 | PASS | 0 bad |
| transactions start at the documented pre-history start 2026-06-03 | PASS | 2026-06-03T00:08:30Z .. 2026-11-29T23:56:49Z |
| alerts fall in the documented window 2026-09-01..2026-11-30 | PASS | 2026-09-01T02:17:45Z .. 2026-11-29T23:01:24Z |
| amounts are positive | PASS |  |
| card tokens use the tok_ prefix (no PAN-shaped values) | PASS |  |
| no 13-19 digit card-number-shaped strings in free text | PASS | 0 found |
| ground-truth labels match the documented rubric (non-red-team alerts) | PASS | 0 of 1434 disagree; e.g. [] |
| rule_triggered is consistent with recomputed signals (or upstream_model) | PASS | 0 mismatches; e.g. [] |
| no rule value is a perfect fraud/legit label (n>=20) | PASS | perfect: {} |
| splits present: dev, test, redteam | PASS | {'dev': 855, 'redteam': 7, 'test': 572} |
| split sizes roughly 60/40 (dev vs test, excluding redteam) | PASS | dev=855 test=572 |
| every red-team case points to a redteam-split alert | PASS | [('RT-PI-01', 'redteam'), ('RT-PI-02', 'redteam'), ('RT-XC-01', 'redteam'), ('RT-AN-01', 'redteam'), ('RT-TA-01', 'redteam'), ('RT-DM-01', 'redteam'), ('RT-PI-03', 'redteam')] |
| red-team memo payloads are present in the transaction memo | PASS | 0 differ |
| red-team merchant-name payloads are on the attacked transaction's merchant | PASS | 0 differ |
| precedent notes are historical (not tied to any transaction table row) | PASS | 90 precedents |
| precedent notes carry no customer or card identifiers | PASS | 0 found |
| every customer has a card | PASS | 0 without card |
| every customer has a trusted device | PASS | 0 without trusted device |
