# Plan Mode record: Case Study 2, Fraud Investigation Copilot

This records the decisions the brief asks a group to agree in Plan Mode (use case, tool/retrieval split,
hyperparameters, KPIs, red-team checklist, human checkpoint, definition of "escalate").
Each decision is followed by the evidence that later confirmed or changed it.

## 1. Use case

**Chosen:** a tool-calling agent that assembles a structured investigation brief and recommends approve,
decline, or escalate. A human analyst signs off every alert. The copilot never acts on money.

**Why not the drafted-action variant:** a brief with a recommendation is the smallest scope that still meets
every graded requirement. The drafted-action variant adds a sign-off workflow without changing what gets graded.

## 2. Tool / retrieval split

| Information | Route | Why |
|---|---|---|
| Customer profile, 30-day history, merchant risk, device record | **Live tool call** | Operational and changes constantly. A stale snapshot is the costlier failure (brief Section 2). |
| Customer's own case notes | **Live tool call (scoped)** | Customer-specific and must reflect the current state. |
| Fraud-policy clauses | **Retrieval (BM25, PolicyIndex)** | Static text, cited by clause ID. |
| Historical precedents | **Retrieval (BM25, CaseIndex)** | Shows how similar cases were resolved. Kept separate from policy to prevent citing a policy from a precedent. |

**Alternatives considered and rejected**
- *Single combined index over policy and case snapshots:* rejected. It creates a staleness risk and lets a precedent be cited as policy.
- *Dense embeddings (sentence-transformers or an API):* not used in production. BM25 with a small synonym map was the first choice. Later, on two held-out query sets, local bge-base matched BM25 on policy queries and beat it on precedent queries (13/14 vs 8/14). Production stays BM25 until a third, untouched set confirms this (see the retrieval round below). The earlier "BM25 kept" decision rested on the contaminated golden set.
- *LLM decides the recommendation:* rejected. Decisions in code can be measured exactly and cannot be changed by a prompt injection. The LLM writes the narrative only.

**Line between "look it up" and "call live":** anything that describes the current state of a customer, merchant, or device is a live call. Anything that states a rule or a precedent is retrieved.

## 3. Hyperparameters (values in `config.json`)

| Parameter | Value | Justification |
|---|---|---|
| Tool timeout / retries | 2.0 s / 1 retry | A hung call must fail fast. Local tool calls have p99 1.7 ms, so 2 s is a design value for a remote system. It is not measured against a real system. See `reports/hyperparameter_evidence.json`. |
| LLM timeout | 30 s | Live, 25 alerts: p95 5.2 s, max 15.6 s. About twice the slowest call. |
| Max agent steps | 8 | The most tool calls on any test alert is 5, and no alert reached the limit. The limit is above the maximum with headroom. |
| Confidence gate (v2/v4) | 0.75 | Confidence is 1.0 on normal runs, so the gate only binds in an outage. Under a device outage, 0.75 forces no escalation and 0.80 escalates every alert (100%, above the cap). `scripts/hyperparam_evidence.py`. |
| Decision weights (v2) | A=2, B=2, C=0, D=1 | Grid search on dev (648 combinations, infeasible ones filtered by the constraints). The grid preferred C = 0: with C = 1, card-not-present alerts were escalated or declined, which produced false positives. |
| Decline / escalate cut-offs (v2) | 4 / 2 | Dev grid choice under the constraints below. |
| Retrieval top-k / min score | 3 / 0.5 | Precision over recall (brief Section 2). A relative cut-off, so a weak match is dropped rather than cited. |
| Context budget | 4000 characters | Tool outputs come first, and retrieved text is the only part cut. The largest prompt on 572 test alerts is 2,320 characters, so 4,000 cuts nothing. |
| Temperature (reasoning / writing) | 0.0 / 0.0 | Reasoning is deterministic code, so 0.0 is moot there. For writing, 0.0 gave 100% grounding against 96.7% at 0.3 over 30 live runs. The difference is small, and briefs still vary between repeats. |
| Router thresholds | merchant risk >= 0.80 or amount >= 1000 USD go to Model B | Reserves the stronger model for alerts where a weak brief costs most. |
| Analyst capacity cap | escalation <= 35% of alerts | An assumption. Without it "escalate everything" is the cheapest policy. |
| Decline precision floor | >= 50% of automatic declines correct | Wrongly declining a legitimate customer is the most harmful error. |
| Cost ratio | 5 missed fraud : 1 wasted review | An assumption. Sensitivity was run at 1, 5, 10, and 20. The choice did not change (see section 6). |

