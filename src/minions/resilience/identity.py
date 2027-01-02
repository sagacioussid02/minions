"""Typed failure identity (team-resilience D1).

A failure's private id is built from the relevant *structured* evidence the
failing step reports, by evidence type, never from raw output or timing.
One generic detector compares these ids; there is no detector per failure
kind. A failure with no structured cause evidence has an **unknown**
identity: it can be shown, but it never proves two failures are the same.

The public display key is the existing redacted incident signature. It
truncates and collapses identifiers, so it is for display only and is never
used to decide sameness.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Literal

from minions.incidents.signature import signature

EvidenceKind = Literal["test", "dependency", "diagnostic", "job", "none"]


@dataclass(frozen=True)
class FailureEvidence:
    """Structured evidence of one failure.

    Fill the fields that belong to ``kind``; the rest stay empty.

    - ``test``: ``workflow`` + ``check`` + ``test_ids`` (full node ids)
    - ``dependency``: ``package`` + ``ranges`` + ``platform``
    - ``diagnostic``: ``code`` + ``subject`` (file and symbol)
    - ``job``: ``failure_kind`` + ``step``
    - ``none``: only ``step``/``command``/``raw`` are known -> unknown id
    """

    kind: EvidenceKind
    source: str  # ci | preflight | job | fix_loop | gate | question
    workflow: str = ""
    check: str = ""
    test_ids: tuple[str, ...] = ()
    package: str = ""
    ranges: tuple[str, ...] = ()
    platform: str = ""
    code: str = ""
    subject: str = ""
    failure_kind: str = ""
    step: str = ""
    command: str = ""
    raw: str = field(default="", compare=False)


@dataclass(frozen=True)
class FailureId:
    """A failure's identity. ``key`` is None when the identity is unknown."""

    key: str | None
    display: str  # redacted, safe to show; never used for sameness

    @property
    def known(self) -> bool:
        return self.key is not None


def _structured(ev: FailureEvidence) -> dict[str, object] | None:
    if ev.kind == "test" and ev.check and ev.test_ids:
        return {
            "kind": "test",
            "workflow": ev.workflow,
            "check": ev.check,
            "tests": sorted(set(ev.test_ids)),
        }
    if ev.kind == "dependency" and ev.package and ev.ranges:
        return {
            "kind": "dependency",
            "package": ev.package.lower(),
            "ranges": sorted(set(ev.ranges)),
            "platform": ev.platform,
        }
    if ev.kind == "diagnostic" and ev.code and ev.subject:
        return {"kind": "diagnostic", "code": ev.code, "subject": ev.subject}
    if ev.kind == "job" and ev.failure_kind and ev.step:
        return {"kind": "job", "failure_kind": ev.failure_kind, "step": ev.step}
    return None


def failure_id(ev: FailureEvidence) -> FailureId:
    """The private identity of ``ev`` plus its redacted display key."""
    display = signature(ev.source, ev.raw or ev.step or ev.command or ev.kind).text
    fields = _structured(ev)
    if fields is None:
        return FailureId(key=None, display=display)
    fields["source"] = ev.source
    blob = json.dumps(fields, sort_keys=True, separators=(",", ":"))
    return FailureId(key=hashlib.sha256(blob.encode()).hexdigest(), display=display)
