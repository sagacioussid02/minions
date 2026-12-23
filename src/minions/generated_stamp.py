"""Generator stamps for generated files (PR 5 task 8).

Every generated JSON file under ``web/lib/generated/`` carries a
``_generated`` stamp naming the code that produced it and the commit
that code was generated from:

    "_generated": {"generator": "minions.crew_context.rules.document",
                   "commit": "<git sha>"}

The commit is the repository HEAD at generation time — the tree whose
generator code produced the content (a file cannot name the commit
that will contain it). Content equality checks compare documents with
the stamp removed (:func:`unstamped`): the stamp is provenance, not
content. ``scripts/regen_generated.py`` regenerates every stamped
file in one pass.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

STAMP_KEY = "_generated"


def generator_commit(repo_root: Path) -> str:
    """The current HEAD sha of the repo, or "unknown" outside a checkout."""
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        sha = out.stdout.strip()
        return sha if out.returncode == 0 and sha else "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def stamp_document(doc: dict[str, Any], *, generator: str, commit: str) -> dict[str, Any]:
    """A copy of ``doc`` carrying its generator stamp."""
    return {**doc, STAMP_KEY: {"generator": generator, "commit": commit}}


def unstamped(doc: dict[str, Any]) -> dict[str, Any]:
    """A copy of ``doc`` without the stamp, for content comparisons."""
    return {k: v for k, v in doc.items() if k != STAMP_KEY}


__all__ = ["STAMP_KEY", "generator_commit", "stamp_document", "unstamped"]