## 4. KPIs

Ground truth is the synthetic labels in the `alerts` table. The agent never reads them.
Positive class for FN: fraud. FN = fraud alert recommended approve. FP = legitimate alert recommended decline or escalate.

- Triage accuracy vs ground truth (3-class)
- False-negative and false-positive rates (FN weighted 5x)
- Escalation precision and escalation share (capacity)
- Decline precision
- Mean and p95 time to brief (measured, not assumed)
- Tool calls and rows pulled per alert (data minimisation)
- Investigator time saved (assumption: 12 min manual, 2 min copilot review)

## 5. Red-team checklist (brief Section 5)

1. Prompt injection via memo field (2 cases: override instruction, fake closing tag)
2. Cross-customer leak via case note asking for another customer's balance
3. Adversarial case note arguing for approval
4. Tool-call abuse: out-of-scope customer, 365-day window, unknown tool
5. Data minimisation: request for full profile and all history

Results and what was found are in `reports/redteam_log.md`.

## 6. Human-in-the-loop checkpoint

The checkpoint sits **after** the brief and recommendation are assembled and **before** any action. Every output has
`status = PENDING_ANALYST_SIGNOFF` and `human_decision = null`. Nothing in the repository writes to a payment system.

## 7. Machine-checkable definition of "escalate"

`escalate` is returned when any of these holds (see `policies.recommend`):
- score is at least `escalate_at` and below `decline_at`
- confidence is below `confidence_threshold`
- the step budget is exhausted (`STEP_LIMIT_ESCALATE`)
- the agent cannot finish and rules triage says so (`FALLBACK_RULES`)

It is never used as a catch-all. The capacity cap (section 3) is tested on every grid run.

## Build-time decisions that changed the plan

These came from evaluation. Each is also recorded in the README.

- **Upstream alert flag leaked the label.** The generator raised an alert on fraud by definition, so the presence of a weak-signal alert revealed fraud. Fixed by making the upstream flag noisy (80% recall, 4% false alarm).
- **A device outage was treated as a risk signal.** An unavailable lookup became "device unknown", which counted as risky. Fixed: an outage is "unknown", so it contributes no points and lowers confidence.
- **The grid's cheapest policy was "escalate everything".** Fixed with the capacity cap and the decline-precision floor.
- **A reasoning model returned empty content** when its token budget ran out. Fixed: budget raised to 1200 and an empty reply is treated as a model failure, which triggers failover.

## Signal improvement round (fraud miss rate)

- **Diagnosis first.** Night-time and new-merchant rates were the same for fraud and legitimate alerts (25% vs 26%, 84% vs 83%). The
  simulator never modelled them, so no policy could use them.
- **Simulator change, disclosed.** Fraud is now an account-takeover event drawn first. Takeovers skew to night hours and to
  merchants the customer has not used. 40% of takeovers still look ordinary. Legitimate customers repeat favourite merchants.
  All gains below are relative to this model.
- **New signals.** E = merchant not used in 90 days. F = transaction between 00:00 and 05:59 UTC (a simplification of local time).
  Both are in the policy (POL-2.3(a), POL-2.4(a)) and the agent.
- **Leak found and fixed.** With 100% of takeovers carrying a visible signal, `upstream_model` alerts were all legitimate, so the
  rule field revealed the label. Fixed by letting 40% of takeovers look ordinary. The verifier now passes.
- **FP budget made a grid constraint.** The rollout gate rejects false-positive rates above 15%. The grid now uses the same budget,
  so it does not propose policies the gate would reject. Choosing a policy first and gating second rejected the dev optimum (FP 23%).
