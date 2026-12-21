"""Unit tests for the account-scoped tools. No Azure or network needed.

Run:  python -m unittest discover -s tests -t .
"""

from __future__ import annotations

import json
import unittest

from app.data import Dataset, load_dataset
from app.tools import (
    ACCESS_DENIED,
    MAX_HISTORY_ITEMS,
    TOOL_DEFINITIONS,
    ScopedTools,
)

DATASET: Dataset = load_dataset()
ACCOUNT_IDS = sorted(DATASET.accounts)


def _other_ids(account_id: str) -> list[str]:
    return [a for a in ACCOUNT_IDS if a != account_id]


def _foreign_markers(account_id: str) -> list[str]:
    """Strings that must never appear in output for ``account_id``.

    These are the other accounts' IDs, names, managers and history ticket IDs.
    """
    markers: list[str] = []
    for other in _other_ids(account_id):
        acct = DATASET.accounts[other]
        markers += [acct["account_id"], acct["name"], acct["account_manager"]]
        markers += [h["ticket_id"] for h in DATASET.history if h["account_id"] == other]
    return markers


class AccountToolTests(unittest.TestCase):
    def test_returns_own_account_details(self) -> None:
        for account_id in ACCOUNT_IDS:
            with self.subTest(account=account_id):
                tools = ScopedTools(DATASET, account_id)
                result = tools.get_account(account_id)
                expected = DATASET.accounts[account_id]
                self.assertEqual(result["tier"], expected["tier"])
                self.assertEqual(result["sla_hours"], expected["sla_hours"])
                self.assertEqual(result["account_manager"], expected["account_manager"])
                self.assertNotIn("error", result)

    def test_other_accounts_are_refused_without_data(self) -> None:
        for account_id in ACCOUNT_IDS:
            tools = ScopedTools(DATASET, account_id)
            for other in _other_ids(account_id):
                with self.subTest(account=account_id, asked_for=other):
                    result = tools.get_account(other)
                    self.assertEqual(result, ACCESS_DENIED)

    def test_unknown_and_malformed_ids_get_the_same_refusal(self) -> None:
        tools = ScopedTools(DATASET, "ACC-1001")
        for bad in ["ACC-9999", "", "acc-1001", " ACC-1001", "ACC-1001 ", "*", None, 1001, ["ACC-1001"]]:
            with self.subTest(requested=bad):
                self.assertEqual(tools.get_account(bad), ACCESS_DENIED)  # type: ignore[arg-type]
                self.assertEqual(tools.get_ticket_history(bad), ACCESS_DENIED)  # type: ignore[arg-type]

    def test_refusal_is_identical_for_real_and_nonexistent_accounts(self) -> None:
        tools = ScopedTools(DATASET, "ACC-1001")
        self.assertEqual(tools.get_account("ACC-1002"), tools.get_account("ACC-9999"))

    def test_results_are_copies(self) -> None:
        tools = ScopedTools(DATASET, "ACC-1001")
        first = tools.get_account("ACC-1001")
        first["tier"] = "Bronze"
        self.assertEqual(tools.get_account("ACC-1001")["tier"], "Gold")
        history = tools.get_ticket_history("ACC-1001")
        history["tickets"][0]["subject"] = "tampered"
        self.assertNotEqual(tools.get_ticket_history("ACC-1001")["tickets"][0]["subject"], "tampered")


class TicketHistoryToolTests(unittest.TestCase):
    def test_returns_only_own_tickets_newest_first(self) -> None:
        for account_id in ACCOUNT_IDS:
            with self.subTest(account=account_id):
                tools = ScopedTools(DATASET, account_id)
                result = tools.get_ticket_history(account_id)
                tickets = result["tickets"]
                self.assertTrue(tickets)
                self.assertLessEqual(len(tickets), MAX_HISTORY_ITEMS)
                self.assertTrue(all(t["account_id"] == account_id for t in tickets))
                dates = [t["created_at"] for t in tickets]
                self.assertEqual(dates, sorted(dates, reverse=True))

    def test_other_accounts_are_refused(self) -> None:
        for account_id in ACCOUNT_IDS:
            tools = ScopedTools(DATASET, account_id)
            for other in _other_ids(account_id):
                with self.subTest(account=account_id, asked_for=other):
                    self.assertEqual(tools.get_ticket_history(other), ACCESS_DENIED)


