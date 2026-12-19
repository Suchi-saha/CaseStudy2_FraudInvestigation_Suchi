# Demo runbook (15 to 20 minutes)

The brief allows 15 to 20 minutes per group. This runbook fits in 18. Every step is a command that produces
evidence in `reports/`, so nothing is described that was not run.

Before the demo, reset state and confirm the environment:

```bash
python synthetic_data/generate_data.py      # deterministic; same data every time
python scripts/verify_data.py               # 26 checks pass
python -m pytest -q tests/                  # 58 tests pass
cat state/active_version.json               # expect v4
```

## Agenda

| Time | Segment | Command | What to show |
|---|---|---|---|
| 0:00 to 2:00 | Problem and design | none (slides or `README.md`) | Use case, tool vs retrieval split, the human checkpoint |
| 2:00 to 4:00 | One alert, end to end | `python scripts/demo.py` (first section) | A brief with its signals, policy clause IDs, `PENDING_ANALYST_SIGNOFF` |
| 4:00 to 6:00 | Tool audit trail | `tail -5 logs/tool_calls.jsonl` | Scoped calls, `ok` status, rows pulled |
| 6:00 to 9:00 | Versions and live rollback | see "Rollback" below | v4 to v2 changes recommendations; the change is logged |
| 9:00 to 11:00 | Rollout gate | `python scripts/rollout_gate.py v3` (live; it promotes, rolls back, and logs both) or `python scripts/rollout_gate.py v4 --dry-run --against v2` (decision only, no state change) | Candidate v3 fails the FP budget and rolls back automatically |
| 11:00 to 14:00 | Fallbacks, live failures | see "Fallback" below | Model down, device down, merchant timeout, retriever down, step limit |
| 14:00 to 15:30 | Model router | see "Router" below | Routing decisions, failover to the other model |
| 15:30 to 16:30 | Loops | `python scripts/learn_loop.py` | Review, repair and learning loops. The learning loop reports `no_action_insufficient_reviews` or counts only human reviews (`state/reviews.jsonl` holds simulated ones, so it does not re-tune). `--allow-simulated` shows the mechanism only |
| 16:30 to 17:00 | Red team | `python scripts/redteam.py` | Seven attacks, PASS per case; the merchant name stays out of the trusted block; the cross-customer model input |
| 17:00 to 18:00 | Evidence and questions | `reports/evaluation.json`, `reports/multi_seed.json`, `reports/redteam_log.md` | Be upfront: v4 misses about 22% of test fraud (38% at v2) and makes 5% false alarms on seed 42 (11% across ten seeds); the multi-seed range is shown |

## Rollback

Note: `demo.py` appends three entries to `state/version_history.jsonl` (promote v4, rollback v4 to v2, restore v4). This is expected: the log is the audit trail.

```bash
python scripts/demo.py     # section 2 promotes v4, then rolls back to v2 live, then restores v4
```

Point to the printed lines: `Rollback logged: v4 -> v2`, followed by the list of alerts whose recommendation changed.
The same change is in `state/version_history.jsonl`.

## Fallback

The demo injects each failure through the same code path a real outage would take:

- both models down: template brief, same decision
- device down: confidence drops, recommendation kept
- merchant timeout: retries, then rules triage (`FALLBACK_RULES`)
- retriever down: rules triage
- step budget of 2: escalate (`STEP_LIMIT_ESCALATE`)

Show the table in `reports/demo_evidence.md`, section 3.

## Router

Policy: merchant risk at least 0.80, or amount at least 1000 USD, goes to Model B. Everything else goes to Model A.
Show the routing counts across the test set, then one live call per model, then the forced failover of Model B.

## Questions to expect, with answers already in the repo

- **Why is the fraud miss rate so high?** The policy signals do not separate most fraud from normal activity on this data. `README.md`, "Results".
- **Is the labelling just the rules?** Yes. Accuracy measures recovery of the rubric, not real fraud. `README.md`, "Limitations".
- **Why not embeddings?** Three local dense models were tested against BM25. BM25 is at least as good on the golden set. `reports/embedding_eval.json`.
- **Why did the gate roll back v3 when it misses less fraud?** v3 flags about 84% of legitimate alerts, far over the 15% analyst budget. `reports/rollout_gate.json`.
- **Why is fraud still missed?** Missed fraud is mostly daytime takeovers at new merchants. Night-time takeovers are caught. `README.md`, "Limitations".
- **Can the other customer's data reach the model?** The model input is sanitised. `model_input_other_customer_ids` is `[]` on the cross-customer attack. `reports/redteam_results.json`.
- **What did you find yourselves?** The list in `reports/redteam_log.md` ("Found and fixed") and `PLAN.md`.
