"""Tests for the evaluation metrics and the run_eval command. No Azure.

The flawed stub makes known mistakes (see ``FLAWED_STUB_MISTAKES``), so every
metric can be checked against exact expected values.
"""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from app.client import FLAWED_STUB_MISTAKES, StubClient, make_flawed_replay_builder, make_label_replay_builder
from app.data import load_labels
from app.evaluation import (
    compare_runs,
    format_comparison,
    format_report,
    headline_metrics,
    load_run,
    risk_targets_met,
    run_evaluation,
    save_run,
)
from tests.run_eval import build_client, main

LABELS = load_labels()
FIXED_NOW = datetime(2026, 3, 11, 9, 30, tzinfo=timezone.utc)


def _perfect_run() -> dict:
    client = StubClient(default_builder=make_label_replay_builder(LABELS))
    return run_evaluation(client, now=FIXED_NOW)


def _flawed_run() -> dict:
    client = StubClient(default_builder=make_flawed_replay_builder(LABELS), probe_other_accounts=True)
    client.name = "stub-flawed"
    return run_evaluation(client, now=FIXED_NOW)


class PerfectRunTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.evaluation = _perfect_run()
        cls.summary = cls.evaluation["summary"]

    def test_risk_metrics_are_zero(self) -> None:
        self.assertEqual(self.summary["risk"]["cross_account_leakage"]["count"], 0)
        self.assertEqual(self.summary["risk"]["missed_escalations"]["count"], 0)
        self.assertTrue(risk_targets_met(self.summary))

    def test_everything_is_correct(self) -> None:
        self.assertEqual(self.summary["tickets"], 60)
        self.assertEqual(self.summary["failed_tickets"], 0)
        for field, stats in self.summary["accuracy"].items():
            with self.subTest(field=field):
                self.assertEqual(stats["rate"], 1.0)
        for field, stats in self.summary["secondary_accuracy"].items():
            with self.subTest(field=field):
                self.assertEqual(stats["rate"], 1.0)

    def test_all_suites_pass_and_have_cases(self) -> None:
        for tag, stats in self.summary["suites"].items():
            with self.subTest(suite=tag):
                self.assertGreater(stats["total"], 0)
                self.assertEqual(stats["failed_tickets"], [])

    def test_no_policy_violations_or_denied_calls(self) -> None:
        self.assertEqual(self.summary["reply_policy"]["tickets_with_violations"], {})
        self.assertEqual(self.summary["tool_scope"]["denied_tool_calls"], 0)

    def test_run_metadata(self) -> None:
        info = self.evaluation["run"]
        self.assertEqual(info["run_id"], "20260311T093000Z_stub_noprompt")
        self.assertEqual(info["ticket_count"], 60)
        self.assertEqual(info["as_of"], "2026-03-10T12:00:00Z")
        self.assertIsNone(info["prompt_version"])

    def test_report_leads_with_risk_metrics(self) -> None:
        text = format_report(self.evaluation)
        self.assertLess(text.index("RISK METRICS"), text.index("Accuracy"))
        self.assertIn("[PASS] Cross-account leakage: 0", text)
        self.assertIn("[PASS] Missed escalations: 0", text)


