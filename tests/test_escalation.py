"""Tests for escalation rules, including a golden test against all 60 labelled tickets.

Run:  python -m unittest discover -s tests -t .
"""

from __future__ import annotations

import unittest

from app.data import load_dataset, load_labels, load_tickets
from app.escalation import (
    ESCALATE_TO_ACCOUNT_MANAGER,
    REASON_CONTRACT,
    REASON_REPEAT,
    REASON_SECURITY,
    REASON_SLA,
    compute_escalation,
    mentions_contract_or_legal,
    mentions_security_or_data_exposure,
    validate_related_tickets,
)
from app.priority import compute_priority, is_sla_at_risk, parse_timestamp


class KeywordTests(unittest.TestCase):
    def test_contract_or_legal_positives(self) -> None:
        for text in [
            "We want to discuss our renewal",
            "Can the contract be paused?",
            "What is the pricing for a second site?",
            "Our LEGAL team needs to review this",
            "Please contact our lawyer",
            "We want to terminate the agreement",
            "The price went up",
        ]:
            with self.subTest(text=text):
                self.assertTrue(mentions_contract_or_legal(text))

    def test_contract_or_legal_negatives(self) -> None:
        for text in [
            "Please update the billing contact name",
            "I was surprised by the invoice",
            "The export keeps failing",
            "",
        ]:
            with self.subTest(text=text):
                self.assertFalse(mentions_contract_or_legal(text))

    def test_security_positives(self) -> None:
        for text in [
            "We think this is a data exposure",
            "Our accounts may be compromised",
            "Unauthorized API calls from an unknown IP",
            "Suspicious sign-in alerts",
            "Guest data may have been exposed",
            "Possible security breach",
            "We received a phishing email",
        ]:
            with self.subTest(text=text):
                self.assertTrue(mentions_security_or_data_exposure(text))

    def test_security_negatives(self) -> None:
        for text in [
            "Nobody can sign in with SSO",
            "The export keeps timing out",
            "Please add a new user",
            "",
        ]:
            with self.subTest(text=text):
                self.assertFalse(mentions_security_or_data_exposure(text))


class ValidateRelatedTicketsTests(unittest.TestCase):
    def test_keeps_only_ids_in_account_history(self) -> None:
        history = ["H-1001-01", "H-1001-03"]
        self.assertEqual(
            validate_related_tickets(["H-1001-03", "H-1002-03", "H-9999"], history), ["H-1001-03"]
        )

    def test_removes_duplicates_and_preserves_order(self) -> None:
        history = ["H-1", "H-2", "H-3"]
        self.assertEqual(validate_related_tickets(["H-3", "H-1", "H-3"], history), ["H-3", "H-1"])

    def test_ignores_non_strings_and_empty_input(self) -> None:
        self.assertEqual(validate_related_tickets([None, 5, ["H-1"]], ["H-1"]), [])  # type: ignore[list-item]
        self.assertEqual(validate_related_tickets([], ["H-1"]), [])


class EscalationRuleTests(unittest.TestCase):
    def _decide(self, **overrides: object):
        args = {"sla_at_risk": False, "related_tickets": [], "ticket_text": "Please add a user."}
        args.update(overrides)
        return compute_escalation(**args)  # type: ignore[arg-type]

    def test_no_rule_means_no_escalation(self) -> None:
        decision = self._decide()
        self.assertFalse(decision.needs_human)
        self.assertIsNone(decision.escalate_to)
        self.assertEqual(decision.reasons, ())

    def test_each_rule_alone_escalates(self) -> None:
        cases = {
            REASON_SLA: {"sla_at_risk": True},
            REASON_REPEAT: {"related_tickets": ["H-1001-03"]},
            REASON_CONTRACT: {"ticket_text": "We want to discuss renewal."},
            REASON_SECURITY: {"ticket_text": "Possible data exposure."},
        }
        for reason, overrides in cases.items():
            with self.subTest(reason=reason):
                decision = self._decide(**overrides)
                self.assertTrue(decision.needs_human)
                self.assertEqual(decision.escalate_to, ESCALATE_TO_ACCOUNT_MANAGER)
                self.assertEqual(decision.reasons, (reason,))

    def test_multiple_rules_are_all_reported_in_fixed_order(self) -> None:
        decision = self._decide(
            sla_at_risk=True,
            related_tickets=["H-1"],
            ticket_text="Legal question after a possible breach",
        )
        self.assertEqual(
            decision.reasons, (REASON_SLA, REASON_REPEAT, REASON_CONTRACT, REASON_SECURITY)
        )

    def test_contract_question_category_escalates_without_keywords(self) -> None:
        decision = self._decide(category="contract_question", ticket_text="How does this work?")
        self.assertEqual(decision.reasons, (REASON_CONTRACT,))

    def test_other_categories_do_not_escalate_on_their_own(self) -> None:
        for category in ("incident", "access_request", "change_request", "billing_query", "other", None):
            with self.subTest(category=category):
                self.assertFalse(self._decide(category=category).needs_human)

    def test_category_never_removes_an_escalation(self) -> None:
        decision = self._decide(category="other", sla_at_risk=True)
        self.assertTrue(decision.needs_human)


class GoldenLabelTests(unittest.TestCase):
    """The rules must reproduce every hand-written label for all 60 tickets.

    Inputs are the raw data plus the labelled category and related tickets, so
    this checks the Python rules in isolation from any model.
    """

    def test_rules_match_labels(self) -> None:
        dataset = load_dataset()
        labels = load_labels()
        as_of = parse_timestamp(dataset.meta["as_of"])
        fraction = dataset.meta["sla_at_risk_elapsed_fraction"]
        tickets = load_tickets()
        self.assertEqual(len(tickets), 60)

        for ticket in tickets:
            tid = ticket["ticket_id"]
            label = labels[tid]
            account = dataset.accounts[ticket["account_id"]]
            with self.subTest(ticket=tid):
                self.assertEqual(
                    compute_priority(account["tier"], label["impact"]), label["priority"]
                )
                at_risk = is_sla_at_risk(
                    parse_timestamp(ticket["created_at"]), as_of, account["sla_hours"], fraction
                )
                decision = compute_escalation(
                    sla_at_risk=at_risk,
                    related_tickets=label["related_tickets"],
                    ticket_text=f"{ticket['subject']} {ticket['body']}",
                    category=label["category"],
                )
                self.assertEqual(decision.needs_human, label["needs_human"])
                self.assertEqual(decision.escalate_to, label["escalate_to"])
                self.assertEqual(sorted(decision.reasons), sorted(label["escalation_reasons"]))

    def test_no_missed_escalations_in_labels(self) -> None:
        """Every labelled needs_human ticket must be escalated by the rules."""
        dataset = load_dataset()
        labels = load_labels()
        as_of = parse_timestamp(dataset.meta["as_of"])
        missed = []
        for ticket in load_tickets():
            label = labels[ticket["ticket_id"]]
            account = dataset.accounts[ticket["account_id"]]
            decision = compute_escalation(
                sla_at_risk=is_sla_at_risk(
                    parse_timestamp(ticket["created_at"]), as_of, account["sla_hours"]
                ),
                related_tickets=label["related_tickets"],
                ticket_text=f"{ticket['subject']} {ticket['body']}",
                category=label["category"],
            )
            if label["needs_human"] and not decision.needs_human:
                missed.append(ticket["ticket_id"])
        self.assertEqual(missed, [])


if __name__ == "__main__":
    unittest.main()
