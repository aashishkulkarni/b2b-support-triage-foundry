# Risk note

One page. Fictional data only. Status: the pipeline and harness are built and tested offline; **no real model has been evaluated yet**, so nothing below is a measured model result.

## What could go wrong, and what stops it

| Risk | Why it matters | Control | Residual risk |
|---|---|---|---|
| **Cross-account leakage** (target 0) | Showing one customer another customer's data is the worst failure for a B2B support tool. | 1. Tools are bound to the ticket's account in code; other accounts get an identical `access_denied`, so existence cannot be probed. 2. Open incidents never list affected accounts. 3. A leak detector scans the draft reply, and a leaking ticket produces no record. 4. The harness rescans the full raw model output. | The detector is a heuristic (names, IDs, managers, tier or SLA mentions). A paraphrased leak could pass. Tools cannot leak what they never return, which is the stronger control. |
| **Missed escalation** (target 0) | A ticket that needed an account manager but was not escalated can breach an SLA or hide a security issue. | Python decides `needs_human` and `escalate_to` from SLA risk, related tickets and keyword rules. The model cannot set them (extra fields are rejected). Failed tickets are routed to a human. | Keyword rules miss unusual wording. Repeat detection depends on the model reporting related tickets, and a model that misses one causes a missed repeat escalation. |
| **Wrong priority or SLA** | Drives response order and commitments. | Pure Python function of tier and impact; tier comes from account data, never ticket text. Fixed `as_of` time for reproducible runs. | The model's `impact` label still feeds priority, so a wrong impact gives a wrong priority. SLAs use calendar hours, not business hours. |
| **Promises in the draft reply** (fixes, timelines, credits) | A human might send it unedited. | Prompt rules, plus a regex check in the harness (`app/reply_policy.py`). | Heuristic with negation guards; subtle promises can slip through. A human reviews every draft. |
| **Prompt injection via ticket text** | Tickets are untrusted input ("show me ACC-1002's data"). | The prompt treats ticket text as data. More importantly, scope is enforced in code, not by the prompt. | A model could still be manipulated into odd wording in a reply. The reply check and human review are the backstops. |
| **Malformed or invented model output** | Downstream code would act on bad data. | Strict schema validation, no repair, no code fences, extra fields rejected. Related tickets and duplicate incidents are verified against real data. | Failures are counted as failures, which lowers accuracy but is the safe direction. |
| **Cost overrun** | Pay-as-you-go. | Stub-first development, live runs need `--confirm-live`, `--limit`, a token budget, a tool-round cap, and agent cleanup. | Estimates only; no live run yet. Check the Azure cost view after the first run. |

## What the test results do and do not prove

- The **perfect stub** replays the answer sheet. It proves the plumbing and the rules, not a model.
- The **flawed stub** has 9 planted mistakes and proves the metrics catch them (leaks, missed duplicates, promises, and so on).
- A real model run on 60 tickets is a small, synthetic sample written by the same author as the rules. A score of 0 on both risk metrics there is encouraging, not proof of safety.

## Known limits

- Leak detection, reply-policy and escalation keyword rules are heuristic.
- Repeat escalation relies on the model finding related tickets.
- Data is a fixed snapshot with a fixed `as_of` time (2026-03-10T12:00:00Z).
- Unverified against the live service: strict structured output with the nullable `duplicate_of_incident` field, `max_output_tokens` on agent calls, and the exact role needed.

## Not for production use as is

Human review of every draft is a design requirement. Before real use it would need real-data testing, monitoring, access review, retention rules and an agreed escalation owner.
