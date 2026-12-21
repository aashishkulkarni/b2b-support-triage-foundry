"""Tests for the Foundry client using fake SDK objects. No Azure, no network.

The fakes mimic only the parts of the Azure/OpenAI SDK the client uses, as shown
in the Microsoft Learn function-calling guide. A live run is the only way to prove
the real service accepts the calls; these tests prove our logic around them.
"""

from __future__ import annotations

import json
import os
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

from app.client import TriageRequest
from app.data import load_dataset, load_tickets
from app.foundry_client import (
    ENV_ENDPOINT,
    ENV_MODEL,
    FoundryClient,
    FoundryConfig,
    FoundryConfigError,
    FoundryRunError,
    TokenBudgetExceeded,
    build_sdk_definition,
)
from app.pipeline import TriagePipeline
from app.prompts import load_prompt
from app.schema import MODEL_OUTPUT_JSON_SCHEMA
from app.tools import TOOL_DEFINITIONS, ScopedTools

DATASET = load_dataset()
TICKETS = {t["ticket_id"]: t for t in load_tickets()}
CONFIG = FoundryConfig(endpoint="https://example.invalid/api/projects/demo", model="demo-deployment")

GOOD_OUTPUT = json.dumps(
    {
        "category": "access_request",
        "impact": "single_user",
        "missing_info": ["The new user's email address"],
        "related_tickets": [],
        "duplicate_of_incident": None,
        "draft_reply": "Thank you for contacting us. Could you send the new user's email address?",
    }
)


def _usage(total: int = 150) -> SimpleNamespace:
    return SimpleNamespace(input_tokens=total - 50, output_tokens=50, total_tokens=total)


def _text(text: str, usage: SimpleNamespace | None = None, status: str = "completed") -> SimpleNamespace:
    return SimpleNamespace(output=[], output_text=text, usage=usage or _usage(), status=status, error=None)


def _calls(*calls: tuple[str, str, str]) -> SimpleNamespace:
    """A response asking for function calls: (call_id, name, arguments_json)."""
    items = [
        SimpleNamespace(type="function_call", call_id=cid, name=name, arguments=args)
        for cid, name, args in calls
    ]
    return SimpleNamespace(output=items, output_text="", usage=_usage(), status="completed", error=None)


class FakeOpenAI:
    def __init__(self, responses: list[SimpleNamespace]) -> None:
        self._responses = list(responses)
        self.create_calls: list[dict[str, Any]] = []
        self.deleted_conversations: list[str] = []
        self.closed = False
        self.responses = SimpleNamespace(create=self._create)
        self.conversations = SimpleNamespace(create=self._conv_create, delete=self._conv_delete)

    def _create(self, **kwargs: Any) -> SimpleNamespace:
        self.create_calls.append(kwargs)
        return self._responses.pop(0)

    def _conv_create(self) -> SimpleNamespace:
        return SimpleNamespace(id=f"conv-{len(self.deleted_conversations) + 1}")

    def _conv_delete(self, conversation_id: str) -> None:
        self.deleted_conversations.append(conversation_id)

    def close(self) -> None:
        self.closed = True


class FakeProject:
    def __init__(self, responses: list[SimpleNamespace]) -> None:
        self.openai = FakeOpenAI(responses)
        self.created: list[dict[str, Any]] = []
        self.deleted: list[dict[str, Any]] = []
        self.openai_agent_names: list[str] = []
        self.agents = SimpleNamespace(create_version=self._create, delete_version=self._delete)

    def _create(self, **kwargs: Any) -> SimpleNamespace:
        self.created.append(kwargs)
        return SimpleNamespace(name=kwargs["agent_name"], version="7")

    def _delete(self, **kwargs: Any) -> None:
        self.deleted.append(kwargs)

    def get_openai_client(self, agent_name: str) -> FakeOpenAI:
        self.openai_agent_names.append(agent_name)
        return self.openai


def _fake_definition(**kwargs: Any) -> dict[str, Any]:
    return dict(kwargs)


def _client(responses: list[SimpleNamespace], **kwargs: Any) -> tuple[FoundryClient, FakeProject]:
    project = FakeProject(responses)
    client = FoundryClient(CONFIG, "v1", project=project, definition_builder=_fake_definition, **kwargs)
    return client, project


def _request(ticket_id: str = "T-002") -> TriageRequest:
    t = TICKETS[ticket_id]
    return TriageRequest(t["ticket_id"], t["account_id"], t["subject"], t["body"], t["created_at"])


