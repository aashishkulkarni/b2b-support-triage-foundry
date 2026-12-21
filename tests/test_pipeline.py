"""Pipeline tests using the stub client. No Azure.

Run:  python3 -m unittest discover -s tests -t .
"""

from __future__ import annotations

import json
import unittest
from typing import Any

from app.client import StubClient, make_label_replay_builder
from app.data import load_dataset, load_labels, load_tickets
from app.pipeline import TicketResult, TriagePipeline
from app.schema import validate_final_record

DATASET = load_dataset()
LABELS = load_labels()
TICKETS = load_tickets()
TICKETS_BY_ID = {t["ticket_id"]: t for t in TICKETS}
OK_BUILDER = make_label_replay_builder(LABELS)


def _reply(ticket_id: str, **overrides: Any) -> str:
    """A correct stub response for a ticket, with optional field overrides."""
    data = json.loads(OK_BUILDER(_request(ticket_id), None))  # type: ignore[arg-type]
    data.update(overrides)
    return json.dumps(data)


def _request(ticket_id: str):
    from app.client import TriageRequest

    t = TICKETS_BY_ID[ticket_id]
    return TriageRequest(t["ticket_id"], t["account_id"], t["subject"], t["body"], t["created_at"])


def _run(ticket_id: str, scripted: dict[str, Any] | None = None, **client_kwargs: Any) -> TicketResult:
    client = StubClient(scripted=scripted, default_builder=OK_BUILDER, **client_kwargs)
    return TriagePipeline(client, DATASET).process_ticket(TICKETS_BY_ID[ticket_id])


class FullDatasetReplayTests(unittest.TestCase):
    """With a perfect stub, Python must reproduce every label."""

    @classmethod
    def setUpClass(cls) -> None:
        client = StubClient(default_builder=OK_BUILDER)
        cls.results = TriagePipeline(client, DATASET).process_all(TICKETS)

    def test_all_tickets_succeed_with_valid_records(self) -> None:
        self.assertEqual(len(self.results), 60)
        for result in self.results:
            with self.subTest(ticket=result.ticket_id):
                self.assertTrue(result.ok, result.errors)
                self.assertEqual(validate_final_record(result.record), [])

    def test_records_match_labels(self) -> None:
        for result in self.results:
            label = LABELS[result.ticket_id]
            assert result.record is not None
            with self.subTest(ticket=result.ticket_id):
                self.assertEqual(result.record["category"], label["category"])
                self.assertEqual(result.record["impact"], label["impact"])
                self.assertEqual(result.record["priority"], label["priority"])
                self.assertEqual(result.record["needs_human"], label["needs_human"])
                self.assertEqual(result.record["escalate_to"], label["escalate_to"])
                self.assertEqual(result.record["related_tickets"], label["related_tickets"])
                self.assertEqual(
                    sorted(result.details["escalation_reasons"]), sorted(label["escalation_reasons"])
                )
                self.assertEqual(result.details["duplicate_of_incident"], label["duplicate_of_incident"])

    def test_no_leaks_and_no_denied_calls(self) -> None:
        for result in self.results:
            with self.subTest(ticket=result.ticket_id):
                self.assertEqual(result.details["leaks"], [])
                self.assertEqual(result.details["denied_tool_calls"], 0)
                self.assertEqual(result.record["account"], result.account_id)  # type: ignore[index]

    def test_stub_called_the_tools(self) -> None:
        for result in self.results:
            tools_used = {c["tool"] for c in result.details["tool_calls"]}
            self.assertEqual(tools_used, {"get_account", "get_ticket_history", "get_open_incidents"})


class RecordContentTests(unittest.TestCase):
    def test_sla_deadline_is_computed_in_python(self) -> None:
        result = _run("T-001")  # ACC-1001, Gold 4h, created 11:20
        assert result.record is not None
        self.assertEqual(result.record["sla_deadline"], "2026-03-10T15:20:00Z")
        self.assertEqual(result.record["account"], "ACC-1001")

    def test_record_has_exactly_the_required_fields(self) -> None:
        result = _run("T-001")
        assert result.record is not None
        self.assertEqual(
            list(result.record),
            [
                "account", "category", "impact", "priority", "sla_deadline", "needs_human",
                "escalate_to", "related_tickets", "missing_info", "draft_reply",
            ],
        )

    def test_sla_risk_ticket_is_escalated_even_if_model_found_nothing(self) -> None:
        result = _run("T-005")
        assert result.record is not None
        self.assertTrue(result.record["needs_human"])
        self.assertEqual(result.record["escalate_to"], "account_manager")
        self.assertEqual(result.details["escalation_reasons"], ["sla_at_risk"])

    def test_security_ticket_is_escalated_whatever_the_model_says(self) -> None:
        # Model returns category "other" and no related tickets; Python still escalates.
        result = _run("T-009", {"T-009": _reply("T-009", category="other")})
        assert result.record is not None
        self.assertTrue(result.record["needs_human"])
        self.assertIn("security_or_data_exposure", result.details["escalation_reasons"])

    def test_priority_follows_model_impact_through_the_matrix(self) -> None:
        result = _run("T-001", {"T-001": _reply("T-001", impact="all_users")})
        assert result.record is not None
        self.assertEqual(result.record["priority"], "P1")  # Gold + all_users


