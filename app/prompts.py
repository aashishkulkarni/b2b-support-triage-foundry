"""Load versioned system prompts from ``prompts/``.

Each prompt lives in its own file (``v1.md``, ``v2.md``, ...) so test results can
be compared across prompt versions. The whole file is sent to the model as the
system prompt, so keep notes about a version out of the file itself.
"""

from __future__ import annotations

import re
from pathlib import Path

PROMPTS_DIR = Path(__file__).resolve().parent.parent / "prompts"
_VERSION_RE = re.compile(r"^v\d+$")


def load_prompt(version: str, prompts_dir: Path | None = None) -> str:
    """Return the system prompt text for a version such as ``"v1"``.

    Args:
        version: A version name of the form ``v<number>``.
        prompts_dir: Directory holding the prompt files. Defaults to the repo's ``prompts/``.

    Raises:
        ValueError: If the version name is not of the form ``v<number>``. This also
            stops a version string from pointing at any other file.
        FileNotFoundError: If no prompt file exists for that version.
    """
    if not _VERSION_RE.match(version):
        raise ValueError(f"Prompt version must look like 'v1', got {version!r}")
    path = (prompts_dir or PROMPTS_DIR) / f"{version}.md"
    return path.read_text(encoding="utf-8")


def list_prompt_versions(prompts_dir: Path | None = None) -> list[str]:
    """Return the available prompt versions, oldest first (``v1``, ``v2``, ...)."""
    versions = [p.stem for p in (prompts_dir or PROMPTS_DIR).glob("v*.md") if _VERSION_RE.match(p.stem)]
    return sorted(versions, key=lambda v: int(v[1:]))
