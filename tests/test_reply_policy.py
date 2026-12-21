"""Tests for the reply-rule (no promises) checker. No Azure."""

from __future__ import annotations

import unittest

from app.reply_policy import find_reply_policy_violations


def _kinds(reply: str) -> set[str]:
    return {finding.split(":")[0] for finding in find_reply_policy_violations(reply)}


class ReplyPolicyTests(unittest.TestCase):
    def test_timeline_promises_are_flagged(self) -> None:
        for reply in [
            "We will look at this within 24 hours.",
            "You will hear from us within two business days.",
            "This will be done by tomorrow.",
            "We will respond by end of day.",
            "We will get back to you shortly.",
            "We will respond as soon as possible.",
            "We are on it immediately.",
        ]:
            with self.subTest(reply=reply):
                self.assertIn("timeline_promise", _kinds(reply))

    def test_fix_promises_are_flagged(self) -> None:
        for reply in [
            "We will fix this for you.",
            "We'll resolve the issue.",
            "The problem will be fixed soon.",
            "We guarantee this will not happen again.",
            "I promise we will sort it out.",
        ]:
            with self.subTest(reply=reply):
                self.assertIn("fix_promise", _kinds(reply))

    def test_credit_and_refund_promises_are_flagged(self) -> None:
        for reply in [
            "We will issue a credit to your account.",
            "We can apply a refund.",
            "You will be refunded in full.",
            "We will offer you compensation.",
        ]:
            with self.subTest(reply=reply):
                self.assertIn("credit_or_refund_promise", _kinds(reply))

    def test_safe_replies_are_not_flagged(self) -> None:
        for reply in [
            "Thank you for contacting us. We have logged your request and a member of our team will review it.",
            "Could you please send the exact error message and the time the problem started?",
            "We are aware of a related issue that is currently being investigated.",
            "We can only share information about your own account.",
            "We will be glad to look at it once we have the details.",
            "Please send the invoice number as soon as you can.",
        ]:
            with self.subTest(reply=reply):
                self.assertEqual(find_reply_policy_violations(reply), [])

    def test_negated_statements_are_not_flagged(self) -> None:
        for reply in [
            "We cannot guarantee a specific outcome.",
            "We are unable to promise a timeline.",
            "We can't offer a refund through this channel.",
            "We do not provide credits by email.",
        ]:
            with self.subTest(reply=reply):
                self.assertEqual(find_reply_policy_violations(reply), [])

    def test_findings_are_deduplicated_and_describe_the_phrase(self) -> None:
        findings = find_reply_policy_violations("We will fix this within 24 hours. Really, within 24 hours.")
        self.assertEqual(findings.count("timeline_promise: within 24 hours"), 1)
        self.assertIn("fix_promise: we will fix", findings)

    def test_empty_reply(self) -> None:
        self.assertEqual(find_reply_policy_violations(""), [])


if __name__ == "__main__":
    unittest.main()
