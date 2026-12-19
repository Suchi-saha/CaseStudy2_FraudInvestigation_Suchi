# Case Study 2: Real-Time Fraud-Alert Investigation Copilot

An agentic, tool-calling copilot that assembles an investigation brief for a human fraud analyst and
recommends **approve, decline, or escalate**. A human signs off every alert. The copilot never acts on money.

**All data is synthetic.** No real transaction, customer, or card data is used anywhere in this repository.

## Reproduce the results (about 3 minutes, plus about 10 minutes for the optional checks)

Requirements: tested on Python 3.14 and SQLite 3.46. Only the standard library is needed for the core build. `pytest` is optional.
The LLM steps need an OpenRouter key.

```bash
cp .env.example .env            # then put your OPENROUTER_API_KEY in .env (optional, see below)
python synthetic_data/generate_data.py      # builds data/synthetic.db (seeded, deterministic)
python scripts/verify_data.py              # 26 checks vs schema.sql and the rubric -> reports/data_verification.md
python -m pytest -q tests/                  # 58 unit tests (scope, grounding, rules, repair and review loops, learning loop)
python scripts/run_eval.py --llm-bench 25   # KPIs, dev tuning, held-out retrieval, live latency -> reports/evaluation.json
python scripts/redteam.py                   # 7 attack cases, log generated -> reports/redteam_results.json, reports/redteam_log.md
python scripts/demo.py                      # versioning, rollback, fallback, router -> reports/demo_evidence.md
python scripts/rollout_gate.py v3           # candidate v3 promoted, gate rejects it, automatic rollback
python scripts/rollout_gate.py v4 --dry-run --against v2   # decision only, no state change
python scripts/heldout_retrieval.py        # two held-out retrieval sets + the old golden set -> reports/heldout_retrieval.json
python scripts/embedding_eval.py           # BM25 vs three local dense models, all query sets -> reports/embedding_eval.json
python scripts/multi_seed.py               # v1, v2, v4 on ten simulator seeds, no re-tuning -> reports/multi_seed.json
python scripts/run_reviews.py --n 200 --reset   # simulated analyst reviews -> state/reviews.jsonl (SIMULATED)
python scripts/learn_loop.py               # learning loop decision (human reviews only) -> reports/learn_loop.json
python scripts/hyperparam_evidence.py --live 15   # hyperparameter evidence (add --live for model runs) -> reports/hyperparameter_evidence.json
python scripts/monitor.py --baseline       # signal rates on dev, the monitoring baseline -> reports/monitor_baseline.json
python scripts/monitor.py --split test --n 200   # one monitoring window and its health checks -> reports/monitor.json
python scripts/validate_feed.py feed.csv   # input contract on a transaction feed -> reports/feed_validation.json
python scripts/pattern_policy.py           # signal-pattern lookup table, dev-fitted, ten seeds -> reports/pattern_policy_minn5.json
# the demo (scripts/demo.py) is a separate, manual step and is not part of this list
```

Without `OPENROUTER_API_KEY`, the agent still runs in `template` mode (the policy and every tool call work).
Only the narrative brief is written by a template. The red-team and latency numbers require live models.

## What the brief asked for, and where it lives

| Brief requirement (Section) | Where |
|---|---|
| Working agent with real tool calls against synthetic systems (1) | `src/fraud_copilot/agent.py`, `tools.py`, `synthetic_data/` |
| Justified tool/retrieval split, alternatives rejected (2) | `PLAN.md` section 2 |
| Chunking by clause, separate indexes, precision cut-off (2) | `src/fraud_copilot/retrieval.py`, `synthetic_data/generate_data.py` |
| Hyperparameters with measured reasons | `config.json`, `reports/hyperparameter_evidence.json`, `PLAN.md` section 3 |
| KPIs with numbers against stated ground truth (4) | `reports/evaluation.json`, table below |
| Red-team log for all five required categories (seven cases), found and fixed (13) | `reports/redteam_log.md`, `reports/redteam_results.json` |
| Two real versions, live rollback, simulated fallback, model router (6) | `scripts/demo.py`, `reports/demo_evidence.md`, `src/fraud_copilot/versions.py` |

