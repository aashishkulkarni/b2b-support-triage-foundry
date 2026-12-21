"""Microsoft Foundry model client.

Hosts the system prompt, model and tool definitions in a Foundry prompt agent and
runs one conversation per ticket. The tools themselves run HERE, in Python, through
the account-scoped ``ScopedTools``, so Foundry never decides which account's data
is returned.

Flow per ticket (pattern from the Microsoft Learn "function calling" guide,
``azure-ai-projects`` 2.x):

1. ``open()``: create an agent version (model, instructions, function tools,
   JSON-schema output) and get an OpenAI client pointed at that agent.
2. ``classify()``: create a conversation, send the ticket, and while the model
   asks for function calls, run them with ``ScopedTools.call`` and send back
   ``function_call_output`` items. Return the final text.
3. ``close()``: delete the agent version.

Configuration comes only from environment variables. Sign-in uses Entra ID
(``DefaultAzureCredential``, for example after ``az login``); there are no keys.

Cost controls: a cap on tool-call rounds per ticket, a cap on total tokens for the
whole client, and optional per-response output limit. Azure SDK packages are
imported only when a real client is opened, so the rest of the project and its
tests run without them.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from app.client import TriageRequest
from app.prompts import load_prompt
from app.schema import MODEL_OUTPUT_JSON_SCHEMA
from app.tools import TOOL_DEFINITIONS, ScopedTools, ToolDefinition

ENV_ENDPOINT = "FOUNDRY_PROJECT_ENDPOINT"
ENV_MODEL = "FOUNDRY_MODEL_NAME"

DEFAULT_MAX_TOOL_ROUNDS = 6
DEFAULT_MAX_TOTAL_TOKENS = 1_500_000
OUTPUT_FORMAT_NAME = "triage_model_output"

DefinitionBuilder = Callable[..., Any]


class FoundryConfigError(RuntimeError):
    """A required environment variable is missing."""


class FoundryRunError(RuntimeError):
    """The Foundry run failed or did not finish."""


class TokenBudgetExceeded(FoundryRunError):
    """The client's total token budget has been used up."""


@dataclass(frozen=True)
class FoundryConfig:
    """Where to find the Foundry project and which model deployment to use.

    Attributes:
        endpoint: The Foundry project endpoint URL.
        model: The model deployment name in that project.
    """

    endpoint: str
    model: str

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "FoundryConfig":
        """Read the configuration from environment variables.

        Raises:
            FoundryConfigError: Naming each missing variable. Values are never shown.
        """
        env = os.environ if environ is None else environ
        values = {name: (env.get(name) or "").strip() for name in (ENV_ENDPOINT, ENV_MODEL)}
        missing = [name for name, value in values.items() if not value]
        if missing:
            raise FoundryConfigError(
                "Missing environment variable(s): " + ", ".join(missing)
                + ". See .env.example for the variable names."
            )
        return cls(endpoint=values[ENV_ENDPOINT], model=values[ENV_MODEL])


def build_sdk_definition(
    *,
    model: str,
    instructions: str,
    tool_definitions: tuple[ToolDefinition, ...],
    output_schema: Mapping[str, Any],
    temperature: float | None = None,
) -> Any:
    """Build the real ``PromptAgentDefinition`` (imports the Azure SDK)."""
    from azure.ai.projects.models import (
        FunctionTool,
        PromptAgentDefinition,
        PromptAgentDefinitionTextOptions,
        TextResponseFormatJsonSchema,
    )

    tools = [
        FunctionTool(name=d.name, description=d.description, parameters=d.parameters, strict=True)
        for d in tool_definitions
    ]
    text = PromptAgentDefinitionTextOptions(
        format=TextResponseFormatJsonSchema(
            name=OUTPUT_FORMAT_NAME,
            schema=dict(output_schema),
            strict=True,
            description="The triage fields the model decides for one support ticket.",
        )
    )
    extra: dict[str, Any] = {} if temperature is None else {"temperature": temperature}
    return PromptAgentDefinition(
        model=model, instructions=instructions, tools=tools, text=text, **extra
    )


