"""Run the signal collectors for one project (crew-initiative design §2).

A collector is a plain function ``(ctx) -> list[Signal]`` that reads what is
already there (GitHub, health samples, the dossier, learning facts, the
project's own lint) and never calls an LLM. Each one declares what it needs;
a collector whose input isn't available is reported as skipped, not failed.

Collectors run in parallel with a timeout each. One that raises or times out
is reported and the rest still count: the sweep never fails because of one
collector.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol

from minions.initiative.models import Evidence, Signal, signature_for

if TYPE_CHECKING:
    from minions.models.manifest import Manifest
    from minions.preflight.models import PreflightReport

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_SECONDS = 60.0
# The preflight collector installs dependencies: it gets longer.
SLOW_TIMEOUT_SECONDS = 900.0
MAX_SIGNALS_PER_COLLECTOR = 8

Need = Literal["github", "tree", "samples", "learning", "dossier", "checks"]


class GitHubReads(Protocol):
    """The read-only slice of ``GitHubClient`` the collectors use."""

    def get_branch_ref(self, branch: str) -> Any: ...
    def list_commit_check_runs(self, sha: str) -> list[dict[str, Any]]: ...
    def list_commit_statuses(self, sha: str) -> list[dict[str, Any]]: ...
    def list_workflow_runs(self, *, branch: str, per_page: int = 50) -> list[dict[str, Any]]: ...
    def list_open_pull_requests(self, *, per_page: int = 50) -> list[dict[str, Any]]: ...
    def get_pr_check_status(self, number: int) -> tuple[str | None, str | None]: ...
    def list_issues_least_recently_updated(
        self, *, per_page: int = 100
    ) -> list[dict[str, Any]]: ...
    def list_merged_pull_requests(
        self, *, base: str, since: datetime, until: datetime, limit: int = 20
    ) -> list[dict[str, Any]]: ...
    def list_branches(self, *, prefix: str | None = None) -> list[Any]: ...
    def list_pull_request_files(
        self, number: int, *, per_page: int = 30
    ) -> list[dict[str, Any]]: ...
    def list_files(self, *, branch: str) -> list[str]: ...
    def get_text_file(self, *, path: str, branch: str) -> str | None: ...


@dataclass(frozen=True)
class HealthSample:
    check_path: str
    ts: datetime
    ok: bool
    status_code: int | None = None
    error: str | None = None
    sample_id: str = ""


@dataclass(frozen=True)
class LearningFact:
    fact: str
    kind: str
    role: str
    created_at: datetime


@dataclass
class CollectContext:
    """Everything a collector may read for one project. Reads are cached."""

    manifest: Manifest
    tenant_id: str
    now: datetime = field(default_factory=lambda: datetime.now(UTC))
    gh: GitHubReads | None = None
    repo_root: Path | None = None
    health_samples: Callable[[], list[HealthSample]] | None = None
    learning_facts: Callable[[], list[LearningFact]] | None = None
    dossier_markdown: Callable[[], str | None] | None = None
    run_checks: Callable[[], PreflightReport | None] | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _cache: dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def project(self) -> str:
        return self.manifest.name

    @property
    def branch(self) -> str:
        return self.manifest.source.default_branch

    def _memo(self, key: str, fn: Callable[[], Any]) -> Any:
        with self._lock:
            if key in self._cache:
                return self._cache[key]
        value = fn()
        with self._lock:
            self._cache.setdefault(key, value)
            return self._cache[key]

    def github(self) -> GitHubReads:
        if self.gh is None:
            raise MissingInputError("github")
        return self.gh

    def head_sha(self) -> str:
        gh = self.github()
        return str(self._memo("head_sha", lambda: gh.get_branch_ref(self.branch).sha))

    def files(self) -> list[str]:
        gh = self.github()
        return list(self._memo("files", lambda: gh.list_files(branch=self.branch)))

    def read_file(self, path: str) -> str | None:
        gh = self.github()
        return self._memo(  # type: ignore[no-any-return]
            f"file:{path}", lambda: gh.get_text_file(path=path, branch=self.branch)
        )

    def has(self, need: Need) -> bool:
        return {
            "github": self.gh is not None,
            "tree": self.repo_root is not None,
            "samples": self.health_samples is not None,
            "learning": self.learning_facts is not None,
            "dossier": self.dossier_markdown is not None,
            "checks": self.run_checks is not None and self.repo_root is not None,
        }[need]

    def signal(
        self,
        source: str,
        *,
        key: tuple[str, ...],
        title: str,
        evidence: list[Evidence],
        strength: float,
        facts: dict[str, str | int | float | bool | None] | None = None,
    ) -> Signal:
        return Signal(
            source=source,
            project=self.project,
            tenant_id=self.tenant_id,
            signature=signature_for(source, self.project, *key),
            title=title[:200],
            evidence=evidence,
            strength=strength,
            facts=facts or {},
        )


class MissingInputError(RuntimeError):
    """A collector asked for an input this run doesn't have."""


