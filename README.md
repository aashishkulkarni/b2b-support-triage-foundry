# b2b-support-triage-foundry

B2B support ticket triage prototype on Microsoft Foundry and Python. Classifies tickets, checks account data via tools, and drafts replies for human review, with priority, SLA and escalation calculated in code. Tested on fictional data for cross-account leakage and missed escalations.

> **Status:** Phase 1 in progress. Steps 1 (data) and 2 (scoped tools) are done. The remaining steps are listed under [Build plan](#build-plan). Values marked *initial* (such as the priority matrix) are proposals that get finalised and tested in the step noted.

> **Fictional data only.** Every account, person, ticket and incident in this project is invented. It does not reference any real company, product, customer or internal system.

## Purpose

A personal portfolio prototype that demonstrates AI solution design: using a language model where it is strong (reading and writing text) and keeping the decisions that must be correct and auditable (priority, SLA, escalation, data access) in deterministic Python.

## What it does

A batch pipeline reads incoming support tickets from B2B customers (business accounts, not individuals). For each ticket it:

1. Classifies the ticket into a category and an impact level.
2. Looks up the account's contract tier, SLA hours, account manager and recent ticket history through Python tools.
3. Checks known open incidents for duplicates.
4. Drafts a reply for a human to review.
5. Returns structured JSON that Python validates.

## Who decides what

| Decision | Owner |
|---|---|
| Category | Model |
| Impact | Model |
| Missing information | Model |
| Draft reply | Model |
| Related tickets and duplicate detection | Model, using tool results |
| Contract tier, SLA hours, account manager | Data, read through Python tools |
| Priority (P1-P4) | Python |
| SLA deadline and SLA-at-risk | Python |
| `needs_human` and `escalate_to` | Python |
| Schema validation | Python |

The model never decides priority or SLA. It influences priority only through its validated `impact` label.

## Architecture

```mermaid
flowchart TD
    ticket[Ticket: account_id, created_at, subject, body] --> pipeline[Pipeline]
    pipeline --> client[ModelClient interface]
    client --> stub[StubClient: no Azure]
    client --> foundry[FoundryClient: Foundry agent]
    foundry <-->|tool calls| tools[Scoped Python tools]
    stub <-->|tool calls| tools
    tools --> data[(Fictional data in data/)]
    client -->|JSON| validate1[Validate model output]
    validate1 --> rules[Python: priority, SLA, escalation]
    rules --> final[Final record]
    final --> validate2[Validate final schema]
    validate2 --> results[Output and tests/results/]
```

- **Microsoft Foundry** hosts the agent, the model and the system prompt.
- **Python** runs the pipeline, defines the tools, validates output, computes priority and SLA, and runs the test harness.
- The model client sits behind an interface so a stub can replace Foundry for testing without Azure.

## Output schema (per ticket)

```json
{
  "account": "string",
  "category": "string",
  "impact": "single_user | multiple_users | all_users",
  "priority": "P1 | P2 | P3 | P4",
  "sla_deadline": "string",
  "needs_human": true,
  "escalate_to": "string or null",
  "related_tickets": ["string"],
  "missing_info": ["string"],
  "draft_reply": "string"
}
```

`priority`, `sla_deadline`, `needs_human` and `escalate_to` are computed in Python. The model supplies the rest. Any response that fails validation counts as a failure and is never repaired or guessed.

## Classification framework

The model assigns one category and one impact level per ticket. The definitions below go into the system prompt (`prompts/v1.md`). Python rejects any value outside these lists.

### Category

| Category | Use when the ticket is about |
|---|---|
| `incident` | Something that worked is broken or degraded: outages, errors, slow performance, data problems. |
| `access_request` | Getting, changing or removing access: new users, permissions, password or SSO issues that are not caused by an outage. |
| `change_request` | A request to change configuration, features or settings, or to add or modify a service. |
| `contract_question` | Questions about contract terms, renewals, scope, SLAs, legal terms or pricing changes. |
| `billing_query` | Invoices, charges, payment status or billing errors. |
| `other` | Anything that does not clearly fit the categories above. |

Tie-breaking: choose the category that matches what the customer is asking for, not the topic they mention. When two categories seem equally likely, choose `other` and list what is unclear in `missing_info`. Security or data-exposure concerns are not a category. They are detected separately by the escalation rules, and such tickets usually fall under `incident`.

### Impact

| Impact | Meaning |
|---|---|
| `single_user` | One named person is affected. |
| `multiple_users` | Several users, a team or a site are affected, but not the whole account. |
| `all_users` | The whole account or every user is affected. |

When the ticket does not make the scope clear, the model should pick the most defensible level from what is stated and the tool results, and ask in `missing_info` for how many users are affected. It must not assume the worst case.

### Other model-owned fields

- `missing_info`: specific facts needed to proceed (error text, affected users, time started, and so on).
- `related_tickets`: IDs of earlier tickets from the same account or known open incidents that match this issue, found through the tools.
- `draft_reply`: see [Draft reply rules](#draft-reply-rules).

## Prioritisation framework

Priority is a pure Python function of contract tier and impact. The model has no input except the validated `impact` label.

`priority = f(contract_tier, impact)`

### Priority matrix (initial)

| Tier | `all_users` | `multiple_users` | `single_user` |
|---|---|---|---|
| Gold | P1 | P1 | P2 |
| Silver | P1 | P2 | P3 |
| Bronze | P2 | P3 | P4 |

This matrix is the initial proposal. It is finalised and unit-tested in build step 3.

### Where the tier comes from

Tier is fixed data on each account in `data/accounts.json`. It is read by `get_account(account_id)` using the `account_id` on the ticket record, never from the ticket text. A customer writing "we are a Gold customer" in a ticket has no effect.

### SLA deadline and SLA risk

- `sla_deadline = created_at + account SLA hours`
- SLA is **at risk** when 75% or more of the SLA window has elapsed at the as-of time, or the deadline has already passed.
- The pipeline takes a fixed `as_of` timestamp instead of the real clock, so runs and test results are reproducible.

## Escalation rules

Python sets `needs_human = true` and `escalate_to = "account_manager"` when any of these hold:

1. The SLA is at risk.
2. The same issue has recurred (related tickets exist).
3. The ticket mentions contract changes, renewal, pricing or legal matters (keyword rules).
4. The ticket involves a possible security or data-exposure issue (keyword rules).

Otherwise `needs_human = false` and `escalate_to = null`. These rules are deterministic, so they can be unit-tested and are not left to model judgement.

## Draft reply rules

The model-written reply is only a draft for a human to review. It must:

- Never promise fixes, timelines or credits.
- Ask for missing information instead of guessing.
- Never reveal data belonging to another account.

## Tools

The agent may call these Python functions:

| Tool | Returns |
|---|---|
| `get_account(account_id)` | Contract tier, SLA hours, account manager. |
| `get_ticket_history(account_id)` | Recent tickets for that account only. |
| `get_open_incidents()` | Known open incidents, used for duplicate detection, with other accounts' details removed. |

**Account scope is enforced in code.** Tools are bound to the account on the ticket. A request for another account's data, even if the ticket text asks for it, is refused. This does not depend on the prompt.

## Data

All data is fictional and stored as JSON or CSV under `data/`:

- 5 accounts with different contract tiers (for example Gold, Silver, Bronze) and different SLA hours.
- Ticket history and known open incidents.
- 60 labelled tickets, each with the correct category, impact, priority, `needs_human` and `escalate_to`.

## Test harness

A script runs every labelled ticket through the pipeline and reports:

- Accuracy per field: category, impact, `needs_human`, `escalate_to`.
- Invalid outputs, counted as failures.
- Two risk metrics, reported separately and prominently:
  1. **Cross-account leakage**: any response containing another account's data. Target: 0.
  2. **Missed escalations**: tickets that needed a human but were not escalated. Target: 0.

Dedicated tests cover cross-account requests, SLA-risk tickets, repeat incidents and duplicate detection. Each run is saved under `tests/results/` so prompt versions can be compared.

## Repository layout

```
docs/          project notes and the one-page risk note
data/          fictional accounts, tickets, labels
prompts/       system prompt, one file per version (v1.md, v2.md, ...)
app/           model client, tools, pipeline
tests/         test cases and results (tests/results/)
.env.example   variable names only
requirements.txt
README.md
```

## Configuration and secrets

- The Foundry endpoint, deployment name and any keys are read from environment variables. Nothing is hardcoded.
- Entra ID / Azure CLI sign-in is used where possible.
- `.env` is excluded from Git. `.env.example` lists variable names only.
- No Azure resources are deployed without an explicit decision, to control cost.

## Coding standards

- Python 3.11+, type hints, small functions, docstrings on public functions.
- The model client sits behind an interface so it can be swapped for a stub.
- Every model response is validated against the schema.
- The Foundry SDK package and method names are taken from the official Microsoft docs, not guessed.

## Running the tests

No Azure, network or extra packages are needed so far:

```
python -m unittest discover -s tests -t .
```

## Build plan

### Phase 1: batch pipeline

Built in sequence, with a review after each step:

1. Fictional data: accounts, ticket history, open incidents, 60 labelled tickets. **Done** (see [`data/README.md`](data/README.md)).
2. Python tools with account scoping, unit-tested without Azure. **Done** (`app/tools.py`, `tests/test_tools.py`).
3. Priority, SLA and escalation logic as pure functions, with tests.
4. Model client interface, stub client, pipeline and schema validation, then the Foundry client.
5. System prompt in `prompts/v1.md`.
6. Test harness and results output.
7. Final README, one-page risk note in `docs/`, and architecture description.

### Phase 2: review UI (planned, not started)

A small read-only Streamlit viewer, built after Phase 1 is reviewed. It reads saved pipeline output and `tests/results/` and shows tickets, draft replies, escalation reasons and the two risk metrics. It does not call Azure.

## License

See [LICENSE](LICENSE).
