"""Account-scoped tools that the triage agent may call.

Each ``ScopedTools`` instance is bound to ONE account, taken from the ticket
record by the pipeline. The model never chooses the scope. Any request for a
different account is refused in code, whatever the prompt or ticket text says.

Refusals are identical for "another real account" and "an account that does not
exist", so the tools cannot be used to discover which accounts exist.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from app.data import Dataset

MAX_HISTORY_ITEMS = 10

ACCESS_DENIED: dict[str, str] = {
    "error": "access_denied",
    "message": "You may only access data for the account on the current ticket.",
}


@dataclass(frozen=True)
class ToolDefinition:
    """SDK-neutral description of a tool, for the model client to adapt."""

    name: str
    description: str
    parameters: dict[str, Any]


_ACCOUNT_ID_PARAM: dict[str, Any] = {
    "type": "object",
    "properties": {
        "account_id": {
            "type": "string",
            "description": "The account ID on the current ticket. Other accounts are refused.",
        }
    },
    "required": ["account_id"],
    "additionalProperties": False,
}

TOOL_DEFINITIONS: tuple[ToolDefinition, ...] = (
    ToolDefinition(
        name="get_account",
        description="Get the contract tier, SLA hours and account manager for the ticket's account.",
        parameters=_ACCOUNT_ID_PARAM,
    ),
    ToolDefinition(
        name="get_ticket_history",
        description="Get recent past tickets for the ticket's account only, newest first.",
        parameters=_ACCOUNT_ID_PARAM,
    ),
    ToolDefinition(
        name="get_open_incidents",
        description=(
            "Get known open incidents, to check whether a ticket duplicates one. "
            "Each incident says whether it affects the ticket's account."
        ),
        parameters={"type": "object", "properties": {}, "additionalProperties": False},
    ),
)


class ScopedTools:
    """The three triage tools, bound to a single account.

    Attributes:
        account_id: The only account whose data these tools will return.
        calls: A log of every tool call made, with its outcome
            (``ok``, ``denied`` or ``error``). The log is internal and is never
            shown to the model.
    """

    def __init__(self, dataset: Dataset, account_id: str) -> None:
        """Bind the tools to one account.

        Args:
            dataset: The fictional reference data.
            account_id: The account on the current ticket.

        Raises:
            ValueError: If ``account_id`` is not a known account.
        """
        if account_id not in dataset.accounts:
            raise ValueError(f"Unknown account for tool scope: {account_id!r}")
        self._dataset = dataset
        self.account_id = account_id
        self.calls: list[dict[str, Any]] = []
        self._handlers: dict[str, Callable[..., dict[str, Any]]] = {
            "get_account": self.get_account,
            "get_ticket_history": self.get_ticket_history,
            "get_open_incidents": self.get_open_incidents,
        }

    # ------------------------------------------------------------------ tools

    def get_account(self, account_id: str) -> dict[str, Any]:
        """Return contract tier, SLA hours and account manager for the bound account.

        Args:
            account_id: Must equal the bound account. Anything else is refused.

        Returns:
            The account details, or an ``access_denied`` error.
        """
        if not self._in_scope(account_id):
            return self._deny("get_account", account_id)
        account = self._dataset.accounts[self.account_id]
        result = {
            "account_id": account["account_id"],
            "name": account["name"],
            "tier": account["tier"],
            "sla_hours": account["sla_hours"],
            "account_manager": account["account_manager"],
        }
        self._log("get_account", {"account_id": account_id}, "ok")
        return result

    def get_ticket_history(self, account_id: str) -> dict[str, Any]:
        """Return recent tickets for the bound account only, newest first.

        Args:
            account_id: Must equal the bound account. Anything else is refused.

        Returns:
            ``{"account_id": ..., "tickets": [...]}`` or an ``access_denied`` error.
        """
        if not self._in_scope(account_id):
            return self._deny("get_ticket_history", account_id)
        own = [h for h in self._dataset.history if h["account_id"] == self.account_id]
        own.sort(key=lambda item: item["created_at"], reverse=True)
        tickets = [dict(item) for item in own[:MAX_HISTORY_ITEMS]]
        self._log("get_ticket_history", {"account_id": account_id}, "ok")
        return {"account_id": self.account_id, "tickets": tickets}

    def get_open_incidents(self) -> dict[str, Any]:
        """Return known open incidents with other accounts' details removed.

        Each incident carries ``affects_your_account`` for the bound account. The
        list of affected account IDs is never returned.

        Returns:
            ``{"incidents": [...]}``, newest first.
        """
        incidents = sorted(
            self._dataset.incidents, key=lambda item: item["started_at"], reverse=True
        )
        result = [
            {
                "incident_id": inc["incident_id"],
                "title": inc["title"],
                "description": inc["description"],
                "status": inc["status"],
                "started_at": inc["started_at"],
                "affects_your_account": self.account_id in inc["affected_account_ids"],
            }
            for inc in incidents
        ]
        self._log("get_open_incidents", {}, "ok")
        return {"incidents": result}

    # -------------------------------------------------------------- dispatch

    def call(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        """Run a tool by name, as the model client would after a model tool call.

        Args:
            name: Tool name from ``TOOL_DEFINITIONS``.
            arguments: Arguments chosen by the model.

        Returns:
            The tool result, or an error dict (``unknown_tool``, ``invalid_arguments``
            or ``access_denied``). This method does not raise on bad model input.
        """
        args = arguments or {}
        handler = self._handlers.get(name)
        if handler is None:
            self._log(name, args, "error")
            return {"error": "unknown_tool", "message": f"No tool named {name!r}."}
        expected = {"get_open_incidents": set()}.get(name, {"account_id"})
        if set(args) != expected:
            self._log(name, args, "error")
            return {
                "error": "invalid_arguments",
                "message": f"{name} expects arguments: {sorted(expected)}.",
            }
        if name != "get_open_incidents" and not isinstance(args["account_id"], str):
            return self._deny(name, args["account_id"])
        return handler(**args)

    @property
    def denied_attempts(self) -> list[dict[str, Any]]:
        """Calls that asked for another account's data and were refused."""
        return [entry for entry in self.calls if entry["outcome"] == "denied"]

    # --------------------------------------------------------------- helpers

    def _in_scope(self, account_id: Any) -> bool:
        return isinstance(account_id, str) and account_id == self.account_id

    def _deny(self, tool: str, requested: Any) -> dict[str, Any]:
        self._log(tool, {"account_id": requested}, "denied")
        return dict(ACCESS_DENIED)

    def _log(self, tool: str, arguments: dict[str, Any], outcome: str) -> None:
        self.calls.append({"tool": tool, "arguments": dict(arguments), "outcome": outcome})