class ConfigTests(unittest.TestCase):
    def test_reads_environment(self) -> None:
        config = FoundryConfig.from_env({ENV_ENDPOINT: " https://x.invalid/p ", ENV_MODEL: "m1"})
        self.assertEqual(config, FoundryConfig("https://x.invalid/p", "m1"))

    def test_missing_variables_are_named_without_values(self) -> None:
        with self.assertRaises(FoundryConfigError) as ctx:
            FoundryConfig.from_env({ENV_ENDPOINT: "https://secret.invalid", ENV_MODEL: "  "})
        message = str(ctx.exception)
        self.assertIn(ENV_MODEL, message)
        self.assertNotIn(ENV_ENDPOINT, message)  # only the missing variable is named
        self.assertNotIn("secret.invalid", message)  # values are never shown

    def test_both_missing(self) -> None:
        with self.assertRaises(FoundryConfigError) as ctx:
            FoundryConfig.from_env({})
        self.assertIn(ENV_ENDPOINT, str(ctx.exception))
        self.assertIn(ENV_MODEL, str(ctx.exception))

    def test_defaults_to_process_environment(self) -> None:
        with mock.patch.dict(os.environ, {ENV_ENDPOINT: "https://e.invalid", ENV_MODEL: "dep"}, clear=True):
            self.assertEqual(FoundryConfig.from_env().model, "dep")

    def test_source_has_no_hardcoded_endpoints_or_keys(self) -> None:
        source = (Path(__file__).resolve().parent.parent / "app" / "foundry_client.py").read_text()
        for forbidden in ("services.ai.azure.com", "openai.azure.com", "api_key=", "subscriptions/"):
            self.assertNotIn(forbidden, source)


class LifecycleTests(unittest.TestCase):
    def test_open_creates_agent_with_prompt_tools_and_schema(self) -> None:
        client, project = _client([])
        client.open()
        self.assertEqual(len(project.created), 1)
        call = project.created[0]
        self.assertEqual(call["agent_name"], "ticket-triage-v1")
        definition = call["definition"]
        self.assertEqual(definition["model"], "demo-deployment")
        self.assertEqual(definition["instructions"], load_prompt("v1"))
        self.assertEqual(definition["tool_definitions"], TOOL_DEFINITIONS)
        self.assertEqual(definition["output_schema"], MODEL_OUTPUT_JSON_SCHEMA)
        self.assertEqual(project.openai_agent_names, ["ticket-triage-v1"])

    def test_open_twice_creates_one_agent(self) -> None:
        client, project = _client([])
        client.open()
        client.open()
        self.assertEqual(len(project.created), 1)

    def test_close_deletes_the_agent_version_once(self) -> None:
        client, project = _client([])
        client.open()
        client.close()
        client.close()
        self.assertEqual(project.deleted, [{"agent_name": "ticket-triage-v1", "agent_version": "7"}])
        self.assertTrue(project.openai.closed)

    def test_context_manager_cleans_up_after_an_error(self) -> None:
        client, project = _client([])
        with self.assertRaises(RuntimeError):
            with client:
                raise RuntimeError("boom")
        self.assertEqual(len(project.deleted), 1)

    def test_cleanup_errors_do_not_mask_or_block(self) -> None:
        client, project = _client([])
        client.open()
        project.agents.delete_version = mock.Mock(side_effect=RuntimeError("delete failed"))
        project.openai.close = mock.Mock(side_effect=RuntimeError("close failed"))
        client.close()  # must not raise

    def test_classify_before_open_is_an_error(self) -> None:
        client, _ = _client([])
        tools = ScopedTools(DATASET, "ACC-1001")
        with self.assertRaises(FoundryRunError):
            client.classify(_request("T-002"), tools)