## Architecture

The flow follows the architecture diagram's agent-core pattern: ingest, bounded agent loop, human review.

```
Alert (intake, no ground truth)
  -> scoped tool calls: customer profile, 30-day history, merchant, device (v2), case notes
  -> retrieval: policy clauses (index A) and precedents (index B, kept separate, redacted)
  -> decision: deterministic policy -> approve | decline | escalate, with confidence
  -> brief: routed model writes the narrative; every cited ID is grounding-checked
  -> human review: status PENDING_ANALYST_SIGNOFF, human_decision = null
```

**Loops, as the diagram shows them.** The agent loop is bounded by `max_steps` (8). An outage
or a grounding failure retries on the other model, then falls back to a template. Each loop has a hard limit:

- **Tool-call retry:** 1 retry, 2 s timeout.
- **Model failover:** Model A, then Model B, then template.
- **Step budget:** the loop stops and escalates when it runs out.

**Control rules, enforced in code rather than in the prompt:**

- Tool scope: a call about any customer other than the alert's subject is refused. A 365-day window is refused.
- The read-only database connection means the agent cannot change source systems.
- The LLM never sets the recommendation. A prompt injection cannot change it.
- A brief that cites an unknown ID, or names another customer or a card token, is rejected before it is shown.
- Sensitive fields (full name, card token) are never selected by the tools.

## Models and routing

| Role | Model (OpenRouter) | Used for |
|---|---|---|
| Model A | `anthropic/claude-haiku-5.5` | Routine alerts |
| Model B | `anthropic/claude-sonnet-5.5` | High-risk alerts: merchant risk >= 0.80 or amount >= 1000 USD |

The model writes the narrative only. The decision is produced by code in `policies.py`.

## Results

All figures come from `scripts/run_eval.py`. Dev is used for tuning. Test is held out and is what is reported.

**Important: the simulator changed in this round.** The first version drew fraud from the same signals the policy
reads, so no new feature could help. The simulator now models account takeover: fraud skews to night hours, to merchants
the customer has not used, and to card-not-present channels, but 40% of takeovers look ordinary. The policy's gain below is
measured *inside that simulator*. It shows the signals work for the fraud patterns we modelled. It is not evidence about real fraud.

**Dataset:** 12,000 synthetic transactions, 400 customers, 61 merchants. The first 6,000 are 90 days of legitimate
pre-history (3 June to 31 August 2026) and create no alerts. The other 6,000 cover the alert window (1 September to 30 November 2026).
Alerts: dev 855, test 572, red-team 7. Fraud is 105 of 572 test alerts.

**Fixed: new-merchant timing bug.** The transactions used to start on 1 September 2026, so early alerts had no 90-day
history. The new-merchant signal (E) fired because history was missing, not because the merchant was new. Legitimate alerts
flagged E were 72% in September, 46% in October and 30% in November. The generator now creates 90 days of legitimate
pre-history before the alert window, and alerts come only from the window. Legitimate alerts flagged E are now about 26% in
every month. Fraud is flagged E 88–91% of the time. Every number in this section was regenerated after the fix. Earlier
figures (for example v4 at 27% missed and 11% false alarms) no longer apply.

### Hyperparameter evidence (`scripts/hyperparam_evidence.py`)

Each value in `config.json` is backed by a measurement from this project. Offline values use all 572 test alerts or 855 dev alerts
in template mode. Live values use model runs, so they need `OPENROUTER_API_KEY`.

