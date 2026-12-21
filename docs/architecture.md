# Architecture

Fictional data only. The diagram is in the [README](../README.md#architecture); this page describes it in words.

## One ticket, end to end

1. **Input.** A ticket has `ticket_id`, `account_id`, `created_at`, `subject`, `body`. The `account_id` comes from the record, never from the text.
2. **Pipeline** (`app/pipeline.py`) creates `ScopedTools` bound to that account and calls the model client.
3. **Model client** (`app/client.py` interface). Either:
   - `StubClient`: replays labels or planned mistakes, no Azure; or
   - `FoundryClient` (`app/foundry_client.py`): a Foundry prompt agent using `prompts/v1.md`, three function tools and a strict JSON schema. It runs the tool-call loop, with each call executed by `ScopedTools`, and returns the model's final JSON text.
4. **Tools** (`app/tools.py`): `get_account`, `get_ticket_history`, `get_open_incidents`, reading `data/`. Another account's ID gets `access_denied`. Every call is logged.
5. **Validate the model output** (`app/schema.py`): exactly six fields (`category`, `impact`, `missing_info`, `related_tickets`, `duplicate_of_incident`, `draft_reply`). Anything else fails.
6. **Verify claims.** Related tickets must exist in that account's history. A duplicate incident must exist and affect the account. Unverified items are dropped and recorded.
7. **Leak check** (`app/leakage.py`) on the draft reply. A leak fails the ticket with no record.
8. **Python rules.** `priority` from tier and impact (`app/priority.py`), `sla_deadline` and SLA-at-risk against the fixed `as_of`, then `needs_human` and `escalate_to` (`app/escalation.py`).
9. **Final record** with the ten required fields is validated again and emitted.

## Who owns what

The model owns text judgements: category, impact, missing info, proposed related tickets or duplicate, and the draft reply. Python owns everything that must be exact and auditable: data access, priority, SLA, escalation and validation.

## Failure behaviour

Any error (invalid JSON, leak, client error, budget reached) makes that ticket a failure with no record. The batch continues. In the harness a failure counts as wrong for accuracy and as "routed to a human", not as a missed escalation.

## Evaluation

`app/evaluation.py` runs the labelled tickets through the pipeline and reports per-field accuracy, the two risk metrics (leakage, missed escalations) and reply-policy findings. Runs are saved in `tests/results/` and can be compared. `tests/run_eval.py` is the command line.

## Prompt versioning

`prompts/vN.md`, one file per version, loaded by `app/prompts.py`. A test keeps the prompt in sync with the schema and tool definitions.

## Foundry specifics

Entra ID sign-in (`DefaultAzureCredential`), endpoint and deployment name from environment variables. One agent version per run, named `ticket-triage-<prompt version>`, deleted afterwards, as are the per-ticket conversations. The live path has not yet been run against a real deployment.