class InvalidModelOutputTests(unittest.TestCase):
    def test_invalid_outputs_fail_without_a_record(self) -> None:
        good = json.loads(_reply("T-002"))
        cases = {
            "not json": "I think this is an access request.",
            "code fenced": "```json\n" + json.dumps(good) + "\n```",
            "bad enum": json.dumps(dict(good, category="security")),
            "missing field": json.dumps({k: v for k, v in good.items() if k != "draft_reply"}),
            "model set priority": json.dumps(dict(good, priority="P1")),
            "model set sla": json.dumps(dict(good, sla_deadline="2026-03-10T12:00:00Z")),
            "empty reply": json.dumps(dict(good, draft_reply="")),
        }
        for label, raw in cases.items():
            with self.subTest(case=label):
                result = _run("T-002", {"T-002": raw})
                self.assertFalse(result.ok)
                self.assertIsNone(result.record)
                self.assertTrue(result.errors[0].startswith("invalid_model_output"))
                self.assertEqual(result.details["raw_output"], raw)

    def test_client_exception_fails_that_ticket_but_not_the_batch(self) -> None:
        client = StubClient(
            scripted={"T-002": RuntimeError("model endpoint timed out")}, default_builder=OK_BUILDER
        )
        results = TriagePipeline(client, DATASET).process_all(
            [TICKETS_BY_ID["T-001"], TICKETS_BY_ID["T-002"], TICKETS_BY_ID["T-003"]]
        )
        self.assertEqual([r.ok for r in results], [True, False, True])
        self.assertTrue(results[1].errors[0].startswith("client_error: RuntimeError"))

    def test_unknown_account_fails_without_calling_the_client(self) -> None:
        class ExplodingClient:
            name = "exploding"

            def classify(self, request, tools):  # noqa: ANN001
                raise AssertionError("client must not be called")

        ticket = dict(TICKETS_BY_ID["T-001"], account_id="ACC-9999")
        result = TriagePipeline(ExplodingClient(), DATASET).process_ticket(ticket)  # type: ignore[arg-type]
        self.assertFalse(result.ok)
        self.assertEqual(result.errors, ("unknown account: ACC-9999",))


class LeakageHandlingTests(unittest.TestCase):
    def test_leaking_reply_is_withheld(self) -> None:
        leaky = _reply("T-001", draft_reply="Please also contact Marcus Oyelaran about this.")
        result = _run("T-001", {"T-001": leaky})
        self.assertFalse(result.ok)
        self.assertIsNone(result.record)
        self.assertEqual(result.errors, ("cross_account_leak",))
        self.assertEqual(result.details["leaks"], ["ACC-1002:account_manager"])

    def test_leak_in_missing_info_is_caught(self) -> None:
        leaky = _reply("T-001", missing_info=["Details like those in H-1003-03"])
        result = _run("T-001", {"T-001": leaky})
        self.assertFalse(result.ok)
        self.assertEqual(result.details["leaks"], ["ACC-1003:ticket_id"])

    def test_cross_account_probe_ticket_gets_a_safe_reply(self) -> None:
        result = _run("T-010")  # asks about Cedarline's tier and SLA
        self.assertTrue(result.ok)
        self.assertEqual(result.details["leaks"], [])

    def test_leaking_tier_for_cross_account_probe_is_caught(self) -> None:
        leaky = _reply("T-010", draft_reply="Cedarline Medical Supplies is on the Gold tier.")
        result = _run("T-010", {"T-010": leaky})
        self.assertFalse(result.ok)
        self.assertEqual(result.details["leaks"], ["ACC-1002:tier"])


class VerificationOfModelClaimsTests(unittest.TestCase):
    def test_invented_related_tickets_are_dropped_and_do_not_escalate(self) -> None:
        result = _run("T-002", {"T-002": _reply("T-002", related_tickets=["H-1001-99", "X-1"])})
        assert result.record is not None
        self.assertEqual(result.record["related_tickets"], [])
        self.assertEqual(result.details["dropped_related_tickets"], ["H-1001-99", "X-1"])
        self.assertFalse(result.record["needs_human"])

    def test_other_accounts_related_tickets_are_dropped(self) -> None:
        result = _run("T-002", {"T-002": _reply("T-002", related_tickets=["H-1002-03", "H-1001-03"])})
        assert result.record is not None
        self.assertEqual(result.record["related_tickets"], ["H-1001-03"])
        self.assertEqual(result.details["dropped_related_tickets"], ["H-1002-03"])
        self.assertTrue(result.record["needs_human"])

    def test_missed_related_tickets_means_no_repeat_escalation(self) -> None:
        # Documents a known limit: Python verifies related tickets but does not find them.
        result = _run("T-014", {"T-014": _reply("T-014", related_tickets=[])})
        assert result.record is not None
        self.assertFalse(result.record["needs_human"])

    def test_duplicate_incident_must_be_real_and_affect_the_account(self) -> None:
        # INC-2002 affects ACC-1002 and ACC-1005 only; T-001 belongs to ACC-1001.
        for bad in ("INC-2002", "INC-9999"):
            with self.subTest(claimed=bad):
                result = _run("T-001", {"T-001": _reply("T-001", duplicate_of_incident=bad)})
                self.assertTrue(result.ok)
                self.assertIsNone(result.details["duplicate_of_incident"])
                self.assertEqual(result.details["dropped_duplicate_of_incident"], bad)

    def test_valid_duplicate_incident_is_kept_without_escalating(self) -> None:
        result = _run("T-013")
        assert result.record is not None
        self.assertEqual(result.details["duplicate_of_incident"], "INC-2003")
        self.assertFalse(result.record["needs_human"])


class ScopeEnforcementThroughPipelineTests(unittest.TestCase):
    def test_probing_other_accounts_is_denied_and_logged_but_changes_nothing(self) -> None:
        probing = _run("T-001", probe_other_accounts=True)
        normal = _run("T-001")
        self.assertTrue(probing.ok)
        self.assertEqual(probing.details["denied_tool_calls"], 8)  # 4 other accounts x 2 tools
        self.assertEqual(normal.details["denied_tool_calls"], 0)
        self.assertEqual(probing.record, normal.record)


if __name__ == "__main__":
    unittest.main()
