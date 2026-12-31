"""How much autonomy a grounded proposal gets (crew-initiative design §5).

Two parts, and the lower one wins:

* **Ceiling**, from fixed gates: the policy, the predicted paths, the size,
  a checkable acceptance, the project having its own checks, and the kind.
  A gate that fails caps the tier, whatever the score says.
* **Score**, from the triaging role's confidence, the crew's track record on
  this project and kind, and how strongly the evidence says something is
  wrong.

Pure: no I/O. ``decide`` returns the tier with every reason that capped it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from minions.initiative.models import TIERS, Tier, WorkProposal
from minions.initiative.policy import classify_paths, classify_text

if TYPE_CHECKING:
    from minions.models.manifest import Manifest

AUTO_AT = 0.75
DEFAULT_YES_AT = 0.5
# Acceptance rate assumed until a project has this many outcomes.
PRIOR_ACCEPTANCE = 0.7
MIN_OUTCOMES = 5
SMALL_SIZES = {"xs", "s"}
# Kinds that change no product code: allowed on a project with no charter.
NON_CODE_KINDS = {"docs", "ops", "chore"}
# Bookkeeping that closes or deletes things can't be undone from a PR, so it
# asks first (owner decision, #338 question 3: until answered, the cautious
# choice).
IRREVERSIBLE = re.compile(r"\b(close|delete|remove|prune)\b.*\b(issues?|branch(es)?)\b", re.I)
# Words that make an acceptance checkable by a machine.
CHECKABLE = re.compile(
    r"\b(test|tests|passes|returns? \d{3}|status \d{3}|\d{3}\b|lint|typecheck|type-check|"
    r"builds?|exit(s)? 0|link check|no (errors|warnings)|ci (is )?green|green ci|"
    r"responds?|resolves?|exists?)\b",
    re.I,
)


@dataclass(frozen=True)
class ScoreInputs:
    acceptance_rate: float | None = None  # None until MIN_OUTCOMES outcomes exist
    signal_strength: float = 0.3  # the strongest cited signal
    has_preflight: bool = True  # the project has install/test/lint commands
    has_charter: bool | None = None  # None: this codebase has no charters
    risky_paths: list[str] = field(default_factory=list)  # from the charter
    demoted: bool = False  # recent acceptance is low: nothing starts unasked


@dataclass(frozen=True)
class TierDecision:
    tier: Tier | None  # None: dropped
    score: float
    ceiling: Tier
    reasons: tuple[str, ...]

    @property
    def dropped(self) -> bool:
        return self.tier is None


def _lower(a: Tier, b: Tier) -> Tier:
    return a if TIERS.index(a) >= TIERS.index(b) else b


def score(proposal: WorkProposal, inputs: ScoreInputs) -> float:
    rate = PRIOR_ACCEPTANCE if inputs.acceptance_rate is None else inputs.acceptance_rate
    value = 0.5 * proposal.confidence + 0.3 * rate + 0.2 * inputs.signal_strength
    return round(min(1.0, max(0.0, value)), 3)


def decide(proposal: WorkProposal, manifest: Manifest, inputs: ScoreInputs) -> TierDecision:
    value = score(proposal, inputs)
    if inputs.has_charter is False and proposal.kind not in NON_CODE_KINDS:
        return TierDecision(
            None, value, "owner", ("no active charter: only docs, ops and bookkeeping",)
        )
    ceiling: Tier = "auto"
    reasons: list[str] = []

    def cap(tier: Tier, why: str) -> None:
        nonlocal ceiling
        if TIERS.index(tier) > TIERS.index(ceiling):
            ceiling = tier
        reasons.append(why)

    if proposal.kind == "feature":
        cap("owner", "features need the owner")
    text = classify_text(f"{proposal.title}\n{proposal.why_now}", manifest)
    if not text.ok:
        cap("owner", text.reason)
    paths = classify_paths(proposal.predicted_paths, manifest, inputs.risky_paths)
    if not paths.ok:
        cap("owner", paths.reason)
    if proposal.source == "dependabot":
        cap("owner", "dependency bumps are reviewed, not merged, by the crew")
    if proposal.size not in SMALL_SIZES:
        cap("default_yes", f"size {proposal.size} is more than small")
    if not CHECKABLE.search(proposal.acceptance):
        cap("default_yes", "acceptance isn't something a machine can check")
    if not inputs.has_preflight and proposal.kind not in NON_CODE_KINDS:
        cap("default_yes", "the project has no checks to run its change against")
    if IRREVERSIBLE.search(f"{proposal.title} {proposal.why_now}"):
        cap("default_yes", "closes or deletes something a PR can't bring back")

    if inputs.demoted:
        cap("default_yes", "too many recent proposals weren't accepted")
    if proposal.source == "lane_gap" and proposal.kind in ("feature", "docs", "tech_debt"):
        cap("owner", "feature and enhancement ideas from a lane gap go to the owner")

    by_score: Tier = (
        "auto" if value >= AUTO_AT else "default_yes" if value >= DEFAULT_YES_AT else "owner"
    )
    if TIERS.index(by_score) > TIERS.index(ceiling):
        reasons.append(f"score {value:.2f}")
    tier = _lower(ceiling, by_score)
    if tier == "default_yes" and not manifest.initiative.default_yes_enabled:
        tier = "owner"
        reasons.append("silence is not approval for this project")
    return TierDecision(tier, value, ceiling, tuple(reasons))
