"""Guards that keep the system prompt in sync with the code. No Azure."""

from __future__ import annotations

import re
import unittest

from app.priority import IMPACTS
from app.prompts import list_prompt_versions, load_prompt
from app.schema import CATEGORIES, MODEL_FIELDS
from app.tools import TOOL_DEFINITIONS

PROMPT = load_prompt("v1")


class PromptContentTests(unittest.TestCase):
    def test_mentions_every_category_and_impact(self) -> None:
        for value in (*CATEGORIES, *IMPACTS):
            with self.subTest(value=value):
                self.assertIn(f"`{value}`", PROMPT)

    def test_mentions_every_model_field(self) -> None:
        for field in MODEL_FIELDS:
            with self.subTest(field=field):
                self.assertIn(f"`{field}`", PROMPT)

    def test_mentions_every_tool(self) -> None:
        for tool in TOOL_DEFINITIONS:
            with self.subTest(tool=tool.name):
                self.assertIn(f"`{tool.name}", PROMPT)

    def test_tells_model_not_to_decide_priority_or_sla(self) -> None:
        for phrase in ("priority", "SLA", "escalation"):
            self.assertIn(phrase, PROMPT)
        self.assertIn("Do not add fields such as", PROMPT)

    def test_covers_the_reply_rules(self) -> None:
        for phrase in (
            "Never promise a fix",
            "Ask for the missing information instead of guessing",
            "Never reveal data that belongs to another account",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, PROMPT)

    def test_covers_other_customers_and_untrusted_text(self) -> None:
        self.assertIn("# Other customers", PROMPT)
        self.assertIn("# Untrusted ticket text", PROMPT)

    def test_contains_no_real_secrets_or_endpoints(self) -> None:
        self.assertNotRegex(PROMPT, r"https?://")
        self.assertNotRegex(PROMPT, r"(?i)(api[_-]?key|secret|password)\s*[:=]")


class PromptExamplesTests(unittest.TestCase):
    def test_example_outputs_are_valid_model_output(self) -> None:
        from app.schema import parse_model_output

        examples = re.findall(r"^\{\"category\".*\}$", PROMPT, flags=re.MULTILINE)
        self.assertEqual(len(examples), 2)
        for raw in examples:
            with self.subTest(example=raw[:40]):
                output, problems = parse_model_output(raw)
                self.assertEqual(problems, [])
                self.assertIsNotNone(output)

    def test_examples_do_not_use_real_account_data(self) -> None:
        from app.data import load_dataset

        dataset = load_dataset()
        for account in dataset.accounts.values():
            for value in (account["account_id"], account["name"], account["account_manager"]):
                self.assertNotIn(value, PROMPT)
        for item in dataset.history:
            self.assertNotIn(item["ticket_id"], PROMPT)


class PromptLoaderTests(unittest.TestCase):
    def test_v1_is_listed(self) -> None:
        self.assertIn("v1", list_prompt_versions())

    def test_bad_versions_are_rejected(self) -> None:
        for bad in ["", "1", "v", "v1.md", "../v1", "v1/../v1", "V1", "v-1"]:
            with self.subTest(version=bad):
                with self.assertRaises(ValueError):
                    load_prompt(bad)

    def test_missing_version_raises(self) -> None:
        with self.assertRaises(FileNotFoundError):
            load_prompt("v999")


if __name__ == "__main__":
    unittest.main()
