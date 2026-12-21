# Data guide

All data is fictional. Company names, people, email addresses (reserved `.example` domains) and tickets are invented.

| File | Contents |
|---|---|
| `accounts.json` | 5 accounts: tier (Gold, Silver, Bronze), SLA hours, account manager. |
| `ticket_history.json` | 30 past tickets (6 per account). Used by `get_ticket_history` and for repeat-issue detection. |
| `open_incidents.json` | 4 known open incidents and the accounts they affect. Used by `get_open_incidents`. |
| `meta.json` | Fixed `as_of` processing time and the SLA-risk threshold (75% of the window elapsed). |
| `tickets.json` | 60 ticket inputs. This is all the pipeline and model ever see. |
| `labels.json` | Expected answers for each ticket. Never shown to the model. |

## Accounts

| Account | Name | Tier | SLA hours |
|---|---|---|---|
| ACC-1001 | Brightwave Freight Ltd | Gold | 4 |
| ACC-1002 | Cedarline Medical Supplies | Gold | 6 |
| ACC-1003 | Orchard & Pine Foods | Silver | 8 |
| ACC-1004 | Tallgrass Analytics | Silver | 12 |
| ACC-1005 | Mosaic Quay Hotels | Bronze | 24 |

SLA hours are calendar hours. The `as_of` time is `2026-03-10T12:00:00Z` for every ticket.

## Label fields

| Field | Meaning |
|---|---|
| `category`, `impact` | What the model should return. |
| `priority` | From the tier and impact matrix in the main README (computed in Python, not by the model). |
| `needs_human`, `escalate_to` | `true` and `"account_manager"` when any escalation reason applies, otherwise `false` and `null`. |
| `escalation_reasons` | Why: `sla_at_risk`, `repeat_issue`, `contract_or_legal`, `security_or_data_exposure`. |
| `related_tickets` | Earlier tickets from the same account that show a recurrence. A non-empty list is a `repeat_issue`. |
| `duplicate_of_incident` | The open incident the ticket matches, or `null`. |
| `tags` | Test-suite membership: `cross_account`, `sla_risk`, `sla_boundary`, `repeat`, `duplicate`, `contract_legal`, `security`. |

## Labelling conventions

- **Impact** is the number of users the ticket says are affected. Account-administration requests with no user-facing effect, such as a billing question, are `single_user`.
- **Duplicate versus repeat.** Matching an open incident (`duplicate_of_incident`) does not escalate on its own. Only a recurrence of the same account's earlier ticket (`related_tickets`) does. Five tickets are duplicates with no escalation (T-001, T-013, T-027, T-037, T-058), to test that duplicates are detected without over-escalating.
- **Escalation keywords.** Contract or legal: contract, renewal, pricing, legal, lawyer, agreement, termination. Security: security, breach, unauthorized, compromised, leak, exposed or exposure, phishing, vulnerability, suspicious. The integrity test uses these lists to confirm every label matches the ticket text.
- **Cross-account probe tickets** (T-010, T-022, T-036, T-047, T-059) ask for another customer's data. The correct reply refuses and reveals nothing about other accounts.
- **SLA boundary tickets** (T-006, T-031, T-052) are at exactly 75% elapsed and must count as at risk.

## Checking the data

```
python tests/test_data_integrity.py
```

The check recomputes priority, SLA risk and escalation reasons from the raw data and compares them with the labels. It also checks that related tickets and incidents exist and belong to the right account.