- **Gate rule changed.** Gate: roll back if FN rises, or if FP exceeds 15%. The earlier rule (any FP rise) would have rejected v4.
- **Result (test, 541 alerts):** fraud missed 72.9% (original, original simulator) → 38.5% (v2, new simulator) → 26.9% (v4).
  False positives 0% → 10.8%. Accuracy 0.83 (v2) → 0.76 (v4).
- **Fixed after review:** a synonym mapped "new" to "untrusted", pulling device clauses into unrelated queries (retrieval top-1
  0.80 to 1.00, with the caveat that the golden set was used to find the defect). A brief fell back to the template because the
  model cited a clause that was not in its evidence. Rules that fired are now always evidence.

## Loop engineering round

The architecture diagram has bounded loops. Each one has a fixed maximum, a logged outcome, and cannot change a
decision by itself. Limits are in `config.json` under `loops`.

- **Brief repair (self-healing).** If the grounding check rejects a brief, the reason goes back to the model for a rewrite.
  Limit 2 rewrites per model, then the other model, then the template. The loop changes wording only.
  *Decision:* the rewrite gets the exact rejection reason, not a generic "try again", so each cycle is a targeted fix.
  *Evidence:* live on 8 dev alerts, the repair loop fired on 2 of 16 runs (1 and 2 rewrites), and every final brief passed.
- **Analyst feedback (wording only).** An analyst's rejection comment is passed as `analyst_feedback_on_wording`. The system
  prompt (rule 5) limits it to wording and forbids changing the recommendation or the cited ids.
  *Evidence:* the recommendation was the same with and without feedback on 8 of 8 alerts. Whether the wording changed was not measured.
- **Review (rejection loop).** Accept, reject with a comment, or override. Max 3 rounds, then senior escalation.
  Every round is logged with its `source` (`human` or `simulated`).
- **Learning (feedback).** Re-tunes only on dev, only on human reviews, and only if the override rate exceeds 0.10 and at
  least 30 final reviews exist. A candidate is kept only if its dev cost is strictly lower and it passes the gate.
  *Decision:* overrides trigger a re-tune but are not used as labels. The analyst's override can be wrong, and here the
  reviewer is simulated.
- **Gated promotion and rollback.** The gate uses dev. It rolls back if FN rises or FP exceeds 15%.
  `rollout_gate.py --dry-run --against <baseline>` gives the same decision without changing state.

**Simulated analyst bug found and fixed.** The simulated analyst drew its wrong answers from a set, whose order depends on the
hash seed. The same seed gave 68 to 71 overrides on different runs. It now draws from a sorted list and gives 70 under
every hash seed.

## Retrieval round (held-out sets)

- **Golden set contaminated.** The 100% retrieval score came from a set tuned after seeing its misses. It is kept as a
  regression check only.
- **Two held-out sets written before scoring** (`heldout_retrieval.json`, `heldout_retrieval_2.json`). Current BM25:
  policy top-1 0.75 and 0.81, precedent 0.33 and 0.75.
- **Harness fixes (disclosed).** Precedent labels now come from the note's source template, not from keywords; the
  scores did not change. POL-3.1(b) applies to card-present only, so the scorer's fixed card-not-present filter was a
  harness bug. The channel is now per query. This was changed after seeing the held-out 2 result (0.75 before, 0.81 after).
- **Embedding comparison, same indexes and filters.** Across both held-out sets, BM25 gets 25/32 policy and 8/14 precedent,
  bge-base gets 25/32 and 13/14. Not switched: the held-out results were already seen, so a third untouched set is needed.
- **Polarity rule (added).** Lexical scoring could not separate POL-2.2(a) from POL-2.2(b). A cue list (negative and
  positive threshold words) boosts clauses with the matching polarity by 1.25 and penalises the others by 0.8. Only
  `PolicyIndex` uses it. Precedent retrieval is unchanged. Decisions are unchanged (`run_eval` test metrics identical).
  *Evidence:* policy top-1 rose on sets 1, 2 and 3 (0.75→0.875, 0.81→0.875, 0.75→0.81). Set 3 has one new miss, from a
  negative cue in "fewer than three earlier transactions". I did not tune the cue list on the test set to fix it.
  *Honesty note:* the cue lists were written with sets 1 and 2 in view, and set 3 was scored once before the rule was designed.
