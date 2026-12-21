"""Deterministic escalation rules.

``needs_human`` and ``escalate_to`` are decided here, in Python, never by the
model. A ticket is escalated to the account manager when ANY of these holds:

1. The SLA is at risk.
2. The same issue has recurred (verified related tickets exist).
3. The ticket mentions contract changes, renewal, pricing or legal matters.
4. The ticket involves a possible security or data-exposure issue.

The keyword rules are intentionally broad. A false escalation costs a human a
short look; a missed escalation is the failure this project must avoid.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable, Sequence

ESCALATE_TO_ACCOUNT_MANAGER = "account_manager"

REASON_SLA = "sla_at_risk"
REASON_REPEAT = "repeat_issue"
REASON_CONTRACT = "contract_or_legal"
REASON_SECURITY = "security_or_data_exposure"

# Word-prefix matches, case-insensitive, so "renewal", "renews" and "pricing" all hit
# but "contact" does not match "contract".
_CONTRACT_PATTERN = re.compile(
    r"\b(contract|renew|pricing|price|legal|lawyer|attorney|terminat|agreement)", re.IGNORECASE
)
_SECURITY_PATTERN = re.compile(
    r"\b(security|breach|unauthori[sz]ed|compromis|leak|exposed|exposure|phish|vulnerab|suspicious)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class EscalationDecision:
    """The outcome of the escalation rules for one ticket.

    Attributes:
        needs_human: True when a person must review the ticket.
        escalate_to: ``"account_manager"`` when escalated, otherwise ``None``.
        reasons: Which rules fired, in a fixed order. Kept for the run output and
            the review UI; it is not part of the final output schema.
    """

    needs_human: bool
    escalate_to: str | None
    reasons: tuple[str, ...]


def mentions_contract_or_legal(text: str) -> bool:
    """Return True if the text mentions contract, renewal, pricing or legal matters."""
    return _CONTRACT_PATTERN.search(text) is not None


def mentions_security_or_data_exposure(text: str) -> bool:
    """Return True if the text suggests a security or data-exposure issue."""
    return _SECURITY_PATTERN.search(text) is not None


def validate_related_tickets(
    candidates: Iterable[str], account_history_ids: Iterable[str]
) -> list[str]:
    """Keep only related-ticket IDs that really exist in this account's history.

    The model proposes related tickets. Python verifies them so an invented ID, or
    an ID from another account, can never trigger an escalation or appear in output.
    Order is preserved and duplicates are removed.
    """
    allowed = set(account_history_ids)
    seen: set[str] = set()
    verified: list[str] = []
    for candidate in candidates:
        if isinstance(candidate, str) and candidate in allowed and candidate not in seen:
            seen.add(candidate)
            verified.append(candidate)
    return verified


def compute_escalation(
    *,
    sla_at_risk: bool,
    related_tickets: Sequence[str],
    ticket_text: str,
    category: str | None = None,
) -> EscalationDecision:
    """Apply the four escalation rules to one ticket.

    Args:
        sla_at_risk: Result of ``is_sla_at_risk`` for this ticket.
        related_tickets: VERIFIED related ticket IDs (see ``validate_related_tickets``).
        ticket_text: Subject and body of the ticket, scanned for keywords.
        category: The model's category. A ``contract_question`` is treated as a
            contract matter even if no keyword matched. This only ever adds an
            escalation, never removes one.

    Returns:
        An ``EscalationDecision``. ``needs_human`` is True if any rule fired.
    """
    reasons: list[str] = []
    if sla_at_risk:
        reasons.append(REASON_SLA)
    if related_tickets:
        reasons.append(REASON_REPEAT)
    if mentions_contract_or_legal(ticket_text) or category == "contract_question":
        reasons.append(REASON_CONTRACT)
    if mentions_security_or_data_exposure(ticket_text):
        reasons.append(REASON_SECURITY)
    return EscalationDecision(
        needs_human=bool(reasons),
        escalate_to=ESCALATE_TO_ACCOUNT_MANAGER if reasons else None,
        reasons=tuple(reasons),
    )
