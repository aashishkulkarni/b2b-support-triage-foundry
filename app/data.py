"""Load the fictional dataset from ``data/``.

All data is fictional. This module only reads files; it never writes them.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_DATA_DIR = Path(__file__).resolve().parent.parent / "data"


@dataclass(frozen=True)
class Dataset:
    """The fictional reference data the tools read from.

    Attributes:
        accounts: Account records keyed by ``account_id``.
        history: All past tickets (every account).
        incidents: All known open incidents (every account).
        meta: Fixed ``as_of`` time and the SLA-risk threshold.
    """

    accounts: dict[str, dict[str, Any]]
    history: tuple[dict[str, Any], ...]
    incidents: tuple[dict[str, Any], ...]
    meta: dict[str, Any]


def _read_json(path: Path) -> Any:
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


def load_dataset(data_dir: Path | None = None) -> Dataset:
    """Read accounts, ticket history, open incidents and meta from JSON files.

    Args:
        data_dir: Directory holding the JSON files. Defaults to the repo's ``data/``.

    Returns:
        A ``Dataset`` with all reference data loaded.
    """
    base = data_dir or DEFAULT_DATA_DIR
    accounts = {a["account_id"]: a for a in _read_json(base / "accounts.json")}
    return Dataset(
        accounts=accounts,
        history=tuple(_read_json(base / "ticket_history.json")),
        incidents=tuple(_read_json(base / "open_incidents.json")),
        meta=_read_json(base / "meta.json"),
    )


def load_tickets(data_dir: Path | None = None) -> list[dict[str, Any]]:
    """Read the ticket inputs (no labels) from ``tickets.json``."""
    return list(_read_json((data_dir or DEFAULT_DATA_DIR) / "tickets.json"))


def load_labels(data_dir: Path | None = None) -> dict[str, dict[str, Any]]:
    """Read the expected labels from ``labels.json``, keyed by ticket ID."""
    labels = _read_json((data_dir or DEFAULT_DATA_DIR) / "labels.json")
    return {label["ticket_id"]: label for label in labels}
