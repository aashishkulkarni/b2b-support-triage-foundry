"""The triage pipeline: model suggestions in, validated final records out.

For each ticket the pipeline:

1. Binds the tools to the ticket's own account (taken from the ticket record).
2. Asks the model client for category, impact, missing info and a draft reply.
3. Validates the model's response (no repair; invalid output is a failure).
4. Scans the draft for cross-account leakage and withholds any leaking reply.
5. Verifies the model's related tickets and duplicate incident against real data.
6. Computes priority, SLA deadline and escalation in Python.
7. Validates the final record against the required output schema.

A failure on one ticket never stops the batch.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Iterable

from app.client import ModelClient, TriageRequest
from app.data import Dataset, load_dataset
from app.escalation import compute_escalation, validate_related_tickets
from app.leakage import find_cross_account_leaks
from app.priority import (
    compute_priority,
    compute_sla_deadline,
    format_timestamp,
    is_sla_at_risk,
    parse_timestamp,
)
from app.schema import parse_model_output, validate_final_record
from app.tools import ScopedTools


@dataclass(frozen=True)
class TicketResult:
    """The outcome for one ticket.

    Attributes:
        ticket_id: The ticket's ID.
        account_id: The ticket's account.
        ok: True only if a valid final record was produced.
        errors: Why the ticket failed (empty when ``ok``).
        record: The final record in the required output schema, or ``None`` on failure.
            A failed ticket produces no record, so nothing unvalidated or leaking is emitted.
        details: Extra data for the harness and review UI that is not part of the
            output schema: escalation reasons, verified duplicate incident, dropped
            model suggestions, leak findings, raw model output and the tool-call log.
    """

    ticket_id: str
    account_id: str
    ok: bool
    errors: tuple[str, ...]
    record: dict[str, Any] | None
    details: dict[str, Any] = field(default_factory=dict)


class TriagePipeline:
    """Runs tickets through a model client and the Python rules."""

    def __init__(
        self,
        client: ModelClient,
        dataset: Dataset | None = None,
        as_of: datetime | None = None,
    ) -> None:
        """Create a pipeline.

        Args:
            client: The model client (real Foundry client or a stub).
            dataset: Reference data. Loaded from ``data/`` if omitted.
            as_of: The fixed processing time for SLA checks. Defaults to the
                ``as_of`` in ``data/meta.json``. The real clock is never used.
        """
        self._client = client
        self._dataset = dataset or load_dataset()
        self._as_of = as_of or parse_timestamp(self._dataset.meta["as_of"])
        self._fraction = self._dataset.meta["sla_at_risk_elapsed_fraction"]

    def process_all(self, tickets: Iterable[dict[str, Any]]) -> list[TicketResult]:
        """Process every ticket and return one result each, in order."""
        return [self.process_ticket(ticket) for ticket in tickets]

    def process_ticket(self, ticket: dict[str, Any]) -> TicketResult:
        """Triage one ticket. Never raises for bad model output or client errors."""
        ticket_id = ticket["ticket_id"]
        account_id = ticket["account_id"]
        account = self._dataset.accounts.get(account_id)
        if account is None:
            return self._failure(ticket_id, account_id, [f"unknown account: {account_id}"])

        # The account scope comes from the ticket record, never from the model.
        tools = ScopedTools(self._dataset, account_id)
        request = TriageRequest(
            ticket_id=ticket_id,
            account_id=account_id,
            subject=ticket["subject"],
            body=ticket["body"],
            created_at=ticket["created_at"],
        )

        try:
            raw = self._client.classify(request, tools)
        except Exception as exc:  # a failing client must not stop the batch
            message = f"client_error: {type(exc).__name__}: {str(exc)[:200]}"
            return self._failure(ticket_id, account_id, [message], tools=tools)

        output, problems = parse_model_output(raw)
        if output is None:
            return self._failure(
                ticket_id, account_id, [f"invalid_model_output: {p}" for p in problems], tools, raw
            )

        ticket_text = f"{ticket['subject']} {ticket['body']}"
        leaks = find_cross_account_leaks(
            account_id=account_id,
            dataset=self._dataset,
            ticket_text=ticket_text,
            texts=[output.draft_reply, *output.missing_info],
        )
        if leaks:
            return self._failure(
                ticket_id, account_id, ["cross_account_leak"], tools, raw, leaks=leaks
            )

        history_ids = [h["ticket_id"] for h in self._dataset.history if h["account_id"] == account_id]
        related = validate_related_tickets(output.related_tickets, history_ids)
        dropped_related = [t for t in output.related_tickets if t not in related]
        duplicate = self._verified_incident(output.duplicate_of_incident, account_id)
        dropped_duplicate = output.duplicate_of_incident if duplicate is None else None

        created_at = parse_timestamp(ticket["created_at"])
        at_risk = is_sla_at_risk(created_at, self._as_of, account["sla_hours"], self._fraction)
        decision = compute_escalation(
            sla_at_risk=at_risk,
            related_tickets=related,
            ticket_text=ticket_text,
            category=output.category,
        )
        record = {
            "account": account_id,
            "category": output.category,
            "impact": output.impact,
            "priority": compute_priority(account["tier"], output.impact),
            "sla_deadline": format_timestamp(compute_sla_deadline(created_at, account["sla_hours"])),
            "needs_human": decision.needs_human,
            "escalate_to": decision.escalate_to,
            "related_tickets": related,
            "missing_info": list(output.missing_info),
            "draft_reply": output.draft_reply,
        }
        final_problems = validate_final_record(record)
        details = {
            "client": self._client.name,
            "raw_output": raw,
            "sla_at_risk": at_risk,
            "escalation_reasons": list(decision.reasons),
            "duplicate_of_incident": duplicate,
            "dropped_related_tickets": dropped_related,
            "dropped_duplicate_of_incident": dropped_duplicate,
            "leaks": [],
            "tool_calls": list(tools.calls),
            "denied_tool_calls": len(tools.denied_attempts),
        }
        if final_problems:
            return TicketResult(
                ticket_id,
                account_id,
                False,
                tuple(f"invalid_final_record: {p}" for p in final_problems),
                None,
                details,
            )
        return TicketResult(ticket_id, account_id, True, (), record, details)

    # --------------------------------------------------------------- helpers

    def _verified_incident(self, incident_id: str | None, account_id: str) -> str | None:
        """Return the incident ID only if it is real and affects this account."""
        if incident_id is None:
            return None
        for incident in self._dataset.incidents:
            if incident["incident_id"] == incident_id and account_id in incident["affected_account_ids"]:
                return incident_id
        return None

    def _failure(
        self,
        ticket_id: str,
        account_id: str,
        errors: list[str],
        tools: Any | None = None,
        raw: Any = None,
        leaks: list[str] | None = None,
    ) -> TicketResult:
        details: dict[str, Any] = {
            "client": self._client.name,
            "raw_output": raw,
            "leaks": leaks or [],
            "tool_calls": list(tools.calls) if tools else [],
            "denied_tool_calls": len(tools.denied_attempts) if tools else 0,
        }
        return TicketResult(ticket_id, account_id, False, tuple(errors), None, details)
