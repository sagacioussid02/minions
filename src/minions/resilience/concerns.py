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
    key: ConcernKey
    observations: tuple[Observation, ...]

    @property
    def detectors(self) -> tuple[str, ...]:
        return tuple(sorted({o.detector for o in self.observations}))

    @property
    def items(self) -> tuple[str, ...]:
        return tuple(sorted({i for o in self.observations for i in o.items}))


def _key(o: Observation) -> ConcernKey:
    return ConcernKey(o.tenant_id, o.project_id, o.repo_id, o.cause_key)


def _dedupe(observations: list[Observation]) -> list[Observation]:
    """An exact replay of an observation (same detector, scope, cause and
    evidence) is one observation."""
    seen: dict[tuple[object, ...], Observation] = {}
    for o in observations:
        k = (o.detector, o.tenant_id, o.project_id, o.repo_id, o.cause_key, o.evidence)
        seen.setdefault(k, o)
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
                if k.tenant_id == np.tenant_id
                and k.project_id == np.project_id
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
