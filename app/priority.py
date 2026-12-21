"""Priority and SLA logic as pure functions.

The model never decides priority or SLA. Priority comes from the account's
contract tier and the (validated) impact label. The SLA deadline and the
"at risk" flag come from the ticket creation time and the account's SLA hours.

All functions are free of I/O and of the real clock: the "current" time is
always passed in as ``as_of``, so results are reproducible.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

PRIORITIES = ("P1", "P2", "P3", "P4")
TIERS = ("Gold", "Silver", "Bronze")
IMPACTS = ("single_user", "multiple_users", "all_users")

DEFAULT_AT_RISK_FRACTION = 0.75

# tier -> impact -> priority. Higher tier and wider impact mean higher priority.
PRIORITY_MATRIX: dict[str, dict[str, str]] = {
    "Gold": {"all_users": "P1", "multiple_users": "P1", "single_user": "P2"},
    "Silver": {"all_users": "P1", "multiple_users": "P2", "single_user": "P3"},
    "Bronze": {"all_users": "P2", "multiple_users": "P3", "single_user": "P4"},
}

_TIMESTAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def compute_priority(tier: str, impact: str) -> str:
    """Return the priority (P1-P4) for a contract tier and impact level.

    Args:
        tier: ``Gold``, ``Silver`` or ``Bronze``.
        impact: ``single_user``, ``multiple_users`` or ``all_users``.

    Returns:
        One of ``P1``, ``P2``, ``P3``, ``P4``.

    Raises:
        ValueError: If the tier or impact is not recognised. Bad values are never
            guessed or defaulted.
    """
    if tier not in PRIORITY_MATRIX:
        raise ValueError(f"Unknown tier: {tier!r}")
    if impact not in PRIORITY_MATRIX[tier]:
        raise ValueError(f"Unknown impact: {impact!r}")
    return PRIORITY_MATRIX[tier][impact]


def parse_timestamp(value: str) -> datetime:
    """Parse an ISO 8601 timestamp (``Z`` or an offset) into an aware datetime.

    Raises:
        ValueError: If the text is not a valid timestamp or has no timezone.
    """
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    _require_aware(parsed, "timestamp")
    return parsed


def format_timestamp(moment: datetime) -> str:
    """Format an aware datetime as a UTC ISO 8601 string, e.g. ``2026-03-10T12:00:00Z``."""
    _require_aware(moment, "moment")
    return moment.astimezone(timezone.utc).strftime(_TIMESTAMP_FORMAT)


def compute_sla_deadline(created_at: datetime, sla_hours: float) -> datetime:
    """Return the SLA deadline: ``created_at`` plus the account's SLA hours.

    SLA hours are calendar hours (no business-hours or holiday handling).

    Raises:
        ValueError: If ``created_at`` is naive or ``sla_hours`` is not positive.
    """
    _require_aware(created_at, "created_at")
    _require_positive(sla_hours)
    return created_at + timedelta(hours=sla_hours)


def is_sla_at_risk(
    created_at: datetime,
    as_of: datetime,
    sla_hours: float,
    at_risk_fraction: float = DEFAULT_AT_RISK_FRACTION,
) -> bool:
    """Return True when the SLA is at risk at the ``as_of`` time.

    The SLA is at risk when at least ``at_risk_fraction`` (default 75%) of the SLA
    window has elapsed. That includes a deadline that has already passed. Exactly
    at the threshold counts as at risk. A ticket created after ``as_of`` is not at
    risk.

    Raises:
        ValueError: If a datetime is naive, ``sla_hours`` is not positive, or the
            fraction is outside (0, 1].
    """
    _require_aware(created_at, "created_at")
    _require_aware(as_of, "as_of")
    _require_positive(sla_hours)
    if not 0 < at_risk_fraction <= 1:
        raise ValueError(f"at_risk_fraction must be in (0, 1], got {at_risk_fraction!r}")
    elapsed = as_of - created_at
    return elapsed >= timedelta(hours=sla_hours) * at_risk_fraction


def _require_aware(moment: datetime, name: str) -> None:
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware")


def _require_positive(sla_hours: float) -> None:
    if not sla_hours > 0:
        raise ValueError(f"sla_hours must be positive, got {sla_hours!r}")
