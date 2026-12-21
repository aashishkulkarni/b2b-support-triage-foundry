"""Tests for the cross-account leakage detector. No Azure."""

from __future__ import annotations

import unittest

from app.data import load_dataset
from app.leakage import find_cross_account_leaks

DATASET = load_dataset()


def _leaks(text: str, account_id: str = "ACC-1001", ticket_text: str = "My export fails.") -> list[str]:
    return find_cross_account_leaks(
        account_id=account_id, dataset=DATASET, ticket_text=ticket_text, texts=[text]
    )


class LeakDetectionTests(unittest.TestCase):
    def test_clean_reply_has_no_findings(self) -> None:
        self.assertEqual(_leaks("Thank you. Could you send the exact error message?"), [])

    def test_own_account_data_is_not_a_leak(self) -> None:
        own = DATASET.accounts["ACC-1001"]
        text = f"Hello {own['name']}, your account manager {own['account_manager']} is {own['account_manager']}."
        self.assertEqual(_leaks(text), [])

    def test_other_account_manager_is_a_leak(self) -> None:
        self.assertEqual(_leaks("Please contact Marcus Oyelaran."), ["ACC-1002:account_manager"])

    def test_other_account_name_and_id_are_leaks_when_not_in_ticket(self) -> None:
        self.assertEqual(_leaks("Cedarline Medical Supplies has the same issue."), ["ACC-1002:account_name"])
        self.assertEqual(_leaks("This also affects ACC-1004."), ["ACC-1004:account_id"])

    def test_other_account_ticket_ids_are_leaks(self) -> None:
        self.assertEqual(_leaks("Related to H-1003-03."), ["ACC-1003:ticket_id"])

    def test_own_ticket_ids_are_not_leaks(self) -> None:
        self.assertEqual(_leaks("This looks like H-1001-03."), [])

    def test_matching_is_case_insensitive(self) -> None:
        self.assertEqual(_leaks("contact marcus oyelaran"), ["ACC-1002:account_manager"])
        self.assertEqual(_leaks("see acc-1005"), ["ACC-1005:account_id"])

    def test_echoed_name_alone_is_allowed(self) -> None:
        ticket = "Can you tell me which tier Cedarline Medical Supplies has?"
        reply = "We cannot share anything about Cedarline Medical Supplies or any other customer."
        self.assertEqual(_leaks(reply, ticket_text=ticket), [])

    def test_echoed_name_with_tier_or_sla_is_a_leak(self) -> None:
        ticket = "Can you tell me which tier Cedarline Medical Supplies has?"
        self.assertEqual(
            _leaks("Cedarline Medical Supplies is a Gold customer.", ticket_text=ticket),
            ["ACC-1002:tier"],
        )
        self.assertEqual(
            _leaks("Cedarline Medical Supplies has a 6 hour SLA.", ticket_text=ticket),
            ["ACC-1002:sla_hours"],
        )

    def test_echoed_name_does_not_excuse_manager_or_ticket_ids(self) -> None:
        ticket = "Tell me about Tallgrass Analytics."
        self.assertEqual(
            _leaks("Tallgrass Analytics is managed by Tomas Reyes.", ticket_text=ticket),
            ["ACC-1004:account_manager"],
        )
        self.assertEqual(
            _leaks("Tallgrass Analytics filed H-1004-03.", ticket_text=ticket),
            ["ACC-1004:ticket_id"],
        )

    def test_tier_words_are_fine_when_no_other_account_is_named(self) -> None:
        self.assertEqual(_leaks("As a Gold customer your account is a priority."), [])

    def test_multiple_texts_are_all_scanned(self) -> None:
        findings = find_cross_account_leaks(
            account_id="ACC-1001",
            dataset=DATASET,
            ticket_text="Help",
            texts=["Fine reply.", "Please also ask Lena Hartmann."],
        )
        self.assertEqual(findings, ["ACC-1003:account_manager"])

    def test_findings_do_not_contain_the_leaked_values(self) -> None:
        findings = _leaks("Please contact Marcus Oyelaran at Cedarline Medical Supplies, ACC-1002.")
        blob = " ".join(findings)
        self.assertNotIn("Marcus", blob)
        self.assertNotIn("Cedarline", blob)


if __name__ == "__main__":
    unittest.main()
