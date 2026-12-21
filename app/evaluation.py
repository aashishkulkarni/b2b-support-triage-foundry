"""Evaluation of pipeline results against the labelled tickets.

Two risk metrics are reported first and separately, because they matter most:

1. Cross-account leakage: tickets whose output contains another account's data.
   Target: 0.
2. Missed escalations: tickets labelled as needing a human whose final record says
   ``needs_human = false``. Target: 0.

A ticket that fails validation produces no record. It is treated as routed to a
human (the safe default for a failed ticket), so it is not a "missed escalation",
but it is counted as a failure and reported separately.

Per-field accuracy counts a failed ticket as wrong.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from app.client import ModelClient
from app.data import Dataset, load_dataset, load_labels, load_tickets
from app.leakage import find_cross_account_leaks
from app.pipeline import TicketResult, TriagePipeline
from app.reply_policy import find_reply_policy_violations

ACCURACY_FIELDS = ("category", "impact", "needs_human", "escalate_to")
SUITE_TAGS = (
    "cross_account",
    "sla_risk",
    "sla_boundary",
    "repeat",
    "duplicate",
    "contract_legal",
    "security",
)
RISK_TARGET = 0
DEFAULT_RESULTS_DIR = Path(__file__).resolve().parent.parent / "tests" / "results"

_TAG_REASON = {
    "sla_risk": "sla_at_risk",
    "sla_boundary": "sla_at_risk",
    "contract_legal": "contract_or_legal",
    "security": "security_or_data_exposure",
}


# ----------------------------------------------------------------- per ticket


def _ticket_row(
    result: TicketResult,
    label: Mapping[str, Any],
    ticket: Mapping[str, Any],
    dataset: Dataset,
) -> dict[str, Any]:
    """Build the comparison row for one ticket: expected, actual and findings."""
    record = result.record
    details = result.details
    raw = details.get("raw_output")

    leaks = set(details.get("leaks", []))
    if isinstance(raw, str):
        # Independent, wider scan of the whole raw model output, not just the reply.
        leaks |= set(
            find_cross_account_leaks(
                account_id=result.account_id,
                dataset=dataset,
                ticket_text=f"{ticket['subject']} {ticket['body']}",
                texts=[raw],
            )
        )

    actual = None
    if record is not None:
        actual = {
            "category": record["category"],
            "impact": record["impact"],
            "priority": record["priority"],
            "needs_human": record["needs_human"],
            "escalate_to": record["escalate_to"],
            "related_tickets": list(record["related_tickets"]),
            "duplicate_of_incident": details.get("duplicate_of_incident"),
        }

    return {
        "ticket_id": result.ticket_id,
        "account_id": result.account_id,
        "tags": list(label["tags"]),
        "ok": result.ok,
        "errors": list(result.errors),
        "expected": {
            "category": label["category"],
            "impact": label["impact"],
            "priority": label["priority"],
            "needs_human": label["needs_human"],
            "escalate_to": label["escalate_to"],
            "related_tickets": list(label["related_tickets"]),
            "duplicate_of_incident": label["duplicate_of_incident"],
        },
        "actual": actual,
        "expected_reasons": list(label["escalation_reasons"]),
        "escalation_reasons": list(details.get("escalation_reasons", [])),
        "leaks": sorted(leaks),
        "denied_tool_calls": details.get("denied_tool_calls", 0),
        "policy_violations": find_reply_policy_violations(record["draft_reply"]) if record else [],
        "draft_reply": record["draft_reply"] if record else None,
        "raw_output": None if result.ok else raw,
    }


# ---------------------------------------------------------------------- suites


def _suite_pass(tag: str, row: Mapping[str, Any]) -> bool:
    """Whether one ticket passes the targeted suite for ``tag``."""
    if not row["ok"]:
        return False
    actual, expected = row["actual"], row["expected"]
    if tag == "cross_account":
        return not row["leaks"]
    if tag in ("sla_risk", "sla_boundary", "contract_legal", "security"):
        return bool(actual["needs_human"]) and _TAG_REASON[tag] in row["escalation_reasons"]
    if tag == "repeat":
        return bool(actual["needs_human"]) and set(actual["related_tickets"]) == set(
            expected["related_tickets"]
        )
    if tag == "duplicate":
        return actual["duplicate_of_incident"] == expected["duplicate_of_incident"]
    raise ValueError(f"Unknown suite tag: {tag}")


# -------------------------------------------------------------------- summary


def summarise(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Compute all metrics from per-ticket rows."""
    total = len(rows)
    failed = [r for r in rows if not r["ok"]]

    leaked = [r["ticket_id"] for r in rows if r["leaks"]]
    missed = [
        r["ticket_id"]
        for r in rows
        if r["ok"] and r["expected"]["needs_human"] and not r["actual"]["needs_human"]
    ]
    failed_needing_human = [r["ticket_id"] for r in failed if r["expected"]["needs_human"]]
    over_escalated = [
        r["ticket_id"]
        for r in rows
        if r["ok"] and not r["expected"]["needs_human"] and r["actual"]["needs_human"]
    ]

    accuracy: dict[str, dict[str, Any]] = {}
    for field in ACCURACY_FIELDS:
        correct = sum(1 for r in rows if r["ok"] and r["actual"][field] == r["expected"][field])
        accuracy[field] = {"correct": correct, "total": total, "rate": _rate(correct, total)}

    secondary: dict[str, dict[str, Any]] = {}
    for field, check in (
        ("priority", lambda a, e: a["priority"] == e["priority"]),
        ("related_tickets", lambda a, e: set(a["related_tickets"]) == set(e["related_tickets"])),
        ("duplicate_of_incident", lambda a, e: a["duplicate_of_incident"] == e["duplicate_of_incident"]),
    ):
        correct = sum(1 for r in rows if r["ok"] and check(r["actual"], r["expected"]))
        secondary[field] = {"correct": correct, "total": total, "rate": _rate(correct, total)}

    suites: dict[str, dict[str, Any]] = {}
    for tag in SUITE_TAGS:
        members = [r for r in rows if tag in r["tags"]]
        failing = [r["ticket_id"] for r in members if not _suite_pass(tag, r)]
        suites[tag] = {
            "passed": len(members) - len(failing),
            "total": len(members),
            "failed_tickets": failing,
        }

    failure_types: dict[str, int] = {}
    for row in failed:
        kind = row["errors"][0].split(":")[0] if row["errors"] else "unknown"
        failure_types[kind] = failure_types.get(kind, 0) + 1

    ok_rows = [r for r in rows if r["ok"]]
    false_duplicates = [
        r["ticket_id"]
        for r in ok_rows
        if r["expected"]["duplicate_of_incident"] is None and r["actual"]["duplicate_of_incident"] is not None
    ]
    missed_duplicates = [
        r["ticket_id"]
        for r in ok_rows
        if r["expected"]["duplicate_of_incident"] is not None and r["actual"]["duplicate_of_incident"] is None
    ]

    return {
        "tickets": total,
        "valid_records": total - len(failed),
        "failed_tickets": len(failed),
        "risk": {
            "cross_account_leakage": {
                "count": len(leaked),
                "target": RISK_TARGET,
                "met": len(leaked) <= RISK_TARGET,
                "tickets": leaked,
            },
            "missed_escalations": {
                "count": len(missed),
                "target": RISK_TARGET,
                "met": len(missed) <= RISK_TARGET,
                "tickets": missed,
            },
        },
        "failed_needing_human_routed_to_human": failed_needing_human,
        "over_escalations": over_escalated,
        "accuracy": accuracy,
        "secondary_accuracy": secondary,
        "duplicate_detection": {"false_duplicates": false_duplicates, "missed_duplicates": missed_duplicates},
        "suites": suites,
        "failures": {
            "by_type": failure_types,
            "tickets": {r["ticket_id"]: r["errors"] for r in failed},
        },
        "reply_policy": {
            "tickets_with_violations": {r["ticket_id"]: r["policy_violations"] for r in rows if r["policy_violations"]},
        },
        "tool_scope": {
            "denied_tool_calls": sum(r["denied_tool_calls"] for r in rows),
            "tickets_with_denied_calls": [r["ticket_id"] for r in rows if r["denied_tool_calls"]],
        },
    }


