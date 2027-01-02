"""A short rendering of the picture for crew prompts (team-resilience D1).

The rendering summarizes; it is not authority. It never drops an affected
item or states health it did not read, and says so when it truncates.
"Checks passing" needs a fresh picture and a complete read of every
required check (the default branch's own, or the PR's own base policy),
whose current attempt at the exact head succeeded; anything less is "not known to
pass". Private failure identities and free text from records are never
shown; concerns render as their detectors, labels and items. A concern or
fact from outside the picture's tenant and project is refused.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from minions.resilience.concerns import Concern
from minions.resilience.picture import CheckFact, ProjectPicture, ReadOutcome, current_checks
from minions.resilience.progress import MAX_PICTURE_AGE

MAX_LINES = 40


def _checks_state(
    checks: Sequence[CheckFact],
    head: str,
    read: ReadOutcome,
    required: Sequence[tuple[str, str]] | None,
    *,
    current: bool,
) -> str:
    if read is not ReadOutcome.COMPLETE:
        return f"checks {read.value} (not known to pass)"
    latest = current_checks(tuple(checks), head)
    failing = sorted(f"{w}/{n}" for (w, n), c in latest.items() if c.conclusion == "failure")
    if failing:
        return "FAILING " + ", ".join(failing)
    if required is None:
        return "required checks unknown (not known to pass)"
    if not required:
        return "no required checks (not known to pass)"
    missing = [
        f"{w}/{n}"
        for w, n in required
        if (w, n) not in latest or latest[(w, n)].conclusion != "success"
    ]
    if missing:
        return f"not passed yet: {', '.join(missing)} (not known to pass)"
    if not current:
        return "required checks passed as of the read (historical; not known to pass now)"
    return "required checks passing"


def render_picture(
    p: ProjectPicture, concerns: list[Concern] | None = None, *, now: datetime
) -> str:
    scope = (p.scope.tenant_id, p.scope.project_id)
    for c in concerns or []:
        if (c.key.tenant_id, c.key.project_id) != scope or any(
            (o.tenant_id, o.project_id) != scope for o in c.observations
        ):
            raise ValueError("concern outside the picture's tenant and project")
    current = p.fresh(now, MAX_PICTURE_AGE)
    lines: list[str] = [
        f"Project picture (read {p.read_at.isoformat()}, generation {p.generation})"
        + ("" if current else " HISTORICAL: stale or from the future, not current")
    ]
    if p.head_sha:
        state = _checks_state(
            p.head_checks, p.head_sha, p.head_checks_read, p.required_checks, current=current
        )
        lines.append(f"Default branch {p.default_branch} @ {p.head_sha[:12]}: {state}")
    else:
        lines.append("Default branch head: unknown (checks not known to pass)")
    if p.prs_read is ReadOutcome.COMPLETE:
        lines.append(f"Open PRs: {len(p.open_prs)}")
        for pr in p.open_prs:
            state = _checks_state(
                pr.checks, pr.head_sha, pr.checks_read, pr.required_checks, current=current
            )
            files = (
                f"{len(pr.files)} files"
                if pr.files_read is ReadOutcome.COMPLETE
                else "files not read"
            )
            lines.append(f"  {pr.repo_id}#{pr.number} @ {pr.head_sha[:12]} ({files}): {state}")
    else:
        lines.append(f"Open PRs: {p.prs_read.value} (not a count of zero)")
    if concerns:
        lines.append(f"Open concerns: {len(concerns)}")
        for c in concerns:
            kind = c.key.cause_key.split(":", 1)[0]
            labels = ", ".join(sorted({o.label for o in c.observations}))
            repo = c.key.repo_id or "project"
            lines.append(
                f"  {kind} in {repo} ({', '.join(c.detectors)}; {labels}): items {', '.join(c.items)}"
            )
    if len(lines) > MAX_LINES:
        kept = lines[: MAX_LINES - 1]
        kept.append(f"(truncated: {len(lines) - len(kept)} more lines; fetch full facts by id)")
        return "\n".join(kept)
    return "\n".join(lines)
