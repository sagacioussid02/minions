#!/usr/bin/env python3
"""Regenerate every stamped file in web/lib/generated/ (PR 5 task 8).

Each file is produced by its Python document function and stamped with
the generator's name + the current HEAD commit (the tree whose code
generated it). Run from the repo root:

    PYTHONPATH=src python scripts/regen_generated.py

The per-file dump formats (indent, sort order, trailing newline) match
the conventions the equality tests were written against.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from minions.generated_stamp import generator_commit, stamp_document  # noqa: E402

GENERATED_DIR = REPO_ROOT / "web" / "lib" / "generated"


def _documents() -> list[tuple[str, str, dict, bool]]:
    """(filename, generator name, document, sort_keys) per stamped file."""
    from minions.crew_context.rules import document as crew_context_document
    from minions.learning.reviews import document as review_themes_document
    from minions.models.roles import role_teams_document
    from minions.settings.model import json_schema
    from minions.settings.wording import wording_document
    from minions.team.seats import team_document

    return [
        (
            "crew-context.json",
            "minions.crew_context.rules.document",
            crew_context_document(),
            False,
        ),
        ("team-presets.json", "minions.team.seats.team_document", team_document(), False),
        (
            "role-teams.json",
            "minions.models.roles.role_teams_document",
            role_teams_document(),
            False,
        ),
        (
            "review-themes.json",
            "minions.learning.reviews.document",
            review_themes_document(),
            False,
        ),
        (
            "project-settings.schema.json",
            "minions.settings.model.json_schema",
            json_schema(),
            True,
        ),
        (
            "project-settings-wording.json",
            "minions.settings.wording.wording_document",
            wording_document(),
            False,
        ),
    ]


def main() -> int:
    commit = generator_commit(REPO_ROOT)
    for filename, generator, doc, sort_keys in _documents():
        stamped = stamp_document(doc, generator=generator, commit=commit)
        text = json.dumps(stamped, indent=2, sort_keys=sort_keys, ensure_ascii=False) + "\n"
        (GENERATED_DIR / filename).write_text(text)
        print(f"{filename}: stamped {generator} @ {commit[:12]}")  # noqa: T201 — CLI output
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
