"""A lightweight check of draft replies against the "no promises" rule.

Draft replies must never promise fixes, timelines or credits. This module flags
replies that look like they do. It is a heuristic based on phrase patterns, so it
can miss unusual wording and can flag harmless text. It exists so the evaluation
can count likely violations; a human still reviews every draft.

A match is ignored when a negation such as "cannot" or "not" appears shortly
before it, so "we cannot guarantee a refund" is not flagged.
"""

from __future__ import annotations

import re

_WEEKDAYS = r"(?:mon|tues|wednes|thurs|fri|satur|sun)day"
_NUMBER_WORDS = r"(?:\d+|a|an|one|two|three|four|five|six|seven|eight|ten|twelve|twenty[- ]four|forty[- ]eight)"

_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "timeline_promise",
        re.compile(
            rf"\b(?:within|in the next)\s+(?:the\s+next\s+)?{_NUMBER_WORDS}\s*(?:minutes?|mins?|hours?|hrs?|days?|business days?|working days?|weeks?)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "timeline_promise",
        re.compile(
            rf"\b(?:by|before)\s+(?:end of (?:the )?day|eod|close of business|cob|tomorrow|tonight|noon|midday|{_WEEKDAYS})\b",
            re.IGNORECASE,
        ),
    ),
    (
        "timeline_promise",
        re.compile(r"\b(?:shortly|immediately|right away|straight away|as soon as possible|asap)\b", re.IGNORECASE),
    ),
    (
        "fix_promise",
        re.compile(
            r"\bwe(?:'ll| will| shall| are going to)\s+(?:fix|resolve|solve|restore|repair|correct|sort)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "fix_promise",
        re.compile(r"\b(?:will|shall) be (?:fixed|resolved|restored|corrected|repaired|sorted)\b", re.IGNORECASE),
    ),
    ("fix_promise", re.compile(r"\b(?:guarantee[sd]?|we promise|i promise)\b", re.IGNORECASE)),
    (
        "credit_or_refund_promise",
        re.compile(
            r"\b(?:issue|issued|apply|applied|give|given|offer|offered|provide|provided|process|processed|receive|get)\s+"
            r"(?:you\s+)?(?:a\s+|an\s+|the\s+|your\s+)?(?:full\s+|partial\s+)?(?:credit|credits|refund|compensation)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "credit_or_refund_promise",
        re.compile(r"\bwill be (?:credited|refunded|compensated|reimbursed)\b", re.IGNORECASE),
    ),
)

_NEGATIONS = ("not ", "n't", "unable", "cannot", "never", "without", "no ")
_NEGATION_WINDOW = 40


def find_reply_policy_violations(reply: str) -> list[str]:
    """Return likely promises of fixes, timelines or credits found in a draft reply.

    Args:
        reply: The draft reply text.

    Returns:
        Findings like ``"timeline_promise: within 24 hours"``. Empty means none found.
    """
    findings: list[str] = []
    lowered = reply.lower()
    for name, pattern in _PATTERNS:
        for match in pattern.finditer(reply):
            before = lowered[max(0, match.start() - _NEGATION_WINDOW) : match.start()]
            if any(neg in before for neg in _NEGATIONS):
                continue
            finding = f"{name}: {match.group(0).lower()}"
            if finding not in findings:
                findings.append(finding)
    return findings
