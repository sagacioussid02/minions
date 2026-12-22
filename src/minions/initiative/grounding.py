"""Is a proposal grounded in what the collectors found? (crew-initiative design §4)

A proposal must cite evidence the sweep actually produced, that evidence must
still be true at HEAD, and the proposal's own words must not contradict the
repo (#328's premise checks). Anything else is dropped with its reasons.
Unknown is never a violation: a file or ref we couldn't read doesn't drop a
proposal, only one we read and found wrong does.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field

from minions.crews.plan_grounding import PlanFacts, file_claim_reasons, sprint_citation_reasons
from minions.initiative.collect import SweepSignals
from minions.initiative.models import Evidence, WorkProposal

# What ``GitHubClient.ref_state`` answers for a number.
_OPEN_REFS = {"open_issue", "open_pr"}
_GONE_REFS = {"missing"}


@dataclass
class GroundingInputs:
    sweep: SweepSignals
    files: set[str] | None = None  # repo paths at HEAD; None = unknown
    read_file: Callable[[str], str | None] | None = None
    ref_state: Callable[[int], str | None] | None = None
    roles: set[str] | None = None  # roles in the project roster; None = unknown
    facts: PlanFacts | None = None
    _evidence: dict[str, Evidence] = field(default_factory=dict, repr=False)

    def evidence(self, evidence_id: str) -> Evidence | None:
        if not self._evidence:
            self._evidence = {e.id: e for s in self.sweep.signals for e in s.evidence}
        return self._evidence.get(evidence_id)


def _sentences(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?])\s+|\n+", text) if s.strip()]


def _path_reasons(ev: Evidence, inp: GroundingInputs) -> list[str]:
    path, _, line = ev.ref.partition(":")
    if inp.files is not None and path not in inp.files:
        return [f"cites {ev.ref}, but {path} isn't in the repo at HEAD"]
    if not line.isdigit() or inp.read_file is None:
        return []
    text = inp.read_file(path)
    if text is None:
        return []
    lines = text.splitlines()
    n = int(line)
    if n > len(lines):
        return [f"cites {ev.ref}, but {path} has only {len(lines)} lines"]
    if ev.quote and " ".join(ev.quote.split()) not in " ".join(lines[n - 1].split()):
        return [f"cites {ev.ref}, but that line no longer says what the signal quoted"]
    return []


def _ref_reasons(ev: Evidence, inp: GroundingInputs) -> list[str]:
    if inp.ref_state is None:
        return []
    m = re.fullmatch(r"#(\d+)", ev.ref.strip())
    if m is None:
        return []
    state = inp.ref_state(int(m[1]))
    if state in _GONE_REFS:
        return [f"cites {ev.ref}, which doesn't exist"]
    if state is not None and state not in _OPEN_REFS:
        return [f"cites {ev.ref}, which is {state.replace('_', ' ')}"]
    return []


def grounding_reasons(proposal: WorkProposal, inp: GroundingInputs) -> list[str]:
    """Why ``proposal`` isn't grounded; empty when it is."""
    reasons: list[str] = []
    if not proposal.evidence_ids:
        reasons.append("cites no evidence")
    for eid in proposal.evidence_ids:
        ev = inp.evidence(eid)
        if ev is None:
            reasons.append(f"cites {eid}, which no collector found")
        elif ev.kind == "path":
            reasons += _path_reasons(ev, inp)
        elif ev.kind in ("issue", "pr"):
            reasons += _ref_reasons(ev, inp)
    if not proposal.acceptance.strip():
        reasons.append("says nothing about what done looks like")
    for path in proposal.predicted_paths:
        if path.startswith("/") or ".." in path.split("/"):
            reasons.append(f"predicts a path outside the repo: {path}")
    if inp.roles is not None and proposal.delegate_to and proposal.delegate_to not in inp.roles:
        reasons.append(f"delegates to {proposal.delegate_to}, who isn't on this project's roster")
    if inp.facts is not None:
        for sentence in _sentences(f"{proposal.title}. {proposal.why_now}\n{proposal.acceptance}"):
            for why in sprint_citation_reasons(sentence, inp.facts) + file_claim_reasons(
                sentence, inp.facts
            ):
                if why not in reasons:
                    reasons.append(why)
    return list(dict.fromkeys(reasons))