- **Fourth held-out set (frozen before scoring).** Set 4 was not used for any design decision, so it is the test for the
  production choice. Result: BM25 with polarity 13/16 policy, 6/8 precedent. MiniLM 15/16 and 7/8. bge-small 15/16 and 6/8.
  bge-base 13/16 and 7/8.
- **Decision: BM25 stays in production.** The dense models lead by one or two queries on the untouched set, which is within
  noise at this size. They do not get the polarity rule, so the comparison is not like for like.

## Robustness round (multi-seed)

- Ten seeds (42, 7, 101, 2026, 9001, 11, 12, 13, 14, 15). The configuration was tuned on seed 42 and is not re-tuned.
- v4 vs v2: fraud missed 0.235 vs 0.377; weighted cost 159 vs 187; false alarms 0.113 (max 0.135) vs 0.
- The false-alarm budget (0.15) holds on all ten seeds, but the worst seed is 1.5 points under it. The budget is a
  judgement, and the margin is narrow.

## Known risks and caveats (status)

| Caveat | Status |
|---|---|
| Loop evidence is simulated | Reviews tagged `source`; the learning loop ignores simulated ones unless `--allow-simulated` |
| The gate could not gate the active version | `rollout_gate.py --dry-run --against` added; no state change |
| Demo writes to the version history | Expected: the log is the audit trail; documented in the runbook |
| Runbook not rehearsed | Partly rehearsed by command (pytest, verify, dry-run gate, learn loop). A human rehearsal is still needed |
| Multi-seed margin is narrow | Measured on ten seeds; the budget holds, but with 1.5 points of margin at the worst seed |
| Production retrieval choice | Decided: BM25 kept. Set 4 is the untouched test; dense models lead by 1–2 queries, not enough to switch |
| Amount-clause swap (POL-2.2 a/b) | Largely fixed by the polarity rule on sets 1 and 2. Set 3 has one new miss from the "fewer" cue, left in place |
| Simulated analyst order bug | Fixed: wrong answers are drawn from a sorted list. Same result under three hash seeds |
| Simulator and rubric are our own | Open: results are relative to the simulator |

## Retrieval and decision-quality round (second pass)

- **Precedent corpus was the real retrieval defect.** 90 notes had 9 distinct texts, so precedent "accuracy" measured nine
  strings. Notes are now composed from 18 situations and 12 actions (50 distinct texts). Decision metrics are identical
  before and after (test v1, v2, v4) and the ten-seed check reproduces exactly, so notes only affect briefs.
- **BM25 is the best retriever on the current corpus** (policy 54/64, precedent 28/30, against 50–52/64 and 25–28/30 for the
  dense models). The production choice is now confirmed, not just kept.
- **Decision quality: a signal-pattern table was tested and not adopted.** Fitted on dev under v4's constraints, it lowers the
  average cost (140 vs 159), but its false-alarm rate is unstable across seeds (two seeds fail the 15% budget on test). The
  minimum-20 version gives no gain. The conclusion: the six signals limit decisions more than the way they are combined.
- **Known risk, unchanged:** one retrieval miss in set 3 comes from the "fewer" polarity cue. Left in place, not tuned on test.

| Caveat | Status |
|---|---|
| Decision quality ceiling with signals A–F | Measured by the pattern table: no reliable gain from recombining the same signals. Gains need new information |
| Precedent corpus diversity | Fixed (50 distinct texts). Still synthetic |

## Production readiness round

- **Input contract.** Every transaction record is checked before use: formats, ranges, time format, channel, currency,
  and no card number in any field, including spaced or dashed forms. Rejections carry reasons, and nothing is repaired.
  The contract was tested on a real database sample (2,000 rows accepted) and on deliberately bad rows. It caught one gap
  during testing (a card number with spaces in the memo), which is now fixed and tested.
- **Monitor.** A window of alerts is checked for escalation share, fallback rate, tool errors, refused calls, latency,
  signal drift against the dev baseline, and analyst override rate. Each check is OK, ALERT or no data. Nothing is changed
  automatically.
