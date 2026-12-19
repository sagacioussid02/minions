"""The groomer's lane-gap input (always-busy-crew design section 2).

Not a new crew: initiative's triage gains one input. For each groomable lane
that has room and fewer ready items than its floor, the Manager is shown the
project's launch brief, owner guidance and a few real repo paths, and may
propose items for those lanes. Every proposal must cite one of those
(a brief line or a repo path), or grounding drops it. Building this makes no
LLM call; a project whose lanes are all full never reaches the model.
"""

from __future__ import annotations

import re

from minions.initiative.collect import CollectContext, evidence_id
from minions.initiative.models import Evidence, Signal

# Lanes with no collector of their own: ideas for them come from the brief and
# the repo, not from a monitor. (docs checks cover part of enhancement.)
GROOMABLE: tuple[str, ...] = ("feature", "enhancement")
MAX_GAP_PROPOSALS = 2
MAX_GAP_PATHS = 6

_SOURCE_EXT = re.compile(r"\.(py|tsx?|jsx?|go|rs|rb|java|kt|swift|vue|svelte)$")
_NOT_SOURCE = re.compile(r"(^|/)(tests?|__tests__|docs?|node_modules|dist|build)/|\.(test|spec)\.")


def pick_paths(files: list[str], limit: int = MAX_GAP_PATHS) -> list[str]:
    """The README, then the shallowest real source files."""
    readme = [f for f in files if re.fullmatch(r"README(\.\w+)?", f, re.I)]
    source = sorted(
        (f for f in files if _SOURCE_EXT.search(f) and not _NOT_SOURCE.search(f)),
        key=lambda f: (f.count("/"), f),
    )
    return [*readme[:1], *source][:limit]


def gap_signal(ctx: CollectContext, lanes: list[str]) -> Signal | None:
    """What a proposal may cite. ``None`` when there is nothing to cite, so no
    call is made rather than inviting invention."""
    evidence: list[Evidence] = []
    brief = ctx.manifest.launch_brief
    if brief is not None:
        for key, text in brief.lines:
            evidence.append(
                Evidence(
                    id=f"brief:{key}", kind="fact", ref=f"launch brief ({key})", quote=text[:160]
                )
            )
    try:
        files = ctx.files() if ctx.gh is not None else []
    except Exception:  # noqa: BLE001 - no tree to cite is not a failure
        files = []
    for path in pick_paths(files):
        evidence.append(Evidence(id=evidence_id("lane_gap", path), kind="path", ref=path))
    if not evidence:
        return None
    return ctx.signal(
        "lane_gap",
        key=("lanes", *lanes),
        title=f"Nothing is ready in the {' and '.join(lanes)} lane(s)",
        evidence=evidence,
        strength=0.3,
        facts={"lanes": ",".join(lanes)},
    )
