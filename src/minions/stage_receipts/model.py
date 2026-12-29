"""One typed stage receipt (throughput-value T-1b, #751).

A receipt records one authoritative event in an order's chain: the time the
event's own source gives for it (``source_time``), kept apart from the time
this system saw it (``observed_at``). Receipts are append-only.

**Identity.** A receipt's identity is the order's full canonical scope
(tenant, the project's canonical id, generation, repository, decision and
approved revision, order and order revision, and the attempt where the kind
is bound to one) plus the event's own identity (kind,
reference, status and source time). It is serialised as canonical JSON, never
a delimiter-joined string, with UUIDs in one spelling. So a repeated
observation of the same scoped event is the same receipt; a new status, retry,
attempt, generation or revision is a new one; and one PR shared by two orders
gives each order its own receipt. The facts an event carries (the PR number,
head and merge SHAs, environment, source) are not part of the identity: the
same identity with different facts is a conflict, and the first receipt
stands. The observation time is never part of it.

**Typed evidence.** Each kind has its own source, its own closed set of
statuses, a typed reference and the identity fields it needs, so a receipt
can never claim a merge, PR or release it cannot name exactly:

- ``approved``: from ``approval``, status ``approved``, reference
  ``decision:<decision id>``;
- ``claimed``: from ``job_table``, status ``claimed``, an attempt, reference
  ``job:<uuid>``;
- ``attempt_started`` and ``attempt_finished``: from ``engineer_run``, an
  attempt, reference ``attempt:<attempt id>``; a finish is one of the spec's
  visit outcomes;
- ``pr_opened``, ``review_ready`` and ``merged``: from ``github``, the exact
  repository, PR number and head SHA, reference ``<owner>/<repo>#<n>``; a
  merge also names its merge SHA;
- ``deployed``: from ``provider``, the exact repository, merge SHA and
  environment, reference ``deploy:<provider id>``. Only ``success`` is a
  release; a failed, cancelled or pending deploy is typed as such.

Every part of the canonical scope must be present: a receipt is proof of a
step in one exact chain, so evidence that cannot name its generation, its
revisions, its repository or the project's canonical id (which survives a
rename or re-enrollment; the display name is kept only as a label) gets no
receipt, and nothing is filled in. Only aware times are accepted, never
guessed into a timezone, and an event's own time cannot be later than when it
was seen (beyond a small clock skew). Missing or legacy evidence gets no
receipt: the stage reads ``unknown``. A
consumer still checks chronology, the exact head and ancestry and the
intended environment itself, rather than trusting a receipt's type alone.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

StageKind = Literal[
    "approved",
    "claimed",
    "attempt_started",
    "attempt_finished",
    "pr_opened",
    "review_ready",
    "merged",
    "deployed",
]
KINDS: tuple[str, ...] = StageKind.__args__  # type: ignore[attr-defined]

#: Where the source time comes from. Never "observed": an observation is
#: ``observed_at``, not an event time.
Source = Literal["approval", "job_table", "engineer_run", "github", "provider"]
SOURCES: tuple[str, ...] = Source.__args__  # type: ignore[attr-defined]

#: The visit outcomes of the spec's state machine.
VISIT_OUTCOMES: tuple[str, ...] = (
    "pr_opened",
    "retryable",
    "held_owner",
    "owner_action_required",
    "machinery",
    "uncertain",
    "duplicate",
)
DEPLOY_STATUSES: tuple[str, ...] = ("success", "failure", "cancelled", "pending")


class Rule(BaseModel):
    model_config = ConfigDict(frozen=True)

    source: str
    statuses: tuple[str, ...]
    needs: tuple[str, ...] = ()
    reference: str


#: Every receipt names its whole canonical scope.
SCOPE: tuple[str, ...] = (
    "tenant_id", "project_id", "generation", "repo", "decision_id", "approved_revision",
    "order_id", "order_revision",
)  # fmt: skip
_PR = ("pr_number", "head_sha")

#: Per kind: its one source, its statuses, what it must name, its reference.
RULES: dict[str, Rule] = {
    "approved": Rule(source="approval", statuses=("approved",), reference="decision"),
    "claimed": Rule(
        source="job_table", statuses=("claimed",), needs=("attempt_id",), reference="job"
    ),
    "attempt_started": Rule(
        source="engineer_run", statuses=("started",), needs=("attempt_id",), reference="attempt"
    ),
    "attempt_finished": Rule(
        source="engineer_run", statuses=VISIT_OUTCOMES, needs=("attempt_id",),
        reference="attempt",
    ),
    "pr_opened": Rule(
        source="github", statuses=("opened",), needs=(*_PR, "attempt_id"), reference="pr"
    ),
    "review_ready": Rule(source="github", statuses=("ready",), needs=_PR, reference="pr"),
    "merged": Rule(
        source="github", statuses=("merged",), needs=(*_PR, "merge_sha"), reference="pr"
    ),
    "deployed": Rule(
        source="provider", statuses=DEPLOY_STATUSES,
        needs=("merge_sha", "environment"), reference="deploy",
    ),
}  # fmt: skip

#: How far an event's own time may run ahead of when it was seen (clock skew
#: between GitHub, the provider and this system).
CLOCK_SKEW = timedelta(minutes=5)

_REPO = re.compile(r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?/[a-z0-9._-]+$")
_SHA = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
_ENV = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_DEPLOY_ID = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


def canonical_id(v: str) -> str:
    """One spelling for an id: a UUID in any case or form becomes its
    canonical string; anything else must be a plain token."""
    s = v.strip()
    try:
        return str(UUID(s))
    except ValueError:
        pass
    if not _ID.match(s):
        raise ValueError(f"not a plain id: {v!r}")
    return s


class StageReceipt(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    tenant_id: str
    #: The project's canonical id (``tenant_projects.project_id``).
    project_id: str
    #: The display name at the time: a label, never part of the identity.
    project: str
    generation: int | None = None
    decision_id: str
    approved_revision: str | None = None
    order_id: str
    order_revision: str | None = None
    attempt_id: str | None = None
    repo: str | None = None
    pr_number: int | None = None
    head_sha: str | None = None
    merge_sha: str | None = None
    environment: str | None = None
    kind: StageKind
    status: str
    source_time: datetime
    observed_at: datetime
    source: Source
    reference: str

    @field_validator("source_time", "observed_at")
    @classmethod
    def _tz(cls, v: datetime) -> datetime:
        if v.tzinfo is None or v.utcoffset() is None:
            raise ValueError("a time must carry its timezone")
        return v

    @field_validator("tenant_id", "project_id")
    @classmethod
    def _uuid(cls, v: str) -> str:
        return str(UUID(v.strip()))

    @field_validator("decision_id", "order_id", "attempt_id", "approved_revision", "order_revision")
    @classmethod
    def _ids(cls, v: str | None) -> str | None:
        return None if v is None else canonical_id(v)

    @field_validator("project")
    @classmethod
    def _project(cls, v: str) -> str:
        if not v or v != v.strip():
            raise ValueError("project must be a bare name")
        return v

    @field_validator("repo")
    @classmethod
    def _repo(cls, v: str | None) -> str | None:
        if v is None:
            return None
        out = v.strip().lower().removesuffix(".git")
        if not _REPO.match(out):
            raise ValueError(f"not an owner/repo: {v!r}")
        return out

    @field_validator("head_sha", "merge_sha")
    @classmethod
    def _sha(cls, v: str | None) -> str | None:
        if v is not None and not _SHA.match(v):
            raise ValueError("a SHA must be a full lower-case commit id")
        return v

    @field_validator("environment")
    @classmethod
    def _env(cls, v: str | None) -> str | None:
        if v is not None and not _ENV.match(v):
            raise ValueError(f"not an environment name: {v!r}")
        return v

    @model_validator(mode="after")
    def _typed(self) -> StageReceipt:
        rule = RULES[self.kind]
        for need in SCOPE:
            if getattr(self, need) is None:
                raise ValueError(f"a receipt needs its canonical {need}")
        if self.source != rule.source:
            raise ValueError(f"{self.kind} comes only from {rule.source}")
        if self.status not in rule.statuses:
            raise ValueError(f"{self.kind} cannot have status {self.status!r}")
        for need in rule.needs:
            if getattr(self, need) is None:
                raise ValueError(f"{self.kind} needs {need}")
        if self.pr_number is not None and (self.pr_number < 1 or self.repo is None):
            raise ValueError("a PR number needs its repository")
        if self.generation is not None and self.generation < 1:
            raise ValueError("generation starts at 1")
        if not self._reference_ok(rule.reference):
            raise ValueError(f"{self.kind} has the wrong kind of reference")
        if self.source_time > self.observed_at + CLOCK_SKEW:
            raise ValueError("an event cannot happen after it was seen")
        return self

    def _reference_ok(self, form: str) -> bool:
        ref = self.reference
        if form == "decision":
            return ref == f"decision:{self.decision_id}"
        if form == "attempt":
            return ref == f"attempt:{self.attempt_id}"
        if form == "pr":
            return ref == f"{self.repo}#{self.pr_number}"
        if form == "job":
            try:
                return ref == f"job:{UUID(ref.removeprefix('job:'))}"
            except ValueError:
                return False
        return ref.startswith("deploy:") and bool(_DEPLOY_ID.match(ref.removeprefix("deploy:")))

    def identity(self) -> dict[str, object]:
        """The receipt's identity: the canonical scope and the event's own
        identity. Facts the event carries and the observation are not in it."""
        return {
            "v": 1,
            "tenant_id": self.tenant_id,
            "project_id": self.project_id,
            "generation": self.generation,
            "repo": self.repo,
            "decision_id": self.decision_id,
            "approved_revision": self.approved_revision,
            "order_id": self.order_id,
            "order_revision": self.order_revision,
            "attempt_id": self.attempt_id,
            "kind": self.kind,
            "reference": self.reference,
            "status": self.status,
            "source_time": self.source_time.astimezone(UTC).isoformat(),
        }

    @property
    def idempotency_key(self) -> str:
        raw = json.dumps(self.identity(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(raw.encode()).hexdigest()

    @property
    def id(self) -> str:
        return str(uuid5(NAMESPACE_URL, f"minions:stage-receipt:{self.idempotency_key}"))
