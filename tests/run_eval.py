"""Run the labelled tickets through the pipeline and report the results.

Usage (from the repo root):

    python3 tests/run_eval.py --client stub
    python3 tests/run_eval.py --client stub-flawed --no-save
    python3 tests/run_eval.py --client foundry --confirm-live --limit 5 --prompt-version v1
    python3 tests/run_eval.py --compare tests/results/RUN_A.json tests/results/RUN_B.json

Clients:
    stub          Replays the answer sheet. Proves the plumbing, says nothing about a model.
    stub-flawed   Replays it with deliberate mistakes, to prove the metrics catch them.
    foundry       LIVE: calls your Foundry deployment and costs money (model tokens).
                  Needs --confirm-live and the environment variables in .env.example.

The exit code is 1 if either risk metric (cross-account leakage, missed
escalations) is above its target of 0, 2 for a usage or configuration error,
otherwise 0.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

if __package__ in (None, ""):  # allow `python3 tests/run_eval.py` from the repo root
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.client import (  # noqa: E402
    ModelClient,
    StubClient,
    make_flawed_replay_builder,
    make_label_replay_builder,
)
from app.data import load_labels  # noqa: E402
from app.evaluation import (  # noqa: E402
    DEFAULT_RESULTS_DIR,
    format_comparison,
    format_report,
    load_run,
    risk_targets_met,
    run_evaluation,
    save_run,
)
from app.foundry_client import (  # noqa: E402
    DEFAULT_MAX_TOTAL_TOKENS,
    FoundryClient,
    FoundryConfig,
    FoundryConfigError,
)

CLIENT_CHOICES = ("stub", "stub-flawed", "foundry")


def build_client(
    name: str,
    *,
    prompt_version: str = "v1",
    max_total_tokens: int = DEFAULT_MAX_TOTAL_TOKENS,
) -> ModelClient:
    """Create the client for a ``--client`` choice.

    The Foundry client is returned unopened. Use it as a context manager.

    Raises:
        ValueError: For an unknown client name.
        FoundryConfigError: If the Foundry environment variables are missing.
    """
    if name == "stub":
        return StubClient(default_builder=make_label_replay_builder(load_labels()))
    if name == "stub-flawed":
        client = StubClient(
            default_builder=make_flawed_replay_builder(load_labels()), probe_other_accounts=True
        )
        client.name = "stub-flawed"
        return client
    if name == "foundry":
        return FoundryClient(
            FoundryConfig.from_env(), prompt_version, max_total_tokens=max_total_tokens
        )
    raise ValueError(f"Unknown client: {name!r}")


def _load_dotenv_if_available() -> None:
    """Load a local .env file if python-dotenv is installed. Never required."""
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    load_dotenv()


def main(argv: list[str] | None = None) -> int:
    """Entry point. Returns the process exit code."""
    parser = argparse.ArgumentParser(description="Evaluate the triage pipeline on the labelled tickets.")
    parser.add_argument("--client", choices=CLIENT_CHOICES, default="stub")
    parser.add_argument("--prompt-version", default=None, help="Prompt version, e.g. v1 (foundry; defaults to v1).")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_RESULTS_DIR)
    parser.add_argument("--no-save", action="store_true", help="Print the report without saving a results file.")
    parser.add_argument("--limit", type=int, default=None, help="Only run the first N tickets (cheaper live runs).")
    parser.add_argument(
        "--max-tokens", type=int, default=DEFAULT_MAX_TOTAL_TOKENS,
        help="Total token budget for a live run; further calls stop once it is reached.",
    )
    parser.add_argument(
        "--confirm-live", action="store_true",
        help="Required for --client foundry. Acknowledges that the run calls Azure and costs money.",
    )
    parser.add_argument("--compare", nargs=2, metavar=("RUN_A", "RUN_B"), type=Path, help="Compare two saved runs.")
    args = parser.parse_args(argv)

    if args.compare:
        print(format_comparison(load_run(args.compare[0]), load_run(args.compare[1])))
        return 0

    live = args.client == "foundry"
    if live and not args.confirm_live:
        print(
            "Refusing to run: --client foundry calls Azure and costs money (model tokens).\n"
            "Re-run with --confirm-live to proceed. Consider --limit 5 for a first try.",
            file=sys.stderr,
        )
        return 2

    prompt_version = (args.prompt_version or "v1") if live else args.prompt_version
    if live:
        _load_dotenv_if_available()
    try:
        client = build_client(args.client, prompt_version=prompt_version or "v1", max_total_tokens=args.max_tokens)
    except FoundryConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    if live:
        count = args.limit or 60
        print(
            f"LIVE RUN: {count} ticket(s), prompt {prompt_version}, token budget {args.max_tokens}.",
            file=sys.stderr,
        )
        with client:  # type: ignore[attr-defined]
            run = run_evaluation(client, prompt_version=prompt_version, limit=args.limit)
    else:
        run = run_evaluation(client, prompt_version=prompt_version, limit=args.limit)

    print(format_report(run))
    if not args.no_save:
        path = save_run(run, args.output_dir)
        print(f"\nSaved: {path}")
    return 0 if risk_targets_met(run["summary"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