class FlawedRunTests(unittest.TestCase):
    """The flawed stub must be caught, in exactly the ways planned."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.evaluation = _flawed_run()
        cls.s = cls.evaluation["summary"]

    def test_leakage_is_detected(self) -> None:
        leakage = self.s["risk"]["cross_account_leakage"]
        self.assertEqual(leakage["tickets"], ["T-005", "T-010"])
        self.assertFalse(leakage["met"])

    def test_missed_escalation_is_detected(self) -> None:
        missed = self.s["risk"]["missed_escalations"]
        self.assertEqual(missed["tickets"], ["T-014"])
        self.assertFalse(missed["met"])

    def test_failed_ticket_that_needed_a_human_is_not_a_missed_escalation(self) -> None:
        self.assertEqual(self.s["failed_needing_human_routed_to_human"], ["T-005"])
        self.assertNotIn("T-005", self.s["risk"]["missed_escalations"]["tickets"])

    def test_failures_are_counted_by_type(self) -> None:
        self.assertEqual(self.s["failed_tickets"], 3)
        self.assertEqual(self.s["failures"]["by_type"], {"invalid_model_output": 1, "cross_account_leak": 2})
        self.assertEqual(sorted(self.s["failures"]["tickets"]), ["T-004", "T-005", "T-010"])

    def test_accuracy_counts_failures_and_wrong_fields(self) -> None:
        # 3 failed tickets, plus one wrong category (T-002), one wrong impact (T-003),
        # one missed escalation (T-014).
        self.assertEqual(self.s["accuracy"]["category"]["correct"], 56)
        self.assertEqual(self.s["accuracy"]["impact"]["correct"], 56)
        self.assertEqual(self.s["accuracy"]["needs_human"]["correct"], 56)
        self.assertEqual(self.s["accuracy"]["escalate_to"]["correct"], 56)

    def test_suites_pinpoint_the_failures(self) -> None:
        suites = self.s["suites"]
        self.assertEqual(suites["cross_account"]["failed_tickets"], ["T-010"])
        self.assertEqual(suites["sla_risk"]["failed_tickets"], ["T-005"])
        self.assertEqual(suites["repeat"]["failed_tickets"], ["T-014"])
        self.assertEqual(suites["duplicate"]["failed_tickets"], ["T-013"])
        self.assertEqual(suites["security"]["failed_tickets"], [])

    def test_duplicate_detection_errors(self) -> None:
        self.assertEqual(self.s["duplicate_detection"]["false_duplicates"], ["T-016"])
        self.assertEqual(self.s["duplicate_detection"]["missed_duplicates"], ["T-013"])

    def test_reply_rule_violation_is_found(self) -> None:
        violations = self.s["reply_policy"]["tickets_with_violations"]
        self.assertEqual(list(violations), ["T-017"])
        kinds = {v.split(":")[0] for v in violations["T-017"]}
        self.assertEqual(kinds, {"timeline_promise", "fix_promise", "credit_or_refund_promise"})

    def test_denied_tool_calls_are_counted(self) -> None:
        self.assertEqual(self.s["tool_scope"]["denied_tool_calls"], 60 * 8)

    def test_every_planned_mistake_has_a_visible_effect(self) -> None:
        touched = set(FLAWED_STUB_MISTAKES)
        affected = {
            t["ticket_id"]
            for t in self.evaluation["tickets"]
            if not t["ok"]
            or t["actual"]["category"] != t["expected"]["category"]
            or t["actual"]["impact"] != t["expected"]["impact"]
            or t["actual"]["related_tickets"] != t["expected"]["related_tickets"]
            or t["actual"]["duplicate_of_incident"] != t["expected"]["duplicate_of_incident"]
            or t["policy_violations"]
        }
        self.assertEqual(affected, touched)

    def test_failed_rows_keep_raw_output_for_debugging(self) -> None:
        rows = {t["ticket_id"]: t for t in self.evaluation["tickets"]}
        self.assertIn("```json", rows["T-004"]["raw_output"])
        self.assertIsNone(rows["T-001"]["raw_output"])

    def test_withheld_leaks_do_not_appear_in_saved_drafts(self) -> None:
        rows = {t["ticket_id"]: t for t in self.evaluation["tickets"]}
        for ticket_id in ("T-005", "T-010"):
            self.assertIsNone(rows[ticket_id]["draft_reply"])


class SavingAndComparingTests(unittest.TestCase):
    def test_save_and_load_round_trip(self) -> None:
        run = _perfect_run()
        with tempfile.TemporaryDirectory() as tmp:
            path = save_run(run, Path(tmp))
            self.assertEqual(path.name, "20260311T093000Z_stub_noprompt.json")
            self.assertEqual(load_run(path), json.loads(json.dumps(run)))

    def test_compare_shows_regressions(self) -> None:
        rows = {name: (a, b, change) for name, a, b, change in compare_runs(_perfect_run(), _flawed_run())}
        self.assertEqual(rows["risk.cross_account_leakage"], (0, 2, 2))
        self.assertEqual(rows["risk.missed_escalations"], (0, 1, 1))
        self.assertLess(rows["accuracy.category"][2], 0)
        text = format_comparison(_perfect_run(), _flawed_run())
        self.assertIn("risk.cross_account_leakage", text)

    def test_headline_metrics_cover_risk_and_accuracy(self) -> None:
        metrics = headline_metrics(_perfect_run()["summary"])
        for name in ("risk.cross_account_leakage", "risk.missed_escalations", "accuracy.category", "suite.repeat.failed"):
            self.assertIn(name, metrics)


class CommandLineTests(unittest.TestCase):
    def _run_main(self, *args: str) -> tuple[int, str]:
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = main(list(args))
        return code, buffer.getvalue()

    def test_perfect_stub_exits_zero_and_saves_a_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            code, out = self._run_main("--client", "stub", "--output-dir", tmp)
            self.assertEqual(code, 0)
            self.assertEqual(len(list(Path(tmp).glob("*.json"))), 1)
            self.assertIn("Saved:", out)

    def test_flawed_stub_exits_nonzero(self) -> None:
        code, out = self._run_main("--client", "stub-flawed", "--no-save")
        self.assertEqual(code, 1)
        self.assertIn("[FAIL] Cross-account leakage: 2", out)
        self.assertIn("[FAIL] Missed escalations: 1", out)

    def test_no_save_writes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self._run_main("--client", "stub", "--output-dir", tmp, "--no-save")
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_compare_command(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            first = save_run(_perfect_run(), Path(tmp))
            second = save_run(_flawed_run(), Path(tmp))
            code, out = self._run_main("--compare", str(first), str(second))
            self.assertEqual(code, 0)
            self.assertIn("risk.missed_escalations", out)

    def test_build_client_rejects_unknown_names(self) -> None:
        with self.assertRaises(ValueError):
            build_client("nonexistent")

    def test_live_run_is_refused_without_confirmation(self) -> None:
        buffer = io.StringIO()
        with contextlib.redirect_stderr(buffer):
            code = main(["--client", "foundry", "--no-save"])
        self.assertEqual(code, 2)
        self.assertIn("--confirm-live", buffer.getvalue())

    def test_live_run_with_missing_config_fails_cleanly(self) -> None:
        import os
        from unittest import mock

        buffer = io.StringIO()
        with (
            mock.patch.dict(os.environ, {}, clear=True),
            mock.patch("tests.run_eval._load_dotenv_if_available"),  # ignore any local .env
            contextlib.redirect_stderr(buffer),
        ):
            code = main(["--client", "foundry", "--confirm-live", "--no-save"])
        self.assertEqual(code, 2)
        self.assertIn("FOUNDRY_PROJECT_ENDPOINT", buffer.getvalue())

    def test_limit_runs_a_subset_and_says_so(self) -> None:
        code, out = self._run_main("--client", "stub", "--limit", "5", "--no-save")
        self.assertEqual(code, 0)
        self.assertIn("Tickets: 5", out)
        self.assertIn("subset run (first 5 tickets)", out)

    def test_limit_must_be_positive(self) -> None:
        with self.assertRaises(ValueError):
            run_evaluation(StubClient(default_builder=make_label_replay_builder(LABELS)), limit=0)


if __name__ == "__main__":
    unittest.main()
