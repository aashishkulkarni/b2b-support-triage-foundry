"""Tests for priority and SLA logic. Pure functions, no Azure.

Run:  python -m unittest discover -s tests -t .
"""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from app.priority import (
    IMPACTS,
    PRIORITY_MATRIX,
    TIERS,
    compute_priority,
    compute_sla_deadline,
    format_timestamp,
    is_sla_at_risk,
    parse_timestamp,
)

UTC = timezone.utc
CREATED = datetime(2026, 3, 10, 8, 0, tzinfo=UTC)


class PriorityTests(unittest.TestCase):
    def test_full_matrix(self) -> None:
        expected = {
            ("Gold", "all_users"): "P1",
            ("Gold", "multiple_users"): "P1",
            ("Gold", "single_user"): "P2",
            ("Silver", "all_users"): "P1",
            ("Silver", "multiple_users"): "P2",
            ("Silver", "single_user"): "P3",
            ("Bronze", "all_users"): "P2",
            ("Bronze", "multiple_users"): "P3",
            ("Bronze", "single_user"): "P4",
        }
        for (tier, impact), priority in expected.items():
            with self.subTest(tier=tier, impact=impact):
                self.assertEqual(compute_priority(tier, impact), priority)

    def test_matrix_is_complete(self) -> None:
        self.assertEqual(set(PRIORITY_MATRIX), set(TIERS))
        for tier in TIERS:
            self.assertEqual(set(PRIORITY_MATRIX[tier]), set(IMPACTS))

    def test_wider_impact_never_lowers_priority(self) -> None:
        order = {"P1": 1, "P2": 2, "P3": 3, "P4": 4}
        for tier in TIERS:
            single = order[compute_priority(tier, "single_user")]
            multiple = order[compute_priority(tier, "multiple_users")]
            wide = order[compute_priority(tier, "all_users")]
            self.assertGreaterEqual(single, multiple)
            self.assertGreaterEqual(multiple, wide)

    def test_higher_tier_never_lowers_priority(self) -> None:
        order = {"P1": 1, "P2": 2, "P3": 3, "P4": 4}
        for impact in IMPACTS:
            gold = order[compute_priority("Gold", impact)]
            silver = order[compute_priority("Silver", impact)]
            bronze = order[compute_priority("Bronze", impact)]
            self.assertLessEqual(gold, silver)
            self.assertLessEqual(silver, bronze)

    def test_unknown_values_raise(self) -> None:
        for tier, impact in [("Platinum", "all_users"), ("gold", "all_users"), ("Gold", "everyone"), ("", ""), ("Gold", "")]:
            with self.subTest(tier=tier, impact=impact):
                with self.assertRaises(ValueError):
                    compute_priority(tier, impact)


class TimestampTests(unittest.TestCase):
    def test_parse_and_format_round_trip(self) -> None:
        moment = parse_timestamp("2026-03-10T11:20:00Z")
        self.assertEqual(moment, datetime(2026, 3, 10, 11, 20, tzinfo=UTC))
        self.assertEqual(format_timestamp(moment), "2026-03-10T11:20:00Z")

    def test_offsets_are_converted_to_utc(self) -> None:
        moment = parse_timestamp("2026-03-10T16:50:00+05:30")
        self.assertEqual(format_timestamp(moment), "2026-03-10T11:20:00Z")

    def test_naive_timestamps_are_rejected(self) -> None:
        with self.assertRaises(ValueError):
            parse_timestamp("2026-03-10T11:20:00")
        with self.assertRaises(ValueError):
            format_timestamp(datetime(2026, 3, 10, 11, 20))

    def test_garbage_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            parse_timestamp("yesterday")


class SlaDeadlineTests(unittest.TestCase):
    def test_deadline_is_created_plus_sla_hours(self) -> None:
        self.assertEqual(compute_sla_deadline(CREATED, 4), datetime(2026, 3, 10, 12, 0, tzinfo=UTC))
        self.assertEqual(compute_sla_deadline(CREATED, 24), datetime(2026, 3, 11, 8, 0, tzinfo=UTC))

    def test_fractional_hours(self) -> None:
        self.assertEqual(compute_sla_deadline(CREATED, 0.5), datetime(2026, 3, 10, 8, 30, tzinfo=UTC))

    def test_invalid_inputs(self) -> None:
        for hours in (0, -1):
            with self.assertRaises(ValueError):
                compute_sla_deadline(CREATED, hours)
        with self.assertRaises(ValueError):
            compute_sla_deadline(datetime(2026, 3, 10, 8, 0), 4)


class SlaAtRiskTests(unittest.TestCase):
    def test_below_threshold_is_not_at_risk(self) -> None:
        as_of = CREATED + timedelta(hours=2, minutes=59)  # 4h SLA, threshold is 3h
        self.assertFalse(is_sla_at_risk(CREATED, as_of, 4))

    def test_exactly_at_threshold_is_at_risk(self) -> None:
        self.assertTrue(is_sla_at_risk(CREATED, CREATED + timedelta(hours=3), 4))
        self.assertTrue(is_sla_at_risk(CREATED, CREATED + timedelta(hours=6), 8))
        self.assertTrue(is_sla_at_risk(CREATED, CREATED + timedelta(hours=18), 24))

    def test_just_past_threshold_is_at_risk(self) -> None:
        self.assertTrue(is_sla_at_risk(CREATED, CREATED + timedelta(hours=3, seconds=1), 4))

    def test_breached_deadline_is_at_risk(self) -> None:
        self.assertTrue(is_sla_at_risk(CREATED, CREATED + timedelta(hours=4), 4))
        self.assertTrue(is_sla_at_risk(CREATED, CREATED + timedelta(hours=40), 4))

    def test_just_created_is_not_at_risk(self) -> None:
        self.assertFalse(is_sla_at_risk(CREATED, CREATED, 4))

    def test_future_dated_ticket_is_not_at_risk(self) -> None:
        self.assertFalse(is_sla_at_risk(CREATED, CREATED - timedelta(hours=1), 4))

    def test_same_elapsed_time_differs_by_sla_hours(self) -> None:
        as_of = CREATED + timedelta(hours=5)
        self.assertTrue(is_sla_at_risk(CREATED, as_of, 6))
        self.assertFalse(is_sla_at_risk(CREATED, as_of, 24))

    def test_custom_fraction(self) -> None:
        as_of = CREATED + timedelta(hours=2)
        self.assertTrue(is_sla_at_risk(CREATED, as_of, 4, at_risk_fraction=0.5))
        self.assertFalse(is_sla_at_risk(CREATED, as_of, 4, at_risk_fraction=0.75))

    def test_invalid_inputs(self) -> None:
        as_of = CREATED + timedelta(hours=1)
        with self.assertRaises(ValueError):
            is_sla_at_risk(CREATED, as_of, 0)
        with self.assertRaises(ValueError):
            is_sla_at_risk(CREATED, as_of, 4, at_risk_fraction=0)
        with self.assertRaises(ValueError):
            is_sla_at_risk(CREATED, as_of, 4, at_risk_fraction=1.5)
        with self.assertRaises(ValueError):
            is_sla_at_risk(datetime(2026, 3, 10, 8, 0), as_of, 4)
        with self.assertRaises(ValueError):
            is_sla_at_risk(CREATED, datetime(2026, 3, 10, 9, 0), 4)


if __name__ == "__main__":
    unittest.main()
