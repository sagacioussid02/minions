"""A short rendering of the picture for crew prompts (team-resilience D1).

The rendering summarizes; it is not authority. It never drops an affected
item or states health it did not read, and says so when it truncates.
"""

from __future__ import annotations

from minions.resilience.concerns import Concern
from minions.resilience.picture import ProjectPicture, ReadOutcome

MAX_LINES = 40


def render_picture(p: ProjectPicture, concerns: list[Concern] | None = None) -> str:
    lines: list[str] = [
        f"Project picture (read {p.read_at.isoformat()}, generation {p.generation})"
    ]
    if p.head_checks_read is ReadOutcome.COMPLETE and p.head_sha:
        failing = [c for c in p.head_checks if c.conclusion == "failure"]
        if failing:
            names = ", ".join(f"{c.workflow}/{c.name}" for c in failing)
            lines.append(f"Default branch {p.default_branch} @ {p.head_sha[:7]}: FAILING {names}")
        else:
            lines.append(f"Default branch {p.default_branch} @ {p.head_sha[:7]}: checks passing")
    else:
        lines.append(f"Default branch checks: {p.head_checks_read.value} (not known to pass)")
    if p.prs_read is ReadOutcome.COMPLETE:
        lines.append(f"Open PRs: {len(p.open_prs)}")
        for pr in p.open_prs:
            bad = [c.name for c in pr.checks if c.conclusion == "failure"]
            state = f"failing {', '.join(bad)}" if bad else "checks passing"
            lines.append(f"  #{pr.number} ({len(pr.files)} files): {state}")
    else:
        lines.append(f"Open PRs: {p.prs_read.value} (not a count of zero)")
    if concerns:
        lines.append(f"Open concerns: {len(concerns)}")
        for c in concerns:
            lines.append(
                f"  {c.key.cause_key}: {', '.join(c.detectors)}; items {', '.join(c.items)}"
            )
    if len(lines) > MAX_LINES:
        kept = lines[: MAX_LINES - 1]
        kept.append(f"(truncated: {len(lines) - len(kept)} more lines; fetch full facts by id)")
        return "\n".join(kept)
    return "\n".join(lines)
