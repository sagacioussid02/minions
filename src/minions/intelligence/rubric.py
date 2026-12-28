"""The scoring rubric (beta-project-intelligence I-3, task 4).

Nine dimensions, each scored 0-4 or left ``unknown`` / ``n/a`` with a reason.
A dimension is scored only by a written predicate over facts from
:mod:`minions.intelligence.collect`, and only when every fact it needs is
present, observed and current. A missing or stale fact makes the dimension
``unknown``; a failed check is an observed failure, never "absent".

Rubric v1 scores the four dimensions whose predicates and fixtures exist
(code, security, DevOps, infrastructure). The other five report ``unknown``
with the reason, so coverage is visible and nothing is guessed. There is no
overall score.

Each predicate is a ladder, written out in :data:`PREDICATES` so HQ can show
it next to the score:
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from minions.intelligence.model import Fact, Score

RUBRIC_VERSION = "rubric/v1"

DIMENSIONS: tuple[str, ...] = (
    "architecture",
    "design",
    "code",
    "technology",
    "functionality",
    "non_functional",
    "infrastructure",
    "devops",
    "security",
)

#: The written predicate for each scored dimension, lowest rung first.
PREDICATES: dict[str, tuple[str, ...]] = {
    "code": (
        "0: never (a repository with code scores at least 1)",
        "1: source files, no dependency manifest",
        "2: a dependency manifest",
        "3: a manifest and a lockfile",
        "4: a manifest, a lockfile and tests",
    ),
    "security": (
        "0: a secret-like file is committed",
        "1: dependencies declared without a lockfile",
        "2: no committed secrets",
        "3: and automated dependency updates, or a security policy",
        "4: and both",
    ),
    "devops": (
        "0: no CI configured",
        "1: CI configured, but no passing run on the analyzed commit",
        "2: CI passed on the analyzed commit",
        "3: and the repository has tests",
        "4: and the latest deployment succeeded on the analyzed commit",
    ),
    "infrastructure": (
        "n/a: no deployment target is configured and none was recorded",
        "1: the latest deployment failed",
        "2: a deployment target is configured, nothing deployed yet",
        "3: the latest deployment succeeded",
        "4: it succeeded on the analyzed commit",
    ),
}

_UNSCORED_REASON = {
    "architecture": "rubric v1 has no predicate for architecture yet",
    "design": "rubric v1 has no predicate for design yet",
    "technology": "rubric v1 has no predicate for technology yet",
    "functionality": "rubric v1 has no predicate for functionality yet",
    "non_functional": "rubric v1 has no predicate for non-functional qualities yet",
}

_IMPROVE = {
    ("code", 1): "declare dependencies in a manifest",
    ("code", 2): "commit a lockfile",
    ("code", 3): "add tests for the main entry points",
    ("security", 0): "remove committed secrets and rotate them",
    ("security", 1): "commit a lockfile",
    ("security", 2): "turn on Dependabot or Renovate",
    ("security", 3): "add a SECURITY.md",
    ("devops", 0): "add a CI workflow that runs the tests",
    ("devops", 1): "get CI passing on the default branch",
    ("devops", 2): "add tests that CI runs",
    ("devops", 3): "deploy the default branch automatically",
    ("infrastructure", 1): "fix the failing deployment",
    ("infrastructure", 2): "deploy the project",
    ("infrastructure", 3): "deploy the analyzed commit",
}


class _Need(Exception):  # noqa: N818 - control flow, never escapes
    def __init__(self, reason: str) -> None:
        self.reason = reason


@dataclass(frozen=True)
class _Ctx:
    facts: dict[tuple[str, str], Fact]
    used: list[Fact]

    def get(self, domain: str, subject: str) -> Fact:
        f = self.facts.get((domain, subject))
        if f is None:
            raise _Need(f"{domain} was not read ({subject} is missing)")
        if f.stale:
            raise _Need(f"{domain} is stale since it was last read")
        if f.classification != "observed":
            raise _Need(f"{domain}: {subject} is not an observed fact")
        self.used.append(f)
        return f


def _code(c: _Ctx) -> int | str:
    n = c.get("code", "source_files").value or 0
    if n == 0:
        return "the repository has no source code yet"
    if not c.get("code", "manifests").value:
        return 1
    if not c.get("security", "lockfiles").value:
        return 2
    return 4 if (c.get("tests", "test_files").value or 0) > 0 else 3


def _security(c: _Ctx) -> int | str:
    if c.get("security", "tracked_secret_like_files").value:
        return 0
    if c.get("code", "manifests").value and not c.get("security", "lockfiles").value:
        return 1
    extra = sum(
        bool(c.get("security", s).value)
        for s in ("dependency_updates_configured", "security_policy")
    )
    return 2 + extra


def _devops(c: _Ctx) -> int | str:
    if not c.get("devops", "ci_configured").value:
        return 0
    if c.get("devops", "checks_on_revision").value != "passed":
        return 1
    if (c.get("tests", "test_files").value or 0) == 0:
        return 2
    dep = c.get("infrastructure", "latest_deployment").value
    ok = bool(dep) and dep.get("state") == "success" and dep.get("on_analyzed_sha")
    return 4 if ok else 3


def _infrastructure(c: _Ctx) -> int | str:
    configured = bool(c.get("infrastructure", "deploy_configured").value)
    dep = c.get("infrastructure", "latest_deployment").value
    if not configured and not dep:
        return "no deployment target is configured and none was recorded"
    if not dep:
        return 2
    if dep.get("state") in ("failure", "error"):
        return 1
    if dep.get("state") != "success":
        return 2
    return 4 if dep.get("on_analyzed_sha") else 3


_SCORERS: dict[str, Callable[[_Ctx], int | str]] = {
    "code": _code,
    "security": _security,
    "devops": _devops,
    "infrastructure": _infrastructure,
}


def score_version(
    *, tenant_id: str, project_id: str, generation: int, baseline_id: str, facts: Sequence[Fact]
) -> list[Score]:
    """One :class:`Score` per dimension for one version's facts."""
    by = {(f.domain, f.subject): f for f in facts}

    def mk(dim: str, **kw: Any) -> Score:
        return Score(
            tenant_id=tenant_id,
            project_id=project_id,
            generation=generation,
            baseline_id=baseline_id,
            rubric_version=RUBRIC_VERSION,
            dimension=dim,
            **kw,
        )

    out: list[Score] = []
    for dim in DIMENSIONS:
        scorer = _SCORERS.get(dim)
        if scorer is None:
            out.append(
                mk(
                    dim,
                    state="unknown",
                    rationale=_UNSCORED_REASON[dim],
                    coverage={"state": "not_scored"},
                )
            )
            continue
        ctx = _Ctx(by, [])
        try:
            got = scorer(ctx)
        except _Need as need:
            out.append(
                mk(
                    dim,
                    state="unknown",
                    rationale=need.reason,
                    coverage={"state": "missing_evidence"},
                    supporting_fact_ids=[f.id for f in ctx.used],
                )
            )
            continue
        ids = list(dict.fromkeys(f.id for f in ctx.used))
        if isinstance(got, str):
            out.append(
                mk(
                    dim,
                    state="n/a",
                    rationale=got,
                    coverage={"state": "read"},
                    supporting_fact_ids=ids,
                )
            )
            continue
        observed = max((f.observed_at for f in ctx.used), default=None)
        out.append(
            mk(
                dim,
                state="scored",
                score=got,
                rationale=PREDICATES[dim][got] if got < len(PREDICATES[dim]) else str(got),
                coverage={
                    "state": "read",
                    "observed_at": observed.isoformat() if observed else None,
                    "improvement": _IMPROVE.get((dim, got)),
                },
                supporting_fact_ids=ids,
            )
        )
    return out


__all__ = ["DIMENSIONS", "PREDICATES", "RUBRIC_VERSION", "score_version"]