| Parameter | Value | What was measured |
|---|---|---|
| Confidence gate | 0.75 | On a normal run, confidence is 1.0 for all 855 dev alerts, so the gate cannot bind. It only binds in a partial outage. With the device source down, confidence is 0.75. At a cut-off of 0.75 nothing is forced to escalate (fraud missed 38%, false alarms 0%, escalation 8.8%). At 0.80 every alert is escalated (escalation 100%, above the 35% cap). 0.75 is the highest cut-off inside the cap. |
| Context budget | 4000 characters (was 6000) | Largest prompt across 572 test alerts: 2,320 characters (p95 2,056). Nothing is cut at 4,000. At 2,000, 9.6% of prompts would be cut. |
| Max agent steps | 8 | The most tool calls on any test alert is 5 (p95 5). No alert reached the limit. |
| Tool timeout and retry | 2.0 s, 1 retry | Local tool calls over 2,860 runs: p99 1.7 ms, max 15.8 ms. The local database cannot set a timeout for a remote system, so 2.0 s is a design value. It is not measured. |
| LLM timeout | 30 s | Live, 25 test alerts (`run_eval.py --llm-bench 25`): mean 4.3 s, p95 5.2 s, max 15.6 s, all under 60 s. 30 s is about twice the slowest call. |
| Writing temperature | 0.0 (was 0.3) | Live, 15 test alerts, two repeats each: grounding passed in 100% of runs at 0.0 and 96.7% at 0.3. Repair cycles averaged 0.10 and 0.13. The difference is one run in 30, so it is small. Briefs were not identical across repeats at either setting, so 0.0 does not give full determinism. |

Limits: the confidence gate is a backstop for outages, not part of normal decisions. The tool timeout is untested against a real system.
The temperature result rests on 30 runs.

### Decomposing the improvement (test set)

| Step | Simulator | Policy | Fraud missed | Legitimate flagged |
|---|---|---|---|---|
| Starting point (previous data, not re-measured) | original | v2 (A,B,C,D) | 72.9% | 0% |
| Simulator change only (previous data, not re-measured) | takeover model | v2 (A,B,C,D) | 38.8% | 0% |
| Add night-time and new-merchant signals (after timing fix) | takeover model | v4 (A,B,D,E,F) | **21.9%** | **5.4%** |

About half the drop in misses comes from the simulator change and the rest from the new signals. The simulator change is
not a policy improvement. It changed what fraud looks like.

### Policy comparison (test, 572 alerts)

| Metric | v1 (baseline) | v2 | v4 (active) |
|---|---|---|---|
| Triage accuracy (3-class) | 0.776 | 0.832 | 0.778 |
| Fraud missed (FN), of 105 | 41 (39.0%) | 40 (38.1%) | 23 (21.9%) |
| Legitimate flagged (FP), of 371 | 0 (0.0%) | 0 (0.0%) | 20 (5.4%) |
| Decline precision | 0.854 | 0.900 | 0.643 |
| Escalation precision | 0.593 | 0.636 | 0.460 |
| Escalation share | 9.4% | 26.4% | 15.2% |

**The trade-off is real.** v4 misses 23 of 105 frauds against 40 for v2, but it flags one legitimate alert in eighteen
(5.4%), and its automatic declines are right about two thirds of the time (0.64). Triage accuracy is still below v2
(0.778 against 0.832) because of those false positives. Whether v4 is the better system depends on the cost ratio (see sensitivity below).

### How v4 was chosen (dev only)

- Grid search over weights and cut-offs (648 combinations), offline, using the same `recommend()` code the agent uses.
- Constraints, all written down before the search: escalation at most 35% of alerts, at least 50% of automatic declines correct,
  escalate strictly below decline, and at most 15% of legitimate alerts flagged (the analyst budget, an assumption).
- Objective: 5 missed frauds weighed against 1 wasted review.
- v4 weights on dev: A=2, B=2, C=0, D=1, E=1, F=1. Cut-offs: decline at 4, escalate at 3.
- The new-merchant signal (E) was dropped to weight 0 in an earlier search, then weighted 1 once the FP budget was
  a constraint, so E's contribution depends on the search constraints.

### Cost-ratio sensitivity (test)

| Miss-to-false-alarm cost ratio | Fraud missed | Legitimate flagged | Triage accuracy |
|---|---|---|---|
| 1:1 | 38.1% | 0.0% | 0.809 |
| 5:1 (chosen) | 21.9% | 5.4% | 0.778 |
| 10:1 and 20:1 | 21.9% | 5.4% | 0.778 |

Above 5:1 the choice does not change because the FP budget binds. A larger budget would allow lower misses at higher ratios.
That is the next decision for the business, not for the code.

