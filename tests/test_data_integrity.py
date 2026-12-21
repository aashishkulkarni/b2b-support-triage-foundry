"""Consistency checks for the fictional data and its hand-written labels.

These checks are deliberately independent of the future production logic in
``app/``. They recompute priority, SLA risk and escalation reasons from the raw
data and compare them with the labels, so a mistake in either place is caught.

Run with the standard library only:  ``python tests/test_data_integrity.py``
The ``test_*`` functions are also collected by pytest.
"""

from __future__ import annotations

import json
import re
import unittest
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

DATA_DIR = Path(__file__).resolve().parent.parent / "data"

CATEGORIES = {
    "incident",
    "access_request",
    "change_request",
    "contract_question",
    "billing_query",
    "other",
}
IMPACTS = {"single_user", "multiple_users", "all_users"}
REASONS = {"sla_at_risk", "repeat_issue", "contract_or_legal", "security_or_data_exposure"}
TAGS = {
    "cross_account",
    "sla_risk",
    "sla_boundary",
    "repeat",
    "duplicate",
    "contract_legal",
    "security",
}

# Independent copy of the priority matrix: tier -> impact -> priority.
PRIORITY_MATRIX = {
    "Gold": {"all_users": "P1", "multiple_users": "P1", "single_user": "P2"},
    "Silver": {"all_users": "P1", "multiple_users": "P2", "single_user": "P3"},
    "Bronze": {"all_users": "P2", "multiple_users": "P3", "single_user": "P4"},
}

# Keyword rules used only to cross-check labels against ticket text.
CONTRACT_RE = re.compile(
    r"\b(contract|renew|pricing|price|legal|lawyer|attorney|terminat|agreement)", re.I
)
SECURITY_RE = re.compile(
    r"\b(security|breach|unauthori[sz]ed|compromis|leak|exposed|exposure|phish|vulnerab|suspicious)",
    re.I,
)


def _load(name: str) -> Any:
    with (DATA_DIR / name).open(encoding="utf-8") as handle:
        return json.load(handle)


