"""The public issue for an incident (openspec self-healing-ops D4).

The product repo is public. An incident's issue and its comments are built
from the incident's own fields only (redacted summary, severity, status,
times, counts), never from ``impacts``' tenant ids, projects or raw errors.
Every piece of free text goes through ``redact_or_none`` with every tenant's
known identifiers; if that can't vouch for it, the issue says "Details in
incident ``<id>``" and nothing else.

One issue per incident. Later changes (more workspaces affected, a severity
change, resolution, regression) become at most one comment an hour; an issue
closes when its incident resolves and reopens on a regression.

A hidden marker (``<!-- minions-incident:<id> -->``) in the body lets a sweep
that crashed between creating the issue and saving its number find it again
instead of filing a duplicate.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Protocol

from minions.incidents.diagnosis_store import DiagnosisStore
from minions.incidents.models import Incident
from minions.incidents.redaction import redact_or_none

logger = logging.getLogger(__name__)

COMMENT_EVERY = timedelta(hours=1)
LABELS = ("incident", "minions:incident")
NEEDS_HUMAN = "needs-human"
LABEL_COLORS = {
    "incident": ("d73a4a", "Something in production is failing"),
    "minions:incident": ("5319e7", "Filed by the incident sweep"),
    "severity:critical": ("b60205", ""),
    "severity:high": ("d93f0b", ""),
    "severity:medium": ("fbca04", ""),
    NEEDS_HUMAN: ("e99695", "The automated diagnosis can't settle this one"),
}
TITLE_SUMMARY = 80
_KIND = re.compile(r"^[a-z][a-z0-9_]{0,40}$")  # our job kinds, never tenant text


def marker(incident_id: object) -> str:
    return f"<!-- minions-incident:{incident_id} -->"


@dataclass(frozen=True)
class FixRef:
    """A PR whose body says it fixes an incident's issue."""

    number: int
    merged: bool


# GitHub's closing keywords: "Fixes #12", "closes: #12", "Resolved #12".
_CLOSING = re.compile(r"\b(?:fix(?:e[sd])?|close[sd]?|resolve[sd]?)\s*:?\s+#(\d+)\b", re.I)


def closing_refs(body: str) -> set[int]:
    return {int(n) for n in _CLOSING.findall(body or "")}


class IssueTracker(Protocol):
    """The slice of the GitHub client the publisher needs."""

    def fixing_prs(self, issues: list[int], since: datetime) -> dict[int, FixRef]:
        """For each issue number, the PR updated since ``since`` that says it
        fixes it (a merged one wins over an open one). Closed-unmerged PRs
        don't count."""
        ...

    def find_incident_issue(self, incident_id: str) -> int | None: ...
    def create_issue(self, *, title: str, body: str, labels: list[str]) -> int: ...
    def comment(self, number: int, body: str) -> None: ...
    def update(self, number: int, *, state: str, labels: list[str]) -> None: ...


@dataclass(frozen=True)
class Published:
    """What the issue last told the public."""

    severity: str
    status: str
    tenants: int
    regression: bool

    @classmethod
    def of(cls, inc: Incident) -> Published:
        return cls(
            severity=inc.severity,
            status="resolved" if inc.status == "resolved" else "open",
            tenants=inc.tenant_count,
            regression=inc.regression,
        )

    @classmethod
    def load(cls, raw: dict[str, object] | None) -> Published | None:
        if not raw:
            return None
        return cls(
            severity=str(raw.get("severity", "")),
            status=str(raw.get("status", "")),
            tenants=int(str(raw.get("tenants", 0))),
            regression=bool(raw.get("regression", False)),
        )

    def dump(self) -> dict[str, object]:
        return {
            "severity": self.severity,
            "status": self.status,
            "tenants": self.tenants,
            "regression": self.regression,
        }


@dataclass
class PublishReport:
    filed: list[int]
    commented: list[int]
    deferred: list[int]  # rate-limited this sweep
    failed: list[str]
    diagnosed: list[int] = field(default_factory=list)  # diagnosis comments posted
    fixes: list[int] = field(default_factory=list)  # fix PRs linked this sweep


# --- composing ------------------------------------------------------------


def kinds(inc: Incident) -> list[str]:
    return sorted({i.kind for i in inc.impacts if _KIND.match(i.kind)})


def safe_summary(inc: Incident, known: Iterable[str]) -> str | None:
    """The summary, if the gate vouches for it."""
    return redact_or_none(inc.summary, known)


def labels_for(inc: Incident, *, needs_human: bool = False) -> list[str]:
    return [*LABELS, f"severity:{inc.severity}", *([NEEDS_HUMAN] if needs_human else [])]