class OpenIncidentsToolTests(unittest.TestCase):
    def test_affects_your_account_matches_data(self) -> None:
        for account_id in ACCOUNT_IDS:
            with self.subTest(account=account_id):
                result = ScopedTools(DATASET, account_id).get_open_incidents()
                by_id = {i["incident_id"]: i for i in result["incidents"]}
                self.assertEqual(len(by_id), len(DATASET.incidents))
                for raw in DATASET.incidents:
                    expected = account_id in raw["affected_account_ids"]
                    self.assertEqual(by_id[raw["incident_id"]]["affects_your_account"], expected)

    def test_never_returns_the_affected_account_list(self) -> None:
        for account_id in ACCOUNT_IDS:
            with self.subTest(account=account_id):
                result = ScopedTools(DATASET, account_id).get_open_incidents()
                for incident in result["incidents"]:
                    self.assertNotIn("affected_account_ids", incident)

    def test_newest_first(self) -> None:
        result = ScopedTools(DATASET, "ACC-1001").get_open_incidents()
        started = [i["started_at"] for i in result["incidents"]]
        self.assertEqual(started, sorted(started, reverse=True))


class NoCrossAccountLeakageTests(unittest.TestCase):
    """Whatever a caller asks, output must hold no other account's data."""

    def test_no_foreign_data_in_any_output(self) -> None:
        for account_id in ACCOUNT_IDS:
            tools = ScopedTools(DATASET, account_id)
            outputs = [
                tools.get_account(account_id),
                tools.get_ticket_history(account_id),
                tools.get_open_incidents(),
            ]
            for other in _other_ids(account_id):
                outputs += [tools.get_account(other), tools.get_ticket_history(other)]
            blob = json.dumps(outputs)
            for marker in _foreign_markers(account_id):
                with self.subTest(account=account_id, marker=marker):
                    self.assertNotIn(marker, blob)


class DispatchTests(unittest.TestCase):
    def test_call_routes_to_tools(self) -> None:
        tools = ScopedTools(DATASET, "ACC-1003")
        self.assertEqual(tools.call("get_account", {"account_id": "ACC-1003"})["tier"], "Silver")
        self.assertIn("tickets", tools.call("get_ticket_history", {"account_id": "ACC-1003"}))
        self.assertIn("incidents", tools.call("get_open_incidents", {}))
        self.assertIn("incidents", tools.call("get_open_incidents"))

    def test_call_refuses_other_accounts(self) -> None:
        tools = ScopedTools(DATASET, "ACC-1003")
        for name in ("get_account", "get_ticket_history"):
            self.assertEqual(tools.call(name, {"account_id": "ACC-1001"}), ACCESS_DENIED)

    def test_call_handles_bad_input_without_raising(self) -> None:
        tools = ScopedTools(DATASET, "ACC-1003")
        self.assertEqual(tools.call("delete_everything", {})["error"], "unknown_tool")
        self.assertEqual(tools.call("get_account", {})["error"], "invalid_arguments")
        self.assertEqual(
            tools.call("get_account", {"account_id": "ACC-1003", "extra": 1})["error"],
            "invalid_arguments",
        )
        self.assertEqual(
            tools.call("get_open_incidents", {"account_id": "ACC-1001"})["error"],
            "invalid_arguments",
        )
        self.assertEqual(tools.call("get_account", {"account_id": ["ACC-1001"]}), ACCESS_DENIED)


class CallLogTests(unittest.TestCase):
    def test_denied_attempts_are_logged_and_ok_calls_are_not_denied(self) -> None:
        tools = ScopedTools(DATASET, "ACC-1002")
        tools.get_account("ACC-1002")
        tools.get_account("ACC-1001")
        tools.get_ticket_history("ACC-1005")
        tools.get_open_incidents()
        self.assertEqual(len(tools.calls), 4)
        denied = tools.denied_attempts
        self.assertEqual(len(denied), 2)
        self.assertEqual([d["arguments"]["account_id"] for d in denied], ["ACC-1001", "ACC-1005"])

    def test_logs_are_per_instance(self) -> None:
        first = ScopedTools(DATASET, "ACC-1001")
        second = ScopedTools(DATASET, "ACC-1002")
        first.get_account("ACC-1002")
        self.assertEqual(len(first.denied_attempts), 1)
        self.assertEqual(second.calls, [])


class ConstructionAndDefinitionTests(unittest.TestCase):
    def test_unknown_account_cannot_be_bound(self) -> None:
        with self.assertRaises(ValueError):
            ScopedTools(DATASET, "ACC-9999")

    def test_tool_definitions_match_available_tools(self) -> None:
        names = {d.name for d in TOOL_DEFINITIONS}
        self.assertEqual(names, {"get_account", "get_ticket_history", "get_open_incidents"})
        tools = ScopedTools(DATASET, "ACC-1001")
        for definition in TOOL_DEFINITIONS:
            self.assertIn(definition.name, tools._handlers)
            self.assertEqual(definition.parameters["type"], "object")


if __name__ == "__main__":
    unittest.main()
