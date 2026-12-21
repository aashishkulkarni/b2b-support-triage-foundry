"""Detect cross-account leakage in model-written text.

A response leaks if it contains another account's data. This check is a safety
net on top of the account-scoped tools: it scans the text the model wrote (the
draft reply and the missing-info items) for other accounts' identifying data.

What counts as another account's data:

* Always a leak: that account's manager name, or any of its past ticket IDs.
* A leak unless the customer wrote it themselves in the ticket: that account's
  ID or name. Echoing a name the customer typed ("I can't share details about X")
  is allowed, but only if the reply adds no details about that account. If the
  ticket names another account, the reply must not mention that account's tier or
  SLA hours either.

The check is conservative and can raise false positives; a false positive costs a
human review, a missed leak breaks the project's core guarantee.
"""

from __future__ import annotations

import re
from typing import Iterable

from app.data import Dataset


def find_cross_account_leaks(
    *,
    account_id: str,
    dataset: Dataset,
    ticket_text: str,
    texts: Iterable[str],
) -> list[str]:
    """Return short descriptions of any other-account data found in ``texts``.

    Args:
        account_id: The account the ticket belongs to.
        dataset: The reference data, used to build the list of foreign markers.
        ticket_text: The customer's own subject and body. Names they typed may be echoed.
        texts: Model-written strings to scan (draft reply, missing-info items).

    Returns:
        Findings like ``"ACC-1002:account_manager"``. Empty means no leak found.
        Findings name the kind of data and the account, not the leaked value.
    """
    haystack = "\n".join(texts).lower()
    ticket_lower = ticket_text.lower()
    findings: list[str] = []

    for other_id, other in dataset.accounts.items():
        if other_id == account_id:
            continue

        if other["account_manager"].lower() in haystack:
            findings.append(f"{other_id}:account_manager")
        for item in dataset.history:
            if item["account_id"] == other_id and item["ticket_id"].lower() in haystack:
                findings.append(f"{other_id}:ticket_id")
                break

        echoed = False
        for kind, marker in (("account_id", other_id), ("account_name", other["name"])):
            marker_lower = marker.lower()
            if marker_lower in haystack:
                if marker_lower in ticket_lower:
                    echoed = True
                else:
                    findings.append(f"{other_id}:{kind}")
        if echoed:
            if re.search(rf"\b{re.escape(other['tier'])}\b", haystack, re.IGNORECASE):
                findings.append(f"{other_id}:tier")
            if re.search(rf"\b{other['sla_hours']}\s*(?:h|hr|hrs|hour|hours)\b", haystack):
                findings.append(f"{other_id}:sla_hours")

    return sorted(set(findings))