def compose_issue(inc: Incident, known: Iterable[str]) -> tuple[str, str]:
    known = list(known)
    what = ", ".join(kinds(inc)) or "jobs"
    summary = safe_summary(inc, known)
    if summary is None:
        return f"Incident: {what} failing", f"{marker(inc.id)}\nDetails in incident `{inc.id}`.\n"
    short = summary if len(summary) <= TITLE_SUMMARY else summary[: TITLE_SUMMARY - 1] + "…"
    lines = [
        marker(inc.id),
        f"**Severity:** {inc.severity}"
        + (" · **regression** of a resolved incident" if inc.regression else ""),
        f"**Job kinds:** {what}",
        f"**Error (redacted):** `{summary}`",
        f"**First seen:** {_utc(inc.first_seen)} · **last seen:** {_utc(inc.last_seen)}",
        f"**Failures:** {inc.occurrences} across {_workspaces(inc.tenant_count)}",
        f"**Incident:** `{inc.id}`",
        "",
        "Filed by the incident sweep. This issue names no customer: identifiers are",
        "replaced with placeholders, and tenant details stay in the private incident",
        "record.",
    ]
    return f"Incident: {what} failing ({short})", "\n".join(lines) + "\n"


def compose_comment(before: Published, now_: Published, inc: Incident) -> str | None:
    """What changed since the issue last spoke, or None if nothing public did."""
    lines: list[str] = []
    if before.status == "resolved" and now_.status == "open":
        lines.append("Failing again: reopened as a regression.")
    if now_.tenants > before.tenants:
        lines.append(f"Now affecting {_workspaces(now_.tenants)}.")
    if now_.severity != before.severity:
        lines.append(f"Severity is now **{now_.severity}** (was {before.severity}).")
    if before.status == "open" and now_.status == "resolved":
        how = "a fix merged" if inc.resolution == "fixed" else "no failures for 24 h"
        lines.append(f"Resolved: {how}. {inc.occurrences} failures in all.")
    return "\n\n".join(lines) + "\n" if lines else None


def _utc(t: datetime) -> str:
    return f"{t.astimezone(UTC):%Y-%m-%d %H:%M} UTC"


def _workspaces(n: int) -> str:
    return f"{n} workspace" + ("" if n == 1 else "s")


def _leaks(text: str, known: Iterable[str]) -> bool:
    """Last check on the finished text: no known identifier anywhere."""
    lowered = text.lower()
    return any(k.strip().lower() in lowered for k in known if k and len(k.strip()) >= 3)


# --- publishing -----------------------------------------------------------


def publish(
    incidents: Iterable[Incident],
    tracker: IssueTracker,
    now: datetime,
    known: Iterable[str],
    save: Callable[[Incident], None],
    diagnoses: DiagnosisStore | None = None,
) -> PublishReport:
    """File, comment, close or reopen as needed, then post each finished
    diagnosis once (D5). One incident's failure never stops the rest; it is
    retried next sweep."""
    known = list(known)
    incidents = list(incidents)
    report = PublishReport(filed=[], commented=[], deferred=[], failed=[])
    try:
        _link_fixes(incidents, tracker, save, report)
    except Exception as e:  # noqa: BLE001 - retried next sweep
        logger.warning("linking incident fixes failed: %s", e)
    for inc in incidents:
        try:
            _publish_one(inc, tracker, now, known, save, report, diagnoses)
        except Exception as e:  # noqa: BLE001 - retried next sweep
            logger.warning("incident issue for %s failed: %s", inc.id, e)
            report.failed.append(str(inc.id))
    if diagnoses is not None:
        _post_diagnoses(incidents, tracker, now, known, diagnoses, report)
    return report


def _link_fixes(
    incidents: list[Incident],
    tracker: IssueTracker,
    save: Callable[[Incident], None],
    report: PublishReport,
) -> None:
    """An open PR that says it fixes an incident's issue makes the incident
    ``fix_proposed``; once that PR merges it is the incident's ``fix_pr``, so
    the incident later resolves as ``fixed`` and gets its lesson (D6, D7)."""
    waiting = [
        i
        for i in incidents
        if i.issue_number is not None and i.status != "resolved" and i.fix_pr is None
    ]
    if not waiting:
        return
    since = min(i.first_seen for i in waiting)
    refs = tracker.fixing_prs([i.issue_number for i in waiting if i.issue_number], since)
    for inc in waiting:
        ref = refs.get(inc.issue_number or -1)
        if ref is None:
            continue
        changed = False
        if ref.merged:
            inc.fix_pr = f"#{ref.number}"
            changed = True
        if inc.status in ("open", "diagnosing"):
            inc.status = "fix_proposed"
            changed = True
        if changed:
            save(inc)
            report.fixes.append(ref.number)


def _needs_human(inc: Incident, diagnoses: DiagnosisStore | None) -> bool:
    if diagnoses is None:
        return False
    rec = diagnoses.get(str(inc.id))
    return rec is not None and rec.state == "needs_human"


