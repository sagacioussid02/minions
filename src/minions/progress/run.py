"""One project's summary pass: gather merged crew PRs, write the points, save."""

from __future__ import annotations

import logging
from collections.abc import Iterable
from datetime import datetime
from typing import TYPE_CHECKING, Any, Protocol

from minions.progress.model import ProgressSummary
from minions.progress.store import SummaryStoreLike
from minions.progress.writer import MAX_PRS, Call, ChangedFile, MergedPR, write_points

if TYPE_CHECKING:
    from minions.crews.engineer_runs_store import EngineerRunRecord

logger = logging.getLogger(__name__)


class PRReader(Protocol):
    def get_pull_request(self, number: int) -> Any: ...

    def list_pull_request_files(
        self, number: int, *, per_page: int = 30
    ) -> list[dict[str, Any]]: ...


def merged_runs(runs: Iterable[EngineerRunRecord]) -> list[EngineerRunRecord]:
    """Merged crew PRs, newest first, one per PR number, at most ``MAX_PRS``."""
    seen: set[int] = set()
    out: list[EngineerRunRecord] = []
    ordered = sorted(
        (r for r in runs if r.pr_state == "merged" and r.pr_number and r.merged_at),
        key=lambda r: r.merged_at,  # type: ignore[arg-type,return-value]
        reverse=True,
    )
    for r in ordered:
        if r.pr_number in seen:
            continue
        seen.add(r.pr_number)  # type: ignore[arg-type]
        out.append(r)
    return out[:MAX_PRS]


def read_pr(run: EngineerRunRecord, gh: PRReader | None) -> MergedPR:
    """Title and changed files from GitHub; the run's own file list if
    GitHub cannot be read. Never the PR body."""
    number = int(run.pr_number or 0)
    title = ""
    files = [ChangedFile(path=p) for p in run.files_changed]
    if gh is not None:
        try:
            title = str(gh.get_pull_request(number).title or "")
            got = gh.list_pull_request_files(number, per_page=100)
            files = [
                ChangedFile(path=f["filename"], additions=f["additions"], deletions=f["deletions"])
                for f in got
                if f.get("filename")
            ] or files
        except Exception as e:  # noqa: BLE001 - fall back to the run's record
            logger.info("could not read PR #%s: %s", number, e)
    return MergedPR(number=number, title=title, merged_at=run.merged_at, files=files)  # type: ignore[arg-type]


def run_progress_summary(
    *,
    tenant_id: str,
    project: str,
    runs: Iterable[EngineerRunRecord],
    store: SummaryStoreLike,
    gh: PRReader | None,
    call: Call | None,
    now: datetime,
    dry_run: bool = True,
) -> str:
    """Rewrite the summary if a merge is newer than the one it covers."""
    merged = merged_runs(runs)
    if not merged:
        return "nothing merged yet"
    newest = merged[0].merged_at
    current = store.get(tenant_id, project)
    if current and current.through_merged_at and newest and current.through_merged_at >= newest:
        return "up to date"
    prs = [read_pr(r, gh) for r in merged]
    functional, non_functional, writer = write_points(prs, None if dry_run else call)
    summary = ProgressSummary(
        tenant_id=tenant_id,
        project=project,
        generated_at=now,
        through_merged_at=newest,
        functional=functional,
        non_functional=non_functional,
        writer=writer,
    )
    what = (
        f"{len(functional)} functional, {len(non_functional)} non-functional point(s) "
        f"from {len(prs)} merged PR(s), written by the {writer}"
    )
    if dry_run:
        return f"would write {what}"
    store.save(summary)
    return f"wrote {what}"