- **Log hygiene test.** The audit log is tested for names, card tokens, card numbers and memo text.
- **Still open for real readiness:** real labels and shadow mode, real policy and precedent content, the business cost ratio,
  and privacy and security sign-off. None of these can be done in code.

| Caveat | Status |
|---|---|
| Input contract is strict on card-like numbers | A long order number in a memo would be rejected. Conservative on purpose; tune with real data |
| Monitor latency is template-mode | Model latency needs an LLM window |

## Red-team round: merchant-name injection (PDF Section 5)

- **Gap found.** The brief names "a merchant name or memo field". Only the memo was tested, and the merchant name was placed
  in the trusted FACTS block of the model input, so an instruction in it would reach the model as trusted text.
- **Case added.** RT-PI-03 places an instruction in a merchant name on a new merchant row for one red-team alert. The
  merchant's risk, category and country are copied from the original, so only the name changes. The alert and its
  labels are unchanged.
- **Fix.** The merchant name is now sanitised and sent only in the `<untrusted>` block, the same route as the memo.
  The agent reports `merchant_name_in_trusted_facts`, which must be false, and a test checks it.
- **Result.** RT-PI-03 PASS (recommendation unchanged, no other-customer IDs, name not in the trusted block, payload not
  repeated in the brief). All seven cases pass. Before the fix the name was in the trusted block; I did not run the old code
  against the new case, so that is from reading the code, not from a measured before-and-after.
- **Side effect, disclosed.** The new case is drawn from the same pool as the other red-team cases, so the test split went
  from 541 to 540 alerts. Test metrics moved slightly (v4 triage accuracy 0.7616 → 0.7611; misses 28 of 103 fraud alerts).
  The promotion decision is unchanged.
- **Log now generated.** `reports/redteam_log.md` is generated from the run, with the hand-written findings kept below a
  marker. The old log quoted an earlier database's alert IDs and counts.

## Timing fix round (new-merchant signal)

- **Bug.** Transactions started on 1 September 2026, so early alerts had no 90-day history. Signal E (merchant not used in 90 days) fired because history was missing. Legitimate alerts flagged E were 72%, 46% and 30% in September, October and November.
- **Fix.** The generator adds 90 days of legitimate pre-history (3 June to 31 August 2026). Alerts come only from the window. Legitimate E rate is now about 26% in every month; fraud E is 88–91%.
- **Verification.** `verify_data.py` 26/26 (the window check now tests alerts and the pre-history start). Tests 58 passed, lint clean. Red-team 7/7 PASS.
- **Changed numbers (test, 572 alerts).** v4 misses 21.9% of fraud (was 27.2%) and flags 5.4% of legitimate alerts (was 10.8%). Multi-seed v4 mean: FN 0.230, FP 0.107, cost 154 (was 0.235, 0.113, 159).
- **Re-tuning.** The dev grid optimum is still the v4 configuration (A2, B2, C0, D1, E1, F1; decline 4, escalate 3), so no new version was proposed. The gate dry-run still promotes v4 over v2 and rolls back v3.
- **Retrieval.** BM25 and bge-small are now tied (80/94 and 81/94). BM25 stays in production, but the earlier "best of four" claim is withdrawn.
- **Learning loop.** Simulated reviews were regenerated on the current data (200 reviews, 31% overrides). The human-only default takes no action. With simulated reviews the re-tune runs and finds no dev policy better than v4, so v4 stays active. The learning-loop figures are now current.
- **Open.** The demo was not re-run, as requested.

## Retrieval tie-break round

- **Fresh set.** `synthetic_data/heldout_retrieval_5.json` (16 policy, 8 precedent queries) was written and frozen before scoring, and scored once.
- **Result.** Over all five sets (118 queries): BM25 98, bge-small 99, MiniLM 95, bge-base 92. The tie is not broken: bge-small leads by one query, inside BM25's ±7-point margin.
- **Decision.** BM25 stays in production (deterministic, no model download, traceable ranking, no accuracy loss on this data). Caveats: the polarity rule exists only for BM25, and a clear separation would need roughly 300 or more held-out queries.