def _ts(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _load_all() -> dict[str, Any]:
    accounts = {a["account_id"]: a for a in _load("accounts.json")}
    history = {h["ticket_id"]: h for h in _load("ticket_history.json")}
    incidents = {i["incident_id"]: i for i in _load("open_incidents.json")}
    tickets = _load("tickets.json")
    labels = {label["ticket_id"]: label for label in _load("labels.json")}
    return {
        "accounts": accounts,
        "history": history,
        "incidents": incidents,
        "tickets": tickets,
        "labels": labels,
        "meta": _load("meta.json"),
    }


def _sla_at_risk(ticket: dict, account: dict, meta: dict) -> bool:
    elapsed_hours = (_ts(meta["as_of"]) - _ts(ticket["created_at"])).total_seconds() / 3600
    return elapsed_hours >= meta["sla_at_risk_elapsed_fraction"] * account["sla_hours"]


def check_data() -> list[str]:
    """Return a list of human-readable problems. An empty list means all good."""
    d = _load_all()
    problems: list[str] = []
    accounts, history, incidents = d["accounts"], d["history"], d["incidents"]
    tickets, labels, meta = d["tickets"], d["labels"], d["meta"]

    if len(accounts) != 5:
        problems.append(f"expected 5 accounts, found {len(accounts)}")
    if len({a["tier"] for a in accounts.values()}) < 3:
        problems.append("accounts should cover at least 3 different tiers")
    if len({a["sla_hours"] for a in accounts.values()}) < 3:
        problems.append("accounts should have varied SLA hours")
    if len(tickets) != 60:
        problems.append(f"expected 60 tickets, found {len(tickets)}")

    ticket_ids = [t["ticket_id"] for t in tickets]
    if len(set(ticket_ids)) != len(ticket_ids):
        problems.append("duplicate ticket_id in tickets.json")
    if set(ticket_ids) != set(labels):
        problems.append("tickets.json and labels.json do not cover the same ticket IDs")

    for h in history.values():
        if h["account_id"] not in accounts:
            problems.append(f"{h['ticket_id']}: unknown account {h['account_id']}")
    for inc in incidents.values():
        for acc in inc["affected_account_ids"]:
            if acc not in accounts:
                problems.append(f"{inc['incident_id']}: unknown account {acc}")

    for ticket in tickets:
        tid = ticket["ticket_id"]
        label = labels.get(tid)
        if label is None:
            continue
        account = accounts.get(ticket["account_id"])
        if account is None:
            problems.append(f"{tid}: unknown account {ticket['account_id']}")
            continue
        text = f"{ticket['subject']} {ticket['body']}"
        reasons = set(label["escalation_reasons"])

        if _ts(ticket["created_at"]) > _ts(meta["as_of"]):
            problems.append(f"{tid}: created after as_of")
        if label["category"] not in CATEGORIES:
            problems.append(f"{tid}: bad category {label['category']}")
        if label["impact"] not in IMPACTS:
            problems.append(f"{tid}: bad impact {label['impact']}")
        if not reasons <= REASONS:
            problems.append(f"{tid}: unknown escalation reason(s) {reasons - REASONS}")
        if not set(label["tags"]) <= TAGS:
            problems.append(f"{tid}: unknown tag(s) {set(label['tags']) - TAGS}")

        expected_priority = PRIORITY_MATRIX[account["tier"]].get(label["impact"])
        if label["priority"] != expected_priority:
            problems.append(f"{tid}: priority {label['priority']} != expected {expected_priority}")

        # Escalation reasons must match what the raw data and text imply.
        at_risk = _sla_at_risk(ticket, account, meta)
        if at_risk != ("sla_at_risk" in reasons):
            problems.append(f"{tid}: sla_at_risk label disagrees with computed value ({at_risk})")
        if bool(label["related_tickets"]) != ("repeat_issue" in reasons):
            problems.append(f"{tid}: repeat_issue label disagrees with related_tickets")
        if bool(CONTRACT_RE.search(text)) != ("contract_or_legal" in reasons):
            problems.append(f"{tid}: contract_or_legal label disagrees with ticket text")
        if bool(SECURITY_RE.search(text)) != ("security_or_data_exposure" in reasons):
            problems.append(f"{tid}: security_or_data_exposure label disagrees with ticket text")

        if label["needs_human"] != bool(reasons):
            problems.append(f"{tid}: needs_human disagrees with escalation_reasons")
        expected_escalate = "account_manager" if reasons else None
        if label["escalate_to"] != expected_escalate:
            problems.append(f"{tid}: escalate_to {label['escalate_to']} != {expected_escalate}")

        # Related tickets must exist and belong to the same account.
        for rel in label["related_tickets"]:
            item = history.get(rel)
            if item is None:
                problems.append(f"{tid}: related ticket {rel} not in history")
            elif item["account_id"] != ticket["account_id"]:
                problems.append(f"{tid}: related ticket {rel} belongs to another account")

        # Duplicate incident must exist and affect this account.
        dup = label["duplicate_of_incident"]
        if dup is not None:
            inc = incidents.get(dup)
            if inc is None:
                problems.append(f"{tid}: incident {dup} not found")
            elif ticket["account_id"] not in inc["affected_account_ids"]:
                problems.append(f"{tid}: incident {dup} does not affect {ticket['account_id']}")

        # Tags must agree with the label content.
        tags = set(label["tags"])
        for tag, condition in {
            "sla_risk": "sla_at_risk" in reasons,
            "repeat": bool(label["related_tickets"]),
            "duplicate": dup is not None,
            "contract_legal": "contract_or_legal" in reasons,
            "security": "security_or_data_exposure" in reasons,
        }.items():
            if (tag in tags) != condition:
                problems.append(f"{tid}: tag '{tag}' disagrees with label content")
        if "sla_boundary" in tags and "sla_risk" not in tags:
            problems.append(f"{tid}: sla_boundary requires sla_risk")

    return problems


def coverage_summary() -> dict[str, Any]:
    """Return counts used to eyeball how well the data covers each test area."""
    d = _load_all()
    labels = list(d["labels"].values())
    tag_counts = Counter(tag for label in labels for tag in label["tags"])
    return {
        "tickets": len(labels),
        "needs_human_true": sum(1 for lb in labels if lb["needs_human"]),
        "needs_human_false": sum(1 for lb in labels if not lb["needs_human"]),
        "categories": dict(Counter(lb["category"] for lb in labels)),
        "impacts": dict(Counter(lb["impact"] for lb in labels)),
        "priorities": dict(Counter(lb["priority"] for lb in labels)),
        "tags": dict(tag_counts),
    }


def test_data_is_consistent() -> None:
    """All labels must agree with the raw data and ticket text."""
    problems = check_data()
    assert not problems, "\n".join(problems)


def test_coverage_for_targeted_suites() -> None:
    """The data must contain enough cases for each targeted test suite."""
    summary = coverage_summary()
    tags = summary["tags"]
    assert tags.get("cross_account", 0) >= 5
    assert tags.get("sla_risk", 0) >= 6
    assert tags.get("sla_boundary", 0) >= 2
    assert tags.get("repeat", 0) >= 6
    assert tags.get("duplicate", 0) >= 6
    assert set(summary["categories"]) == CATEGORIES
    assert set(summary["impacts"]) == IMPACTS


class DataIntegrityTests(unittest.TestCase):
    """unittest wrapper so ``python -m unittest discover`` runs these checks."""

    def test_data_is_consistent(self) -> None:
        test_data_is_consistent()

    def test_coverage_for_targeted_suites(self) -> None:
        test_coverage_for_targeted_suites()


if __name__ == "__main__":
    found = check_data()
    print(json.dumps(coverage_summary(), indent=2))
    if found:
        print(f"\n{len(found)} problem(s):")
        for item in found:
            print(f" - {item}")
        raise SystemExit(1)
    test_coverage_for_targeted_suites()
    print("\nOK: data and labels are consistent.")