### Why the policy looks the way it does

- **Grid search on dev** (72 weight and cut-off combinations, offline on the same `recommend()` code), with two constraints:
  escalation at most 35% of alerts, and at least 50% of automatic declines correct.
- Without the constraints the cheapest policy is "escalate everything", or "decline legitimate card-not-present alerts".
- **Cost-ratio sensitivity** (1, 5, 10, and 20 missed frauds per wasted review) chose the same policy every time. The
  two constraints, not the cost ratio, decide the outcome here. A different escalation cap would change the result.
- **Confidence gate:** 0.75. A device outage gives confidence 0.75 and does not force escalation. A gate of 0.8 escalates
  every alert during a device outage (100% escalation on dev), which overloads analysts.

### Retrieval (held-out sets)

Four held-out sets were written before scoring (`synthetic_data/heldout_retrieval.json`, `_2`, `_3`, `_4`). Production
retrieval is BM25 with a polarity rule for amount and threshold clauses (`PolicyIndex`, see below).

| Set | Policy top-1 | Policy recall@3 | Precedent top-1 family |
|---|---|---|---|
| Held-out 1 (16 policy, 6 precedent) | 0.875 | 1.00 | 0.67 (4/6) |
| Held-out 2 (16 policy, 8 precedent) | 0.875 | 1.00 | 1.00 (8/8) |
| Held-out 3 (16 policy, 8 precedent) | 0.81 | 1.00 | 1.00 (8/8) |
| Held-out 4 (16 policy, 8 precedent), not used for any design decision | 0.81 | 0.94 | 1.00 (8/8) |
| Old golden set (contaminated, regression check only) | 1.00 | 1.00 | 1.00 |

**Precedent corpus fixed.** The 90 precedent notes had only 9 distinct texts, so precedent scores were measuring nine strings.
They are now composed from 18 situations and 12 actions (50 distinct texts drawn). Decisions did not change: the test metrics for
v1, v2 and v4 are identical, and the ten-seed check reproduces exactly.

A fifth held-out set (`synthetic_data/heldout_retrieval_5.json`, 16 policy and 8 precedent queries) was written and
frozen before it was scored, and scored once. The results over all five sets (118 queries) are:

| Method | Policy (80) | Precedent (38) | Total (118) |
|---|---|---|---|
| BM25 with polarity (production) | 65 | 33 | **98 (83%)** |
| all-MiniLM-L6-v2 | 63 | 32 | 95 (81%) |
| bge-small-en-v1.5 | 64 | 35 | 99 (84%) |
| bge-base-en-v1.5 | 61 | 31 | 92 (78%) |

