"""One canonical concern per cause (team-resilience D3).

Observations link to a concern only on evidence: the same cause key (a
failure identity, claim, owner input, churned item) or a recorded link (a
``no_progress`` observation whose due items are exactly the items a failure
observation covers). Distinct causes stay distinct. This module is pure;
the store enforces one open concern per key atomically.
"""

from __future__ import annotations

from dataclasses import dataclass

from minions.resilience.detectors import Observation


@dataclass(frozen=True)
class ConcernKey:
    tenant_id: str
    project_id: str
    repo_id: str | None
    cause_key: str


@dataclass(frozen=True)
class Concern:
    """Every observation is in the key's exact tenant, project and
    repository; a foreign observation is refused, not carried along."""

    key: ConcernKey
    observations: tuple[Observation, ...]

    def __post_init__(self) -> None:
        for o in self.observations:
            if (o.tenant_id, o.project_id, o.repo_id) != (
                self.key.tenant_id,
                self.key.project_id,
                self.key.repo_id,
            ):
                raise ValueError("observation outside its concern's scope")

    @property
    def detectors(self) -> tuple[str, ...]:
        return tuple(sorted({o.detector for o in self.observations}))

    @property
    def items(self) -> tuple[str, ...]:
        return tuple(sorted({i for o in self.observations for i in o.items}))


def _key(o: Observation) -> ConcernKey:
    return ConcernKey(o.tenant_id, o.project_id, o.repo_id, o.cause_key)


class ConflictingObservationError(ValueError):
    """Two observations share a receipt key but disagree on their payload."""


def _dedupe(observations: list[Observation]) -> list[Observation]:
    """A replay of an observation (same receipt key, in any evidence order)
    is one observation; the same receipt key with a different payload is a
    conflict and is refused, never resolved by arrival order."""
    seen: dict[tuple[object, ...], Observation] = {}
    for o in observations:
        prev = seen.get(o.receipt_key)
        if prev is None:
            seen[o.receipt_key] = o
        elif (prev.items, prev.label, prev.reason) != (o.items, o.label, o.reason):
            raise ConflictingObservationError(
                f"conflicting payloads for {o.detector}:{o.cause_key}"
            )
    return list(seen.values())


def coalesce(observations: list[Observation]) -> list[Concern]:
    groups: dict[ConcernKey, list[Observation]] = {}
    no_progress: list[Observation] = []
    churned: list[Observation] = []
    for o in _dedupe(observations):
        if o.detector == "no_progress":
            no_progress.append(o)
            continue
        if o.detector == "churn":
            churned.append(o)
            continue
        groups.setdefault(_key(o), []).append(o)

    # A churn observation joins a failure concern only when both cover the
    # very same items in the same tenant, project and repository (the same question re-asked and
    # failing the same way); otherwise it is its own cause.
    for ch in churned:
        same = [
            k
            for k, obs in groups.items()
            if (k.tenant_id, k.project_id, k.repo_id) == (ch.tenant_id, ch.project_id, ch.repo_id)
            and {i for o in obs for i in o.items} == set(ch.items)
        ]
        if len(same) == 1:
            groups[same[0]].append(ch)
        else:
            groups.setdefault(_key(ch), []).append(ch)

    for np in no_progress:
        linked: ConcernKey | None = None
        if np.items:
            matches = [
                k
                for k, obs in groups.items()
                if (k.tenant_id, k.project_id, k.repo_id)
                == (np.tenant_id, np.project_id, np.repo_id)
                and set(np.items) <= {i for o in obs for i in o.items}
            ]
            if len(matches) == 1:
                linked = matches[0]
        if linked is not None:
            groups[linked].append(np)
        else:
            groups.setdefault(_key(np), []).append(np)

    return [
        Concern(key=k, observations=tuple(v))
        for k, v in sorted(groups.items(), key=lambda kv: (kv[0].project_id, kv[0].cause_key))
    ]
