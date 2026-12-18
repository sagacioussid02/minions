"""One-off: give projects onboarded before baselines existed a reconstructed
baseline (project-direction task 1). Dry run by default; read-only on GitHub."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime
from typing import TYPE_CHECKING

from minions.baseline.capture import reconstruct
from minions.baseline.store import BaselineStoreLike

if TYPE_CHECKING:
    from minions.github.client import GitHubClient
    from minions.models.manifest import Manifest


def backfill_baselines(
    manifests: Mapping[str, Manifest],
    store: BaselineStoreLike,
    *,
    open_github: Callable[[Manifest], GitHubClient | None],
    first_proposal_at: Callable[[Manifest], datetime | None],
    dry_run: bool = True,
) -> list[tuple[str, str]]:
    """``(key, what happened)`` per manifest. One failure never stops the rest."""
    out: list[tuple[str, str]] = []
    for key, m in sorted(manifests.items()):
        try:
            if m.source.kind != "github":
                out.append((key, "skipped: not a GitHub project"))
                continue
            before = first_proposal_at(m)
            if before is None:
                out.append(
                    (
                        key,
                        "skipped: no sprint proposal yet (the first profile will be the baseline)",
                    )
                )
                continue
            gh = open_github(m)
            if gh is None:
                out.append((key, "skipped: no GitHub access"))
                continue
            out.append((key, reconstruct(store, m, gh, before=before, dry_run=dry_run)))
        except Exception as e:  # noqa: BLE001 - report and carry on
            out.append((key, f"error: {type(e).__name__}: {e}"[:200]))
    return out
