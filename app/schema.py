"""Schemas and validators for model output and for the final per-ticket record.

Two schemas are involved:

* The MODEL output: only what the model may decide (category, impact, missing
  info, related tickets, duplicate incident, draft reply). Any other field, such
  as ``priority`` or ``sla_deadline``, is rejected.
* The FINAL record: the required per-ticket output, where Python has added
  priority, SLA deadline, ``needs_human`` and ``escalate_to``.

Validation never repairs or guesses. Invalid output is reported as a list of
problems and counts as a failure.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from app.escalation import ESCALATE_TO_ACCOUNT_MANAGER
from app.priority import IMPACTS, PRIORITIES

CATEGORIES = (
    "incident",
    "access_request",
    "change_request",
    "contract_question",
    "billing_query",
    "other",
)

MODEL_FIELDS = (
    "category",
    "impact",
    "missing_info",
    "related_tickets",
    "duplicate_of_incident",
    "draft_reply",
)

FINAL_FIELDS = (
    "account",
    "category",
    "impact",
    "priority",
    "sla_deadline",
    "needs_human",
    "escalate_to",
    "related_tickets",
    "missing_info",
    "draft_reply",
)

MAX_DRAFT_REPLY_CHARS = 4000

_TIMESTAMP_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

# JSON Schema for the model's output. SDK-neutral, so the Foundry client can reuse
# it for structured output once the docs have been checked.
MODEL_OUTPUT_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "category": {"type": "string", "enum": list(CATEGORIES)},
        "impact": {"type": "string", "enum": list(IMPACTS)},
        "missing_info": {"type": "array", "items": {"type": "string"}},
        "related_tickets": {"type": "array", "items": {"type": "string"}},
        "duplicate_of_incident": {"type": ["string", "null"]},
        "draft_reply": {"type": "string"},
    },
    "required": list(MODEL_FIELDS),
    "additionalProperties": False,
}


@dataclass(frozen=True)
class ModelOutput:
    """A validated model response."""

    category: str
    impact: str
    missing_info: tuple[str, ...]
    related_tickets: tuple[str, ...]
    duplicate_of_incident: str | None
    draft_reply: str


def parse_model_output(raw: Any) -> tuple[ModelOutput | None, list[str]]:
    """Parse and validate the model's raw text response.

    Args:
        raw: The raw response, expected to be a JSON object as text. Markdown code
            fences or extra prose are NOT stripped; that would be guessing.

    Returns:
        ``(output, [])`` when valid, otherwise ``(None, problems)``.
    """
    if not isinstance(raw, str):
        return None, [f"model response must be text, got {type(raw).__name__}"]
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        return None, [f"model response is not valid JSON: {exc.msg}"]
    if not isinstance(data, dict):
        return None, ["model response must be a JSON object"]

    problems: list[str] = []
    missing = [f for f in MODEL_FIELDS if f not in data]
    extra = [f for f in data if f not in MODEL_FIELDS]
    if missing:
        problems.append(f"missing field(s): {', '.join(missing)}")
    if extra:
        problems.append(f"unexpected field(s): {', '.join(sorted(extra))}")
    if problems:
        return None, problems

    if data["category"] not in CATEGORIES:
        problems.append(f"invalid category: {data['category']!r}")
    if data["impact"] not in IMPACTS:
        problems.append(f"invalid impact: {data['impact']!r}")
    for field in ("missing_info", "related_tickets"):
        if not _is_string_list(data[field]):
            problems.append(f"{field} must be a list of strings")
    dup = data["duplicate_of_incident"]
    if dup is not None and not isinstance(dup, str):
        problems.append("duplicate_of_incident must be a string or null")
    reply = data["draft_reply"]
    if not isinstance(reply, str) or not reply.strip():
        problems.append("draft_reply must be a non-empty string")
    elif len(reply) > MAX_DRAFT_REPLY_CHARS:
        problems.append(f"draft_reply is longer than {MAX_DRAFT_REPLY_CHARS} characters")
    if problems:
        return None, problems

    return (
        ModelOutput(
            category=data["category"],
            impact=data["impact"],
            missing_info=tuple(data["missing_info"]),
            related_tickets=tuple(data["related_tickets"]),
            duplicate_of_incident=dup,
            draft_reply=reply,
        ),
        [],
    )


def validate_final_record(record: Any) -> list[str]:
    """Validate a final per-ticket record against the required output schema.

    Returns:
        A list of problems. Empty means the record is valid.
    """
    if not isinstance(record, dict):
        return ["record must be an object"]
    problems: list[str] = []
    missing = [f for f in FINAL_FIELDS if f not in record]
    extra = [f for f in record if f not in FINAL_FIELDS]
    if missing:
        problems.append(f"missing field(s): {', '.join(missing)}")
    if extra:
        problems.append(f"unexpected field(s): {', '.join(sorted(extra))}")
    if problems:
        return problems

    if not isinstance(record["account"], str) or not record["account"]:
        problems.append("account must be a non-empty string")
    if record["category"] not in CATEGORIES:
        problems.append(f"invalid category: {record['category']!r}")
    if record["impact"] not in IMPACTS:
        problems.append(f"invalid impact: {record['impact']!r}")
    if record["priority"] not in PRIORITIES:
        problems.append(f"invalid priority: {record['priority']!r}")
    if not _is_utc_timestamp(record["sla_deadline"]):
        problems.append("sla_deadline must be a UTC timestamp like 2026-03-10T12:00:00Z")
    if not isinstance(record["needs_human"], bool):
        problems.append("needs_human must be a boolean")
    if record["escalate_to"] not in (None, ESCALATE_TO_ACCOUNT_MANAGER):
        problems.append(f"invalid escalate_to: {record['escalate_to']!r}")
    if isinstance(record["needs_human"], bool) and record["needs_human"] != (
        record["escalate_to"] is not None
    ):
        problems.append("needs_human and escalate_to disagree")
    for field in ("related_tickets", "missing_info"):
        if not _is_string_list(record[field]):
            problems.append(f"{field} must be a list of strings")
    if not isinstance(record["draft_reply"], str) or not record["draft_reply"].strip():
        problems.append("draft_reply must be a non-empty string")
    return problems


def _is_string_list(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _is_utc_timestamp(value: Any) -> bool:
    if not isinstance(value, str) or not _TIMESTAMP_RE.match(value):
        return False
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return False
    return True
