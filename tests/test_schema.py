"""Tests for model-output and final-record validation. No Azure."""

from __future__ import annotations

import copy
import json
import unittest

from app.schema import (
    FINAL_FIELDS,
    MODEL_FIELDS,
    MODEL_OUTPUT_JSON_SCHEMA,
    parse_model_output,
    validate_final_record,
)

VALID_MODEL = {
    "category": "incident",
    "impact": "single_user",
    "missing_info": ["The exact error message"],
    "related_tickets": [],
    "duplicate_of_incident": None,
    "draft_reply": "Thank you for contacting us. Could you send the exact error message?",
}

VALID_FINAL = {
    "account": "ACC-1001",
    "category": "incident",
    "impact": "single_user",
    "priority": "P2",
    "sla_deadline": "2026-03-10T15:20:00Z",
    "needs_human": False,
    "escalate_to": None,
    "related_tickets": [],
    "missing_info": ["The exact error message"],
    "draft_reply": "Thank you for contacting us.",
}


def _raw(**overrides: object) -> str:
    data = copy.deepcopy(VALID_MODEL)
    data.update(overrides)
    return json.dumps(data)


class ParseModelOutputTests(unittest.TestCase):
    def test_valid_output_is_accepted(self) -> None:
        output, problems = parse_model_output(_raw())
        self.assertEqual(problems, [])
        assert output is not None
        self.assertEqual(output.category, "incident")
        self.assertEqual(output.missing_info, ("The exact error message",))
        self.assertIsNone(output.duplicate_of_incident)

    def test_valid_duplicate_incident_string(self) -> None:
        output, problems = parse_model_output(_raw(duplicate_of_incident="INC-2001"))
        self.assertEqual(problems, [])
        assert output is not None
        self.assertEqual(output.duplicate_of_incident, "INC-2001")

    def test_not_json_is_rejected(self) -> None:
        for raw in ["", "not json", "{'category': 'incident'}", "{"]:
            with self.subTest(raw=raw):
                output, problems = parse_model_output(raw)
                self.assertIsNone(output)
                self.assertTrue(problems)

    def test_code_fenced_json_is_rejected_not_repaired(self) -> None:
        output, problems = parse_model_output("```json\n" + _raw() + "\n```")
        self.assertIsNone(output)
        self.assertTrue(problems)

    def test_non_text_and_non_object_are_rejected(self) -> None:
        for raw in [None, 5, b"{}", "[]", '"text"', "null"]:
            with self.subTest(raw=raw):
                output, problems = parse_model_output(raw)
                self.assertIsNone(output)
                self.assertTrue(problems)

    def test_missing_fields_are_rejected(self) -> None:
        for field in MODEL_FIELDS:
            data = copy.deepcopy(VALID_MODEL)
            del data[field]
            with self.subTest(field=field):
                output, problems = parse_model_output(json.dumps(data))
                self.assertIsNone(output)
                self.assertIn(field, problems[0])

    def test_model_may_not_set_priority_or_sla(self) -> None:
        for extra in ("priority", "sla_deadline", "needs_human", "escalate_to", "account"):
            with self.subTest(extra=extra):
                output, problems = parse_model_output(_raw(**{extra: "x"}))
                self.assertIsNone(output)
                self.assertIn(extra, problems[0])

    def test_bad_values_are_rejected(self) -> None:
        bad = [
            {"category": "security"},
            {"category": "Incident"},
            {"category": None},
            {"impact": "everyone"},
            {"impact": ""},
            {"missing_info": "one string"},
            {"missing_info": [1, 2]},
            {"related_tickets": "H-1"},
            {"related_tickets": [None]},
            {"duplicate_of_incident": 2001},
            {"draft_reply": ""},
            {"draft_reply": "   "},
            {"draft_reply": 5},
            {"draft_reply": "x" * 5000},
        ]
        for overrides in bad:
            with self.subTest(overrides=overrides):
                output, problems = parse_model_output(_raw(**overrides))
                self.assertIsNone(output)
                self.assertTrue(problems)

    def test_json_schema_matches_field_list(self) -> None:
        self.assertEqual(set(MODEL_OUTPUT_JSON_SCHEMA["properties"]), set(MODEL_FIELDS))
        self.assertEqual(set(MODEL_OUTPUT_JSON_SCHEMA["required"]), set(MODEL_FIELDS))
        self.assertFalse(MODEL_OUTPUT_JSON_SCHEMA["additionalProperties"])


class ValidateFinalRecordTests(unittest.TestCase):
    def test_valid_record(self) -> None:
        self.assertEqual(validate_final_record(VALID_FINAL), [])

    def test_valid_escalated_record(self) -> None:
        record = dict(VALID_FINAL, needs_human=True, escalate_to="account_manager")
        self.assertEqual(validate_final_record(record), [])

    def test_field_list_matches_required_schema(self) -> None:
        self.assertEqual(
            list(FINAL_FIELDS),
            [
                "account", "category", "impact", "priority", "sla_deadline", "needs_human",
                "escalate_to", "related_tickets", "missing_info", "draft_reply",
            ],
        )

    def test_missing_and_extra_fields(self) -> None:
        for field in FINAL_FIELDS:
            record = {k: v for k, v in VALID_FINAL.items() if k != field}
            with self.subTest(missing=field):
                self.assertTrue(validate_final_record(record))
        self.assertTrue(validate_final_record(dict(VALID_FINAL, notes="x")))

    def test_bad_values(self) -> None:
        bad = [
            {"account": ""},
            {"category": "other_thing"},
            {"impact": "some"},
            {"priority": "P5"},
            {"priority": "p1"},
            {"sla_deadline": "2026-03-10 15:20"},
            {"sla_deadline": "2026-03-10T15:20:00"},
            {"sla_deadline": "2026-13-10T15:20:00Z"},
            {"needs_human": "yes"},
            {"needs_human": 1},
            {"escalate_to": "support"},
            {"needs_human": True, "escalate_to": None},
            {"needs_human": False, "escalate_to": "account_manager"},
            {"related_tickets": "H-1"},
            {"missing_info": [None]},
            {"draft_reply": ""},
        ]
        for overrides in bad:
            with self.subTest(overrides=overrides):
                self.assertTrue(validate_final_record(dict(VALID_FINAL, **overrides)))

    def test_non_object(self) -> None:
        for value in (None, [], "x", 5):
            with self.subTest(value=value):
                self.assertTrue(validate_final_record(value))


if __name__ == "__main__":
    unittest.main()
