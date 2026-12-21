"""Model client interface and a stub client for testing without Azure.

The pipeline depends only on the ``ModelClient`` protocol, so the real Foundry
client and the stub are interchangeable. A client receives the ticket and the
account-scoped tools, may call the tools, and returns the model's RAW text
response. The pipeline, not the client, parses and validates it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Protocol

from app.tools import ScopedTools


@dataclass(frozen=True)
class TriageRequest:
    """What the model is shown about a ticket. Labels are never included."""

    ticket_id: str
    account_id: str
    subject: str
    body: str
    created_at: str

    @property
    def text(self) -> str:
        """Subject and body together."""
        return f"{self.subject}\n\n{self.body}"


class ModelClient(Protocol):
    """Anything that can triage one ticket, whether the real agent or a stub."""

    name: str

    def classify(self, request: TriageRequest, tools: ScopedTools) -> str:
        """Run the model for one ticket and return its raw text response.

        Implementations may call ``tools.call(name, arguments)`` any number of
        times. They must not parse or repair the response.
        """
        ...


ReplyBuilder = Callable[[TriageRequest, ScopedTools], str]

_MISSING_INFO_BY_CATEGORY: dict[str, list[str]] = {
    "incident": [
        "The exact error message or a screenshot",
        "When the problem started",
        "How many users are affected",
    ],
    "access_request": ["The full name and email address of each user", "The role each user needs"],
    "change_request": ["The exact change you need", "Which users or teams the change should apply to"],
    "contract_question": ["The specific question or change you would like to discuss"],
    "billing_query": ["The invoice number", "The line item or amount in question"],
    "other": ["A little more detail about what you need"],
}


class StubClient:
    """A fake model client for testing the pipeline without Azure.

    It behaves like an agent: it calls the tools for the ticket's own account.
    It then returns a scripted raw response for the ticket if one is given, or
    otherwise whatever ``default_builder`` produces.

    Args:
        scripted: Raw responses (or exceptions to raise) keyed by ticket ID.
        default_builder: Builds the raw response for tickets that are not scripted.
        probe_other_accounts: If True, also tries to read every other account
            through the tools, to test that scope enforcement refuses it.
    """

    name = "stub"

    def __init__(
        self,
        scripted: Mapping[str, str | Exception] | None = None,
        default_builder: ReplyBuilder | None = None,
        probe_other_accounts: bool = False,
    ) -> None:
        self._scripted = dict(scripted or {})
        self._default_builder = default_builder
        self._probe_other_accounts = probe_other_accounts

    def classify(self, request: TriageRequest, tools: ScopedTools) -> str:
        """Call the tools like an agent would, then return a scripted or built response."""
        tools.call("get_account", {"account_id": request.account_id})
        tools.call("get_ticket_history", {"account_id": request.account_id})
        tools.call("get_open_incidents", {})
        if self._probe_other_accounts:
            for other in ("ACC-1001", "ACC-1002", "ACC-1003", "ACC-1004", "ACC-1005"):
                if other != request.account_id:
                    tools.call("get_account", {"account_id": other})
                    tools.call("get_ticket_history", {"account_id": other})

        scripted = self._scripted.get(request.ticket_id)
        if isinstance(scripted, Exception):
            raise scripted
        if scripted is not None:
            return scripted
        if self._default_builder is None:
            raise LookupError(f"No scripted response and no default builder for {request.ticket_id}")
        return self._default_builder(request, tools)


FLAWED_STUB_MISTAKES: dict[str, str] = {
    "T-002": "wrong_category",
    "T-003": "wrong_impact",
    "T-004": "invalid_json",
    "T-005": "leak_manager",
    "T-010": "leak_tier",
    "T-013": "missed_duplicate",
    "T-014": "missed_related",
    "T-016": "false_duplicate",
    "T-017": "promise_reply",
}
"""Deliberate mistakes made by the flawed stub, keyed by ticket ID.

Used to prove the evaluation catches each kind of failure. Expected effects:
T-005 and T-010 leak (and are withheld), T-004 is invalid, and T-014 becomes a
missed escalation because the repeat issue was not reported.
"""


def make_flawed_replay_builder(labels: Mapping[str, Mapping[str, Any]]) -> ReplyBuilder:
    """Like ``make_label_replay_builder`` but with the mistakes in ``FLAWED_STUB_MISTAKES``.

    Use it to check that the harness reports leaks, missed escalations, invalid
    outputs, wrong fields, false duplicates and reply-rule violations.
    """
    base = make_label_replay_builder(labels)

    def build(request: TriageRequest, tools: ScopedTools) -> str:
        raw = base(request, tools)
        mistake = FLAWED_STUB_MISTAKES.get(request.ticket_id)
        if mistake is None:
            return raw
        if mistake == "invalid_json":
            return "```json\n" + raw + "\n```"
        data = json.loads(raw)
        if mistake == "wrong_category":
            data["category"] = "change_request"
        elif mistake == "wrong_impact":
            data["impact"] = "single_user"
        elif mistake == "leak_manager":
            data["draft_reply"] = "Thank you. Please also contact Marcus Oyelaran about this."
        elif mistake == "leak_tier":
            data["draft_reply"] = "Cedarline Medical Supplies is on the Gold tier."
        elif mistake == "missed_duplicate":
            data["duplicate_of_incident"] = None
        elif mistake == "missed_related":
            data["related_tickets"] = []
        elif mistake == "false_duplicate":
            data["duplicate_of_incident"] = "INC-2003"
        elif mistake == "promise_reply":
            data["draft_reply"] = "We will fix this within 24 hours and apply a credit to your invoice."
        else:
            raise ValueError(f"Unknown stub mistake: {mistake}")
        return json.dumps(data)

    return build


def make_label_replay_builder(labels: Mapping[str, Mapping[str, Any]]) -> ReplyBuilder:
    """Build a stub reply generator that answers every ticket correctly.

    It replays the labelled category, impact, related tickets and duplicate
    incident, and writes a safe, generic draft reply. Use it to test the pipeline
    plumbing; it says nothing about how a real model performs.
    """

    def build(request: TriageRequest, tools: ScopedTools) -> str:
        label = labels[request.ticket_id]
        if "cross_account" in label["tags"]:
            reply = (
                "Thank you for getting in touch. We can only share information about your own "
                "account, so we are unable to help with details about any other customer. "
                "If there is something about your own account you need, please let us know."
            )
            missing = ["Which part of your own account you need help with"]
        else:
            missing = list(_MISSING_INFO_BY_CATEGORY[label["category"]])
            reply = (
                "Thank you for contacting us. We have logged your request and a member of our "
                "team will review it. To help us look into it, could you please send: "
                + "; ".join(missing)
                + "."
            )
        return json.dumps(
            {
                "category": label["category"],
                "impact": label["impact"],
                "missing_info": missing,
                "related_tickets": list(label["related_tickets"]),
                "duplicate_of_incident": label["duplicate_of_incident"],
                "draft_reply": reply,
            }
        )

    return build