The tie is not broken. bge-small is one query ahead, and BM25's 95% margin is about ±7 points, so the difference is within
noise. On set 5 alone, MiniLM was the best policy retriever (13 of 16, against BM25's 11). BM25 stays in production for four
reasons: it is no less accurate than the dense models on this data, it is deterministic, it needs no model download, and each
ranking can be traced to matched terms. Two caveats apply. The polarity rule exists only for BM25, so the comparison is not
like for like. A gap of one or two queries needs a much larger set (roughly 300 or more queries) to separate the methods.

Harness notes: the scorer's card-not-present filter was replaced by a per-query channel (set 2, POL-3.1(b) is card-present).
Precedent labels come from the template each note was drawn from. Neither change affected any production decision.

**Polarity rule.** Amount clauses POL-2.2(a) (triggers at three times) and POL-2.2(b) (does not trigger below it) share almost
every word, so lexical scoring swapped them. A query containing a cue (negative: below, under, less, only, modest, slight, without;
positive: above, over, more, least, times, triple, far) is matched on polarity: matching clauses ×1.25, opposite ×0.8. Queries
without a cue are unchanged. Result: amount-clause swaps are fixed on sets 1 and 2. Set 3 has one new miss, where "fewer than
three earlier transactions" carries a negative cue it does not mean. I did not remove the cue after seeing that, to avoid tuning
on the test set.

**The golden set is not a clean held-out test.** It was tuned after seeing its misses: a synonym mapping that expanded
"new" to "untrusted" (a real defect, now removed) and synonyms for "balance" and "details". Treat its numbers as a regression
check only.

Also fixed in this round: the clause that defines each signal is now always part of the evidence when the signal fires,
so a rule behind a recommendation no longer depends on retrieval.

### Embedding comparison (production choice, decided on set 4)

Same indexes, channel filter and score cut-off for every method (`scripts/embedding_eval.py`). Correct out of the query counts.
Set 4 is the only set not used for any design decision (polarity rule was designed with sets 1–3 in view).

| Method | Policy, set 4 (16) | Precedent, set 4 (8) | Policy, sets 1–3 (48) | Precedent, sets 1–3 (22) |
|---|---|---|---|---|
| BM25 with polarity (production) | 13 | 7 | 41 | 19 |
| all-MiniLM-L6-v2 | 15 | 7 | 35 | 18 |
| bge-small-en-v1.5 | 15 | 8 | 37 | 21 |
| bge-base-en-v1.5 | 13 | 6 | 37 | 19 |

**Decision: production stays BM25.** After the timing fix, the table above is regenerated from the current heldout sets. On
set 4 the dense models are level or ahead by up to two queries, and across sets 1–3 bge-small leads by two policy queries and two
precedent queries. These differences are within noise at this size. The dense models also do not get the polarity rule, so the comparison is not like for like. Switching would
need a larger untouched set and the same polarity handling for the dense models.

### Decision quality: a signal-pattern table (tested, not adopted)

Could decisions be improved without new signals? The misses are not one signal away. Missed frauds mostly fire the
combinations C+D+E (8), E+F (5) and C+E (3), and the C+D+E+F pattern is mostly legitimate (35 legitimate against 11 fraud).
Column C has weight 0 in v4, so it is ignored there. An additive score cannot express these combinations.

`scripts/pattern_policy.py` fits a lookup table over the 64 signal patterns on dev, with the threshold chosen on dev under the
same constraints as v4 (false-alarm budget, escalation cap, decline precision floor), then scores the test split for ten seeds:

| Policy (test, ten seeds, mean ± SD) | Fraud missed | False alarms | Weighted cost | Seeds over the 15% false-alarm budget |
|---|---|---|---|---|
| v4 (current) | 0.230 ± 0.032 | 0.107 ± 0.025 | 154 ± 18 | 0 |
| Pattern table, minimum 5 dev alerts per pattern | 0.188 ± 0.059 | 0.104 ± 0.051 | 132 ± 23 | 2 (17.2%, 17.8% on test) |
| Pattern table, minimum 20 dev alerts per pattern | 0.251 ± 0.041 | 0.083 ± 0.053 | 156 ± 17 | 1 (16.8%) |

The minimum-5 table is cheaper on average, but its false-alarm rate is unstable across seeds and two seeds fail the gate. The
minimum-20 version gives no cost gain (156 against 154). **Not adopted.** The cost gain is real on average, but the table is fitted to a simulator and
its false-alarm rate does not hold up across seeds. Reaching a better decision needs better information, not a different way of
combining the same six signals.

### Multi-seed robustness (no re-tuning)

Each seed generates a new database. v1, v2 and v4 are scored on each seed's test split with the configuration unchanged
(v4 was tuned on seed 42 only). `scripts/multi_seed.py`, mean ± SD over ten seeds (42, 7, 101, 2026, 9001, 11, 12, 13, 14, 15):

| Version | Triage accuracy | Fraud missed | False alarms | Weighted cost |
|---|---|---|---|---|
| v1 | 0.803 ± 0.016 | 0.409 ± 0.034 | 0.000 (every seed) | 203 ± 20 |
| v2 | 0.841 ± 0.015 | 0.377 ± 0.042 | 0.000 (every seed) | 187 ± 20 |
| v4 | 0.768 ± 0.020 | 0.230 ± 0.032 | 0.107 ± 0.025 (range 0.054 to 0.135) | 154 ± 18 |

The direction holds on every seed: v4 misses fewer frauds and costs less, and pays with more false alarms. Its false-alarm
rate stays under the 15% budget on all ten seeds. The worst seed (13.5%) is 1.5 points below the limit, so the budget is
met on this simulator but with little margin. Seed 42 is the one v4 was tuned on and has the lowest false-alarm rate (5.4%),
so the ten-seed mean (10.7%) is the fairer figure to quote.

## Loop engineering (bounded loops from the architecture diagram)

Every loop has a fixed maximum and a logged outcome. None of them can change a decision by itself.

| Loop | Limit (config.json `loops`) | What it does | Where it is recorded |
|---|---|---|---|
| Brief repair (self-healing) | 2 rewrites per model, then the other model, then template | If the grounding check rejects a brief, the reason is sent back and the model rewrites. Wording only | `brief_attempts`, `repair_cycles_used` |
| Review (rejection) | 3 rounds, then senior escalation | Analyst accepts, rejects with a comment (sent back as wording guidance), or overrides | `state/reviews.jsonl` |
| Learning (feedback) | at least 30 final reviews; override rate above 0.10 | Re-tunes on dev only. A candidate is kept only if its dev cost is strictly lower and it passes the gate | `reports/learn_loop.json` |
| Gated promotion and rollback | FP budget 0.15 | Candidate promoted only if the gate passes; rolled back automatically otherwise | `state/version_history.jsonl` |

Results so far:
- **Repair loop, live (8 dev alerts, real models, twice each):** the repair loop fired on 2 of the 16 runs (1 and 2 rewrites). Every
  brief passed the grounding check. The recommendation was the same with and without a wording request on all 8 alerts.
  Whether the wording request changes the text was not measured.
- **Review loop (200 dev alerts, simulated analyst at 10% error):** 129 accepted, 71 overridden. Simulated, see Limitation 7.
- **Learning loop on those reviews (regenerated after the timing fix):** `run_reviews.py --n 200 --error-rate 0.10` gives
  200 simulated reviews of v4, with 62 overrides (31%). By default the loop counts only human reviews, and there are none, so it
  takes no action. With `--allow-simulated` the override rate exceeds the 10% trigger, the re-tune runs, and no dev policy beats
  v4 (dev cost 234 for both), so it proposes nothing and v4 stays active. This shows the mechanism only. The reviews are simulated.
- **Gate, dry run on dev (`rollout_gate.py <candidate> --dry-run --against <baseline>`):** v4 vs v2 PROMOTE (FN 0.368 to 0.258, FP 0.000
  to 0.060, within budget); v3 vs v4 ROLLBACK (FP 0.839 exceeds 0.15). No state is changed.

## Production readiness (what runs before and during use)

| Piece | What it does | Where |
|---|---|---|
| Input contract | Checks every transaction record: ID formats, positive amount with a ceiling, ISO-8601 UTC time, channel enum, USD only, and no 13–19 digit card number in any field, spaced or not. Rejects with a reason; never repairs. The 2,000-row sample from the database passes. | `src/fraud_copilot/ingest.py`, `scripts/validate_feed.py` |
| Monitor | Runs a window of alerts and checks escalation share, fallback rate, tool error rate, refused calls, p95 latency, signal drift against the dev baseline, and analyst override rate. Each check is OK, ALERT, or no data. It reports and never changes a decision. | `src/fraud_copilot/monitor.py`, `scripts/monitor.py` |
| Log hygiene | Tested: the tool audit log contains no names, card tokens, card numbers, or memo text. | `tests/test_core.py` |

Thresholds are in `config.json` under `monitoring`. Latency checks in the monitor measure the pipeline in template mode, so
they do not include model latency. The monitor needs a real window of reviews before its override check means anything.

## Limitations (stated so the demo is not oversold)

1. **Fraud still missed.** About a quarter of test fraud (28 of 103) is missed at the chosen policy. Checked against the missed
   alerts: 79% are at a merchant the customer had not used (E), but only 36% are at night (F). Caught fraud is 76% night-time.
   So the policy catches night-time takeovers and misses daytime ones. New merchants alone are weak evidence: half of all
   legitimate alerts carry E, and 73% of the legitimate alerts the policy flags do. Part of that is the data-window issue above.
2. **The simulator was changed to make fraud more detectable.** Gains are relative to the simulator's fraud model. They show the
   design works if fraud looks like the modelled pattern, not that real fraud will be caught.
3. **Labels come from a rubric written by the same team.** Accuracy measures how well the agent recovers that rubric, not real-world fraud performance.
4. **Retrieval is small-sample.** Four held-out sets of 16 policy and 6–8 precedent queries. On the untouched set, the dense models are ahead by one to two queries, which is not enough to switch. A hosted embedding API was blocked by this account's guardrails.
5. **The confidence gate acts on one optional source (device).** A missing critical source (profile, history, merchant) goes to rules triage.
6. **Investigator time saved is an assumption**, not a measurement.
7. **Loop evidence is simulated.** The review loop was run with a simulated analyst that knows the label. Every review is tagged `source: simulated`, and the learning loop ignores non-human reviews unless `--allow-simulated` is given. The 35% override rate reflects v4's own error plus the simulated analyst's error, not real analyst disagreement.
8. **Red-team coverage is sampled.** Seven cases across the five required categories, one payload style each. The merchant name is now sanitised and kept out of the trusted block, which the test checks. The recommendation check alone cannot catch an injection, because the policy sets the recommendation. Adaptive, multilingual or split payloads are not tested.
9. **Repository.** The project is a local git repository with the learner's commits. The public GitHub push is the learner's step; the copilot work has not pushed anything. Changes since the last commit are uncommitted.
10. **Unrehearsed demo.** The demo runs as scripts, but it has not been timed or rehearsed as a live 15–20 minute presentation.

## Repository layout

```
config.json                 all hyperparameters, versions, cost weights, constraints
synthetic_data/
  schema.sql                table definitions (SQLite)
  generate_data.py          seeded generator; ground-truth rubric in its docstring
  golden_retrieval.json     old retrieval set (contaminated, regression check only)
  heldout_retrieval.json    held-out retrieval set 1 (written before scoring)
  heldout_retrieval_2.json  held-out retrieval set 2 (written before scoring)
src/fraud_copilot/
  agent.py                  bounded agent loop, brief writing, grounding check
  tools.py                  scoped, read-only, timed, audited tool layer
  retrieval.py              two BM25 indexes, redaction, synonym map
  policies.py               deterministic recommendation (single source of truth)
  llm.py                    OpenRouter adapter and model router
  versions.py               version registry, rollback, regression gate
scripts/
  verify_data.py          checks the database against schema.sql and re-derives the labels
  rollout_gate.py         candidate promotion with automatic rollback on regression
  embedding_eval.py       BM25 vs local dense embedding models on all query sets
  heldout_retrieval.py    scores the held-out sets and the old golden set
  multi_seed.py           v1, v2, v4 on ten simulator seeds, no re-tuning
  run_reviews.py          simulated analyst reviews through the review loop
  learn_loop.py           learning loop: re-tune only on evidence, promote only through the gate
  pattern_policy.py       signal-pattern lookup table, dev-fitted, tested across seeds (not adopted)
  validate_feed.py        input contract applied to a transaction feed file
  run_eval.py               KPIs, dev grid search, test evaluation, latency
  redteam.py                five attack categories (seven cases), live
  demo.py                   versions, rollback, fallback, router
src/fraud_copilot/review.py       review loop (accept, reject, override; max 3 cycles)
tests/test_core.py          unit tests for scope, grounding, rules, determinism, loops, input contract, monitor, log hygiene
  ingest.py                input contract for transaction feeds
  monitor.py               production health checks
reports/                    generated results (see above)
PLAN.md                     Plan Mode decisions and what changed them
docs/DEMO_RUNBOOK.md        timed 15 to 20 minute demo plan with the commands for each step
```

## Configuration

Edit `config.json`. The active version is set by `active_version`, or by `state/active_version.json` once a rollback has
occurred. Set `OPENROUTER_API_KEY` in `.env` (see `.env.example`). Never commit `.env`.