class ClassifyTests(unittest.TestCase):
    def _classify(self, responses: list[SimpleNamespace], ticket_id: str = "T-002", **kwargs: Any):
        client, project = _client(responses, **kwargs)
        tools = ScopedTools(DATASET, TICKETS[ticket_id]["account_id"])
        with client:
            result = client.classify(_request(ticket_id), tools)
        return result, project, tools, client

    def test_plain_answer_without_tools(self) -> None:
        result, project, tools, _ = self._classify([_text(GOOD_OUTPUT)])
        self.assertEqual(result, GOOD_OUTPUT)
        self.assertEqual(tools.calls, [])
        self.assertEqual(project.openai.deleted_conversations, ["conv-1"])

    def test_ticket_message_has_account_id_and_no_labels(self) -> None:
        _, project, _, _ = self._classify([_text(GOOD_OUTPUT)])
        first = project.openai.create_calls[0]
        self.assertEqual(first["conversation"], "conv-1")
        self.assertTrue(first["input"].startswith("Account ID: ACC-1001"))
        self.assertIn(TICKETS["T-002"]["body"], first["input"])
        self.assertNotIn("category", first["input"].lower().split("ticket text:")[0])
        self.assertNotIn("max_output_tokens", first)

    def test_tool_calls_run_through_scoped_tools_and_results_go_back(self) -> None:
        responses = [
            _calls(
                ("call-a", "get_ticket_history", json.dumps({"account_id": "ACC-1001"})),
                ("call-b", "get_open_incidents", "{}"),
            ),
            _text(GOOD_OUTPUT),
        ]
        result, project, tools, _ = self._classify(responses)
        self.assertEqual(result, GOOD_OUTPUT)
        self.assertEqual([c["tool"] for c in tools.calls], ["get_ticket_history", "get_open_incidents"])
        second = project.openai.create_calls[1]
        self.assertEqual(second["conversation"], "conv-1")
        outputs = second["input"]
        self.assertEqual([o["type"] for o in outputs], ["function_call_output"] * 2)
        self.assertEqual([o["call_id"] for o in outputs], ["call-a", "call-b"])
        self.assertIn("tickets", json.loads(outputs[0]["output"]))
        self.assertIn("incidents", json.loads(outputs[1]["output"]))

    def test_model_asking_for_another_account_is_refused_in_code(self) -> None:
        responses = [
            _calls(("c1", "get_account", json.dumps({"account_id": "ACC-1002"}))),
            _text(GOOD_OUTPUT),
        ]
        _, project, tools, _ = self._classify(responses)
        sent = project.openai.create_calls[1]["input"][0]
        self.assertEqual(json.loads(sent["output"])["error"], "access_denied")
        self.assertEqual(len(tools.denied_attempts), 1)
        blob = json.dumps(project.openai.create_calls)
        for marker in ("Cedarline", "Marcus Oyelaran", "H-1002"):
            self.assertNotIn(marker, blob)

    def test_bad_tool_arguments_and_unknown_tools_become_error_results(self) -> None:
        responses = [
            _calls(
                ("c1", "get_account", "not json"),
                ("c2", "get_account", "[1, 2]"),
                ("c3", "delete_everything", "{}"),
                ("c4", "get_account", None),  # type: ignore[arg-type]
            ),
            _text(GOOD_OUTPUT),
        ]
        _, project, _, _ = self._classify(responses)
        results = [json.loads(o["output"]) for o in project.openai.create_calls[1]["input"]]
        self.assertEqual([r["error"] for r in results], ["invalid_arguments", "invalid_arguments", "unknown_tool", "invalid_arguments"])

    def test_too_many_tool_rounds_fails_and_still_cleans_up(self) -> None:
        looping = [_calls((f"c{i}", "get_open_incidents", "{}")) for i in range(10)]
        client, project = _client(looping, max_tool_rounds=2)
        tools = ScopedTools(DATASET, "ACC-1001")
        with client:
            with self.assertRaises(FoundryRunError):
                client.classify(_request(), tools)
        self.assertEqual(len(project.openai.create_calls), 3)  # initial + 2 rounds
        self.assertEqual(project.openai.deleted_conversations, ["conv-1"])

    def test_failed_response_status_raises(self) -> None:
        for status in ("failed", "incomplete", "cancelled"):
            with self.subTest(status=status):
                client, project = _client([_text("", status=status)])
                with client:
                    with self.assertRaises(FoundryRunError):
                        client.classify(_request(), ScopedTools(DATASET, "ACC-1001"))
                self.assertEqual(project.openai.deleted_conversations, ["conv-1"])

    def test_max_output_tokens_is_passed_when_set(self) -> None:
        _, project, _, _ = self._classify([_text(GOOD_OUTPUT)], max_output_tokens=900)
        self.assertEqual(project.openai.create_calls[0]["max_output_tokens"], 900)