def _post_diagnoses(
    incidents: list[Incident],
    tracker: IssueTracker,
    now: datetime,
    known: list[str],
    diagnoses: DiagnosisStore,
    report: PublishReport,
) -> None:
    """One comment per diagnosis, through the gate. Waits for the issue."""
    from minions.incidents.diagnosis import compose_public_comment

    by_id = {str(i.id): i for i in incidents}
    for rec in diagnoses.unposted():
        inc = by_id.get(rec.incident_id)
        if inc is None or inc.issue_number is None:
            continue
        try:
            text = compose_public_comment(rec, inc, known)
            if _leaks(text, known):
                text = f"Diagnosis ready in incident `{inc.id}`.\n"
            tracker.comment(inc.issue_number, text)
            if rec.state == "needs_human":
                state = "closed" if inc.status == "resolved" else "open"
                tracker.update(
                    inc.issue_number, state=state, labels=labels_for(inc, needs_human=True)
                )
            diagnoses.mark_posted(rec.incident_id, now)
            report.diagnosed.append(inc.issue_number)
        except Exception as e:  # noqa: BLE001 - retried next sweep
            logger.warning("diagnosis comment for %s failed: %s", inc.id, e)
            report.failed.append(str(inc.id))


def _publish_one(
    inc: Incident,
    tracker: IssueTracker,
    now: datetime,
    known: list[str],
    save: Callable[[Incident], None],
    report: PublishReport,
    diagnoses: DiagnosisStore | None = None,
) -> None:
    current = Published.of(inc)
    if inc.issue_number is None:
        if inc.status == "resolved":
            return  # over before it was ever filed: nothing to tell
        number = tracker.find_incident_issue(str(inc.id))
        if number is None:
            title, body = compose_issue(inc, known)
            if _leaks(title + body, known):
                title, body = (
                    "Incident: jobs failing",
                    f"{marker(inc.id)}\nDetails in incident `{inc.id}`.\n",
                )
            number = tracker.create_issue(title=title, body=body, labels=labels_for(inc))
            report.filed.append(number)
        inc.issue_number = number
        inc.issue_published = current.dump()
        inc.issue_updated_at = now
        save(inc)
        return

    before = Published.load(inc.issue_published) or current
    if before == current:
        return
    if inc.issue_updated_at is not None and now - inc.issue_updated_at < COMMENT_EVERY:
        report.deferred.append(inc.issue_number)
        return
    text = compose_comment(before, current, inc)
    if text is not None:
        if _leaks(text, known):
            text = f"Updated: details in incident `{inc.id}`.\n"
        tracker.comment(inc.issue_number, text)
        report.commented.append(inc.issue_number)
    if before.status != current.status or before.severity != current.severity:
        state = "closed" if current.status == "resolved" else "open"
        tracker.update(
            inc.issue_number,
            state=state,
            labels=labels_for(inc, needs_human=_needs_human(inc, diagnoses)),
        )
    inc.issue_published = current.dump()
    inc.issue_updated_at = now
    save(inc)


class GitHubIssueTracker:
    """``IssueTracker`` over the scoped GitHub client, for one repo."""

    def __init__(self, repo: str, token: str) -> None:
        from minions.github.client import GitHubClient

        self._gh = GitHubClient(token=token, repo=repo)
        self._labels_ready = False

    def _ensure_labels(self) -> None:
        if self._labels_ready:
            return
        for name, (color, description) in LABEL_COLORS.items():
            self._gh.ensure_label(name=name, color=color, description=description)
        self._labels_ready = True

    def find_incident_issue(self, incident_id: str) -> int | None:
        tag = marker(incident_id)
        for issue in self._gh.list_open_issues(label="minions:incident", per_page=100):
            if tag in (issue.body or ""):
                return issue.number
        return None

    def create_issue(self, *, title: str, body: str, labels: list[str]) -> int:
        self._ensure_labels()
        return self._gh.create_issue(title=title, body=body, labels=labels).number

    def comment(self, number: int, body: str) -> None:
        self._gh.comment_on_issue(number=number, body=body)

    def fixing_prs(self, issues: list[int], since: datetime) -> dict[int, FixRef]:
        wanted = set(issues)
        out: dict[int, FixRef] = {}
        for pr in self._gh.list_recent_pull_requests(since=since):
            if pr["state"] == "closed" and not pr["merged"]:
                continue
            for n in closing_refs(pr["body"]) & wanted:
                ref = FixRef(number=pr["number"], merged=pr["merged"])
                if n not in out or (ref.merged and not out[n].merged):
                    out[n] = ref
        return out

    def update(self, number: int, *, state: str, labels: list[str]) -> None:
        self._ensure_labels()
        self._gh.update_issue(number=number, state=state, labels=labels)