def evidence_id(source: str, *parts: object) -> str:
    """A short, stable id a proposal can cite: ``ci:3f2a9c1e``."""
    return f"{source}:{signature_for(source, '', *(str(p) for p in parts))[:8]}"


@dataclass(frozen=True)
class Collector:
    name: str
    fn: Callable[[CollectContext], list[Signal]]
    needs: tuple[Need, ...] = ()
    timeout: float = DEFAULT_TIMEOUT_SECONDS


@dataclass
class CollectorReport:
    name: str
    signals: int = 0
    seconds: float = 0.0
    skipped: str | None = None
    error: str | None = None


@dataclass
class SweepSignals:
    project: str
    signals: list[Signal] = field(default_factory=list)
    reports: list[CollectorReport] = field(default_factory=list)

    def evidence_ids(self) -> set[str]:
        return {e.id for s in self.signals for e in s.evidence}


def collect_signals(ctx: CollectContext, collectors: list[Collector]) -> SweepSignals:
    """Run ``collectors`` for one project. Never raises."""
    out = SweepSignals(project=ctx.project)
    runnable: list[Collector] = []
    for c in collectors:
        missing = [n for n in c.needs if not ctx.has(n)]
        if missing:
            out.reports.append(CollectorReport(c.name, skipped="no " + ", ".join(missing)))
        else:
            runnable.append(c)

    # One thread each: collectors wait on I/O, and a queued collector must not
    # spend its timeout waiting for a free worker.
    pool = ThreadPoolExecutor(max_workers=max(1, len(runnable)), thread_name_prefix="collector")
    try:
        started = {c.name: time.monotonic() for c in runnable}
        futures = {c.name: pool.submit(c.fn, ctx) for c in runnable}
        seen: set[str] = set()
        for c in runnable:
            report = CollectorReport(c.name)
            remaining = max(0.0, c.timeout - (time.monotonic() - started[c.name]))
            try:
                signals = futures[c.name].result(timeout=remaining)
            except FutureTimeout:
                report.error = f"timed out after {c.timeout:g}s"
                signals = []
            except MissingInputError as e:
                report.skipped = f"no {e}"
                signals = []
            except Exception as e:  # noqa: BLE001 - one collector never fails the sweep
                logger.warning("initiative collector %s failed", c.name, exc_info=True)
                report.error = f"{type(e).__name__}: {e}"[:300]
                signals = []
            report.seconds = round(time.monotonic() - started[c.name], 2)
            kept = []
            for s in signals[:MAX_SIGNALS_PER_COLLECTOR]:
                if s.signature in seen:
                    continue
                seen.add(s.signature)
                kept.append(s)
            report.signals = len(kept)
            out.signals.extend(kept)
            out.reports.append(report)
    finally:
        # Don't wait on a collector that timed out; its thread finishes on its own.
        pool.shutdown(wait=False, cancel_futures=True)
    return out