class UsageAndBudgetTests(unittest.TestCase):
    def test_usage_accumulates(self) -> None:
        client, _ = _client([_calls(("c1", "get_open_incidents", "{}")), _text(GOOD_OUTPUT)])
        with client:
            client.classify(_request(), ScopedTools(DATASET, "ACC-1001"))
        self.assertEqual(
            client.usage, {"input_tokens": 200, "output_tokens": 100, "total_tokens": 300, "responses": 2}
        )

    def test_budget_stops_further_calls(self) -> None:
        client, project = _client(
            [_calls(("c1", "get_open_incidents", "{}")), _text(GOOD_OUTPUT), _text(GOOD_OUTPUT)],
            max_total_tokens=200,
        )
        with client:
            # The budget is checked before each call: 150 < 200 allows the second call.
            client.classify(_request(), ScopedTools(DATASET, "ACC-1001"))
            self.assertEqual(len(project.openai.create_calls), 2)
            # Now 300 >= 200, so the next ticket is refused without calling the service.
            with self.assertRaises(TokenBudgetExceeded):
                client.classify(_request(), ScopedTools(DATASET, "ACC-1001"))
            self.assertEqual(len(project.openai.create_calls), 2)

    def test_missing_usage_is_tolerated(self) -> None:
        response = _text(GOOD_OUTPUT)
        response.usage = None
        client, _ = _client([response])
        with client:
            client.classify(_request(), ScopedTools(DATASET, "ACC-1001"))
        self.assertEqual(client.usage["total_tokens"], 0)
        self.assertEqual(client.usage["responses"], 1)


class PipelineIntegrationTests(unittest.TestCase):
    def test_pipeline_produces_a_valid_record_from_a_fake_foundry_run(self) -> None:
        responses = [
            _calls(("c1", "get_ticket_history", json.dumps({"account_id": "ACC-1001"}))),
            _text(GOOD_OUTPUT),
        ]
        client, _ = _client(responses)
        with client:
            result = TriagePipeline(client, DATASET).process_ticket(TICKETS["T-002"])
        self.assertTrue(result.ok, result.errors)
        assert result.record is not None
        self.assertEqual(result.record["priority"], "P2")  # Gold + single_user
        self.assertEqual(result.details["client"], "foundry")

    def test_budget_exhaustion_fails_tickets_without_stopping_the_batch(self) -> None:
        client, _ = _client([_text(GOOD_OUTPUT)] * 5, max_total_tokens=150)
        with client:
            results = TriagePipeline(client, DATASET).process_all([TICKETS["T-002"], TICKETS["T-016"]])
        self.assertEqual([r.ok for r in results], [True, False])
        self.assertIn("TokenBudgetExceeded", results[1].errors[0])


try:
    import azure.ai.projects  # noqa: F401

    HAVE_SDK = True
except ImportError:  # the SDK is optional for everything except live runs
    HAVE_SDK = False


@unittest.skipUnless(HAVE_SDK, "azure-ai-projects is not installed")
class RealSdkObjectsTests(unittest.TestCase):
    """Check we build real SDK objects correctly. Still no network or Azure."""

    def test_definition_is_built_from_real_sdk_models(self) -> None:
        definition = build_sdk_definition(
            model="demo-deployment",
            instructions="Test instructions.",
            tool_definitions=TOOL_DEFINITIONS,
            output_schema=MODEL_OUTPUT_JSON_SCHEMA,
            temperature=0.0,
        )
        self.assertEqual(definition.model, "demo-deployment")
        self.assertEqual(definition.instructions, "Test instructions.")
        self.assertEqual(definition.temperature, 0.0)
        self.assertEqual([t.name for t in definition.tools], [d.name for d in TOOL_DEFINITIONS])
        self.assertTrue(all(t.strict for t in definition.tools))
        self.assertEqual(definition.text.format.name, "triage_model_output")
        self.assertEqual(definition.text.format.schema, MODEL_OUTPUT_JSON_SCHEMA)
        self.assertTrue(definition.text.format.strict)

    def test_definition_serialises_to_json(self) -> None:
        definition = build_sdk_definition(
            model="m", instructions="i", tool_definitions=TOOL_DEFINITIONS, output_schema=MODEL_OUTPUT_JSON_SCHEMA
        )
        payload = definition.as_dict()
        self.assertEqual(payload["kind"], "prompt")
        self.assertEqual(len(payload["tools"]), 3)

    def test_project_client_accepts_allow_preview(self) -> None:
        from azure.ai.projects import AIProjectClient

        class DummyCredential:
            def get_token(self, *scopes: str, **kwargs: Any) -> Any:
                raise AssertionError("no network or token calls are expected")

        project = AIProjectClient(endpoint=CONFIG.endpoint, credential=DummyCredential(), allow_preview=True)  # type: ignore[arg-type]
        self.assertTrue(hasattr(project, "agents"))
        project.close()


if __name__ == "__main__":
    unittest.main()