class FoundryClient:
    """Runs tickets against a Foundry prompt agent. Implements ``ModelClient``.

    Use as a context manager so the agent version is always cleaned up::

        with FoundryClient(FoundryConfig.from_env(), "v1") as client:
            ...

    Args:
        config: Endpoint and model deployment name.
        prompt_version: Which ``prompts/<version>.md`` to host as the instructions.
        max_tool_rounds: Most tool-call rounds allowed for one ticket.
        max_total_tokens: Token budget for this client. Once reached, further calls
            raise ``TokenBudgetExceeded`` (the pipeline records that ticket as failed).
        max_output_tokens: Optional per-response output cap.
        temperature: Optional sampling temperature for the agent definition.
        project: An already-built project client (used by tests). If omitted, one is
            created with ``DefaultAzureCredential`` when the client is opened.
        definition_builder: Builds the agent definition (used by tests).
    """

    name = "foundry"

    def __init__(
        self,
        config: FoundryConfig,
        prompt_version: str,
        *,
        max_tool_rounds: int = DEFAULT_MAX_TOOL_ROUNDS,
        max_total_tokens: int = DEFAULT_MAX_TOTAL_TOKENS,
        max_output_tokens: int | None = None,
        temperature: float | None = None,
        project: Any | None = None,
        definition_builder: DefinitionBuilder | None = None,
    ) -> None:
        self.model_name = config.model
        self.prompt_version = prompt_version
        self.agent_name = f"ticket-triage-{prompt_version}"
        self._config = config
        self._max_tool_rounds = max_tool_rounds
        self._max_total_tokens = max_total_tokens
        self._max_output_tokens = max_output_tokens
        self._temperature = temperature
        self._project = project
        self._owns_project = project is None
        self._credential: Any | None = None
        self._definition_builder = definition_builder or build_sdk_definition
        self._agent: Any | None = None
        self._openai: Any | None = None
        self._usage = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0, "responses": 0}

    # ------------------------------------------------------------ lifecycle

    def __enter__(self) -> "FoundryClient":
        self.open()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def open(self) -> None:
        """Create the agent version in Foundry. Safe to call twice."""
        if self._agent is not None:
            return
        instructions = load_prompt(self.prompt_version)
        definition = self._definition_builder(
            model=self._config.model,
            instructions=instructions,
            tool_definitions=TOOL_DEFINITIONS,
            output_schema=MODEL_OUTPUT_JSON_SCHEMA,
            temperature=self._temperature,
        )
        if self._project is None:
            self._project = self._create_project()
        self._agent = self._project.agents.create_version(
            agent_name=self.agent_name, definition=definition
        )
        self._openai = self._project.get_openai_client(agent_name=self._agent.name)

    def close(self) -> None:
        """Delete the agent version and release resources. Safe to call twice."""
        agent, self._agent = self._agent, None
        openai_client, self._openai = self._openai, None
        if openai_client is not None:
            _quietly(getattr(openai_client, "close", None))
        if agent is not None and self._project is not None:
            _quietly(
                lambda: self._project.agents.delete_version(
                    agent_name=agent.name, agent_version=agent.version
                )
            )
        if self._owns_project and self._project is not None:
            _quietly(getattr(self._project, "close", None))
            self._project = None
            if self._credential is not None:
                _quietly(getattr(self._credential, "close", None))
                self._credential = None

    # -------------------------------------------------------------- usage

    @property
    def usage(self) -> dict[str, int]:
        """Tokens used and responses received so far by this client."""
        return dict(self._usage)

    # ----------------------------------------------------------- ModelClient

    def classify(self, request: TriageRequest, tools: ScopedTools) -> str:
        """Run one ticket and return the model's raw text response.

        The model may call the tools any number of times up to ``max_tool_rounds``.
        Every call is executed by ``tools``, which is bound to the ticket's account.

        Raises:
            FoundryRunError: If the client is not open, the run fails, or the model
                keeps calling tools past the round limit.
            TokenBudgetExceeded: If the client's token budget is used up.
        """
        if self._openai is None:
            raise FoundryRunError("FoundryClient is not open. Use it as a context manager.")
        conversation = self._openai.conversations.create()
        try:
            response = self._create_response(_format_ticket(request), conversation.id)
            rounds = 0
            while True:
                calls = [item for item in response.output if getattr(item, "type", None) == "function_call"]
                if not calls:
                    return response.output_text
                if rounds >= self._max_tool_rounds:
                    raise FoundryRunError(f"Model kept calling tools after {self._max_tool_rounds} rounds.")
                rounds += 1
                outputs = [_run_function_call(call, tools) for call in calls]
                response = self._create_response(outputs, conversation.id)
        finally:
            _quietly(lambda: self._openai.conversations.delete(conversation_id=conversation.id))

    # -------------------------------------------------------------- helpers

    def _create_response(self, input_items: Any, conversation_id: str) -> Any:
        if self._usage["total_tokens"] >= self._max_total_tokens:
            raise TokenBudgetExceeded(
                f"Token budget of {self._max_total_tokens} reached; stopping to control cost."
            )
        kwargs: dict[str, Any] = {"input": input_items, "conversation": conversation_id}
        if self._max_output_tokens is not None:
            kwargs["max_output_tokens"] = self._max_output_tokens
        response = self._openai.responses.create(**kwargs)

        usage = getattr(response, "usage", None)
        if usage is not None:
            self._usage["input_tokens"] += getattr(usage, "input_tokens", 0) or 0
            self._usage["output_tokens"] += getattr(usage, "output_tokens", 0) or 0
            self._usage["total_tokens"] += getattr(usage, "total_tokens", 0) or 0
        self._usage["responses"] += 1

        status = getattr(response, "status", "completed")
        if status in ("failed", "cancelled", "incomplete"):
            error = getattr(response, "error", None)
            detail = getattr(error, "code", None) or getattr(error, "message", None) or ""
            raise FoundryRunError(f"Foundry response ended with status '{status}' {detail}".strip())
        return response

    def _create_project(self) -> Any:
        """Create the real project client with Entra ID sign-in (imports the Azure SDK)."""
        from azure.ai.projects import AIProjectClient
        from azure.identity import DefaultAzureCredential

        self._credential = DefaultAzureCredential()
        # allow_preview is required by the SDK to point the OpenAI client at an agent.
        return AIProjectClient(
            endpoint=self._config.endpoint, credential=self._credential, allow_preview=True
        )


def _format_ticket(request: TriageRequest) -> str:
    """The ticket as shown to the model: account ID, subject and text. No labels."""
    return (
        f"Account ID: {request.account_id}\n\n"
        f"Subject: {request.subject}\n\n"
        f"Ticket text:\n{request.body}"
    )


def _run_function_call(call: Any, tools: ScopedTools) -> dict[str, Any]:
    """Execute one model function call through the scoped tools and wrap the result."""
    try:
        arguments = json.loads(call.arguments or "{}")
    except (TypeError, json.JSONDecodeError):
        arguments = None
    if not isinstance(arguments, dict):
        arguments = {"_unparsable_arguments": True}  # makes the tools return invalid_arguments
    result = tools.call(call.name, arguments)
    return {
        "type": "function_call_output",
        "call_id": call.call_id,
        "output": json.dumps(result),
    }


def _quietly(action: Callable[[], Any] | None) -> None:
    """Run a cleanup step, ignoring errors so one failure cannot block the rest."""
    if action is None:
        return
    try:
        action()
    except Exception:  # cleanup must never mask the original error
        pass
