# Demo evidence: Case Study 2

## 1. Versions: v2 vs v4 on the same alerts

v2: merchant, amount, channel, device. v4: adds night-time and new-merchant signals.

Alerts sampled: 200. Recommendation differs between v2 and v4 on 54.
- ALT-0870: v2 -> **escalate**, v4 -> **decline**
- ALT-0871: v2 -> **approve**, v4 -> **escalate**
- ALT-0874: v2 -> **escalate**, v4 -> **decline**
- ALT-0877: v2 -> **escalate**, v4 -> **decline**
- ALT-0880: v2 -> **escalate**, v4 -> **decline**
- ALT-0881: v2 -> **escalate**, v4 -> **decline**

## 2. Live rollback: v4 -> v2

Active version: **v4**
Rollback logged: `v4 -> v2` (demo: rollback v4 -> v2 (operator-triggered))
Active version now: **v2**. Recommendations that changed: **54** of 200.
- ALT-0870: decline -> escalate
- ALT-0871: escalate -> approve
- ALT-0874: decline -> escalate
- ALT-0877: decline -> escalate
- ALT-0880: decline -> escalate
- ALT-0881: decline -> escalate

Restored active version to v4.

## 3. Fallback paths (failures injected, not described)

Alert used: ALT-0861 (v4). Recommendation must stay the same unless the scenario removes evidence.

| Scenario | Injected | Recommendation | Status | Brief writer | Wall time (s) |
|---|---|---|---|---|---|
| baseline, all healthy | none | decline | PENDING_ANALYST_SIGNOFF | model_B | 2.53 |
| both models down | ['llm:A', 'llm:B'] | decline | PENDING_ANALYST_SIGNOFF | template_fallback | 0.01 |
| routed model down (A) | ['llm:A'] | decline | PENDING_ANALYST_SIGNOFF | model_B | 2.74 |
| device lookup down (optional source) | ['get_device'] | decline | PENDING_ANALYST_SIGNOFF | model_B | 2.68 |
| merchant lookup hangs (timeout + retries) | ['slow:get_merchant'] | escalate | FALLBACK_RULES | none | 4.01 |
| policy retriever down | ['retrieval'] | escalate | FALLBACK_RULES | none | 0.01 |
| step budget of 2 exhausted | none | escalate | STEP_LIMIT_ESCALATE | none | 0.01 |

- **baseline, all healthy**: A: merchant risk score >= 0.80 (POL-2.1(a)); B: amount 9.67x prior median (POL-2.2(a))
- **both models down**: A: merchant risk score >= 0.80 (POL-2.1(a)); B: amount 9.67x prior median (POL-2.2(a))
- **routed model down (A)**: A: merchant risk score >= 0.80 (POL-2.1(a)); B: amount 9.67x prior median (POL-2.2(a))
- **device lookup down (optional source)**: A: merchant risk score >= 0.80 (POL-2.1(a)); B: amount 9.67x prior median (POL-2.2(a))
- **merchant lookup hangs (timeout + retries)**: fallback: required data missing; get_merchant timed out after 2.0s
- **policy retriever down**: fallback: high-risk merchant; policy retriever unavailable (simulated outage)
- **step budget of 2 exhausted**: exceeded 2 steps

## 4. Model router simulation

Policy: merchant risk >= 0.80 or amount >= 1000 USD -> Model B (stronger). Otherwise Model A.

Across 572 test alerts: Model A = **482**, Model B = **90**.

Live calls (one per routed model, plus one forced failover):

- ALT-0861: routed to **B**, brief written by `model_B`, grounding pass (merchant risk 0.8962 >= 0.8)
- ALT-0862: routed to **A**, brief written by `model_A`, grounding pass (routine alert)
- ALT-0863: routed to **A**, brief written by `model_A`, grounding pass (routine alert)
- ALT-0861: routed to **B (forced down)**, brief written by `model_A`, grounding pass (merchant risk 0.8962 >= 0.8)