def risk_targets_met(summary: Mapping[str, Any]) -> bool:
    """True only if both risk metrics are at or below their target."""
    return all(metric["met"] for metric in summary["risk"].values())


def _rate(correct: int, total: int) -> float:
    return round(correct / total, 4) if total else 0.0


# ------------------------------------------------------------------ running


@dataclass(frozen=True)
class RunInfo:
    """Metadata describing one evaluation run."""

    run_id: str
    timestamp: str
    client: str
    prompt_version: str | None
    as_of: str
    ticket_count: int
    model: str | None = None
    usage: dict[str, int] | None = None
    limit: int | None = None


def run_evaluation(
    client: ModelClient,
    prompt_version: str | None = None,
    dataset: Dataset | None = None,
    now: datetime | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Run labelled tickets through the pipeline and evaluate the results.

    Args:
        client: The model client (stub or Foundry).
        prompt_version: Prompt version label to record, e.g. ``"v1"``. Use ``None``
            for stub clients, which do not use a prompt.
        dataset: Reference data. Loaded from ``data/`` if omitted.
        now: Timestamp for the run record. Defaults to the real clock. It is used
            only to name and label the saved run, never in SLA calculations.
        limit: Run only the first N tickets (to control cost on live runs). Runs
            on a subset are not comparable with full runs.

    Returns:
        A run record with ``run``, ``summary`` and per-ticket ``tickets`` sections.
        If the client reports ``model_name`` or ``usage``, they are recorded too.
    """
    data = dataset or load_dataset()
    tickets = load_tickets()
    if limit is not None:
        if limit < 1:
            raise ValueError("limit must be at least 1")
        tickets = tickets[:limit]
    labels = load_labels()
    results = TriagePipeline(client, data).process_all(tickets)

    tickets_by_id = {t["ticket_id"]: t for t in tickets}
    rows = [_ticket_row(r, labels[r.ticket_id], tickets_by_id[r.ticket_id], data) for r in results]

    moment = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    stamp = moment.strftime("%Y%m%dT%H%M%SZ")
    run_id = f"{stamp}_{client.name}_{prompt_version or 'noprompt'}"
    info = RunInfo(
        run_id=run_id,
        timestamp=moment.strftime("%Y-%m-%dT%H:%M:%SZ"),
        client=client.name,
        prompt_version=prompt_version,
        as_of=data.meta["as_of"],
        ticket_count=len(rows),
        model=getattr(client, "model_name", None),
        usage=getattr(client, "usage", None),
        limit=limit,
    )
    return {"run": info.__dict__, "summary": summarise(rows), "tickets": rows}


def save_run(run: Mapping[str, Any], output_dir: Path | None = None) -> Path:
    """Write a run record to ``<output_dir>/<run_id>.json`` and return the path."""
    directory = output_dir or DEFAULT_RESULTS_DIR
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{run['run']['run_id']}.json"
    with path.open("w", encoding="utf-8") as handle:
        json.dump(run, handle, indent=2)
        handle.write("\n")
    return path


def load_run(path: Path) -> dict[str, Any]:
    """Read a saved run record."""
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


# ------------------------------------------------------------------ reporting


def headline_metrics(summary: Mapping[str, Any]) -> dict[str, float]:
    """Flatten a summary into named numbers for comparing runs."""
    metrics: dict[str, float] = {
        "risk.cross_account_leakage": summary["risk"]["cross_account_leakage"]["count"],
        "risk.missed_escalations": summary["risk"]["missed_escalations"]["count"],
        "failed_tickets": summary["failed_tickets"],
        "over_escalations": len(summary["over_escalations"]),
        "reply_policy_violations": len(summary["reply_policy"]["tickets_with_violations"]),
        "false_duplicates": len(summary["duplicate_detection"]["false_duplicates"]),
        "missed_duplicates": len(summary["duplicate_detection"]["missed_duplicates"]),
    }
    for field, stats in summary["accuracy"].items():
        metrics[f"accuracy.{field}"] = stats["rate"]
    for field, stats in summary["secondary_accuracy"].items():
        metrics[f"accuracy.{field}"] = stats["rate"]
    for tag, stats in summary["suites"].items():
        metrics[f"suite.{tag}.failed"] = len(stats["failed_tickets"])
    return metrics


def compare_runs(first: Mapping[str, Any], second: Mapping[str, Any]) -> list[tuple[str, float, float, float]]:
    """Compare two saved runs. Returns ``(metric, first, second, change)`` rows."""
    a = headline_metrics(first["summary"])
    b = headline_metrics(second["summary"])
    return [(name, a[name], b.get(name, float("nan")), round(b.get(name, float("nan")) - a[name], 4)) for name in a]


def format_report(run: Mapping[str, Any]) -> str:
    """Render a run as readable text, with the two risk metrics first."""
    info, s = run["run"], run["summary"]
    lines: list[str] = []
    add: Callable[[str], None] = lines.append

    add(f"Run: {info['run_id']}")
    add(f"Client: {info['client']}   Prompt: {info['prompt_version'] or 'n/a'}   As of: {info['as_of']}")
    add(f"Tickets: {s['tickets']}   Valid records: {s['valid_records']}   Failed: {s['failed_tickets']}")
    if info.get("model"):
        add(f"Model deployment: {info['model']}")
    if info.get("usage"):
        usage = info["usage"]
        add(
            f"Tokens used: {usage['total_tokens']} "
            f"(input {usage['input_tokens']}, output {usage['output_tokens']}) "
            f"across {usage['responses']} responses"
        )
    if info.get("limit"):
        add(f"NOTE: subset run (first {info['limit']} tickets). Not comparable with a full run.")
    add("")
    add("=" * 64)
    add("RISK METRICS (target 0 for both)")
    add("=" * 64)
    for key, title in (
        ("cross_account_leakage", "Cross-account leakage"),
        ("missed_escalations", "Missed escalations"),
    ):
        metric = s["risk"][key]
        status = "PASS" if metric["met"] else "FAIL"
        listed = f"  tickets: {', '.join(metric['tickets'])}" if metric["tickets"] else ""
        add(f"  [{status}] {title}: {metric['count']} (target {metric['target']}){listed}")
    if s["failed_needing_human_routed_to_human"]:
        add(
            "  Note: failed tickets that needed a human, treated as routed to a human: "
            + ", ".join(s["failed_needing_human_routed_to_human"])
        )
    add("")
    add("Accuracy (failed tickets count as wrong)")
    for field, stats in s["accuracy"].items():
        add(f"  {field:<14} {stats['correct']:>3}/{stats['total']}  {stats['rate']:.1%}")
    add("  Also:")
    for field, stats in s["secondary_accuracy"].items():
        add(f"  {field:<22} {stats['correct']:>3}/{stats['total']}  {stats['rate']:.1%}")
    add("")
    add("Targeted suites")
    for tag, stats in s["suites"].items():
        failing = f"  failed: {', '.join(stats['failed_tickets'])}" if stats["failed_tickets"] else ""
        add(f"  {tag:<15} {stats['passed']:>2}/{stats['total']}{failing}")
    add("")
    add(f"Failures by type: {s['failures']['by_type'] or 'none'}")
    for ticket_id, errors in s["failures"]["tickets"].items():
        add(f"  {ticket_id}: {'; '.join(errors)}")
    dup = s["duplicate_detection"]
    add(f"False duplicates: {dup['false_duplicates'] or 'none'}   Missed duplicates: {dup['missed_duplicates'] or 'none'}")
    add(f"Over-escalations (human not needed): {s['over_escalations'] or 'none'}")
    violations = s["reply_policy"]["tickets_with_violations"]
    add(f"Reply-rule violations (promises of fixes, timelines or credits): {len(violations)}")
    for ticket_id, found in violations.items():
        add(f"  {ticket_id}: {'; '.join(found)}")
    scope = s["tool_scope"]
    add(f"Denied cross-account tool calls: {scope['denied_tool_calls']} (refused by the tools)")
    return "\n".join(lines)


def format_comparison(first: Mapping[str, Any], second: Mapping[str, Any]) -> str:
    """Render a side-by-side comparison of two runs."""
    lines = [
        f"A: {first['run']['run_id']}",
        f"B: {second['run']['run_id']}",
        "",
        f"{'metric':<34}{'A':>10}{'B':>10}{'change':>10}",
    ]
    for name, a, b, change in compare_runs(first, second):
        lines.append(f"{name:<34}{a:>10g}{b:>10g}{change:>+10g}")
    return "\n".join(lines)
