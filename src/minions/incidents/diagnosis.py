"""On-call diagnosis of an incident (openspec self-healing-ops D5).

After each sweep the worker takes at most one open incident, most severe
first, and asks the Principal-tier model what broke. The evidence:

* the private record: the redacted summary plus up to three sample errors,
  with every known customer identifier replaced first (the call may land on
  a fallback provider, even a free tier that trains on prompts; the operator
  still sees the raw samples in the private record);
* the product repo's PRs merged in the 24 h before the incident started,
  with their diffs;
* where the error's literal text appears in the code (job errors keep no
  traceback, so this stands in for the code location).

The reply is one JSON object: the suspected PR (one of those listed, or
none), the cause, the proposed fix, the test that would catch it, and
whether it needs a human. The full reply stays private (``incident_diagnoses``
and the operator email). The issue publisher posts it only through
``redact_or_none``, field by field; any field the gate can't vouch for turns
the whole comment into "Diagnosis ready in incident ``<id>``".

Spend is capped: before each call the worst case for the largest prompt this
module will build is reserved against the incident ($2 by default) and the
last 24 h ($10). Past the incident cap the diagnosis is ``needs_human`` and
nothing more is spent; past the daily cap it waits. A failed call is
refunded (a provider error bills nothing) and retried up to three times.
"""

from __future__ import annotations

import json
import logging
import os
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from minions.incidents.diagnosis_store import (
    MAX_ATTEMPTS,
    DiagnosisRecord,
    DiagnosisStore,
    claimable,
)
from minions.incidents.models import Incident
from minions.incidents.redaction import redact, redact_or_none

logger = logging.getLogger(__name__)

MERGE_WINDOW = timedelta(hours=24)
MAX_PROMPT_CHARS = 60_000
MAX_OUTPUT_TOKENS = 2_000
MAX_PATCH_CHARS = 3_000
MAX_FILES_PER_PR = 8
MAX_SAMPLES = 3
MAX_SAMPLE_CHARS = 1_500
MAX_FIELD_CHARS = 1_200
PLATFORM_PROJECT = "minions-platform"

Notify = Callable[[str, str], None]
Call = Callable[[list[dict[str, str]], str], str]  # (messages, incident id) -> reply


def _env_usd(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "") or default)
    except ValueError:
        return default


def incident_cap_usd() -> float:
    return _env_usd("MINIONS_DIAGNOSIS_INCIDENT_CAP_USD", 2.0)


def daily_cap_usd() -> float:
    return _env_usd("MINIONS_DIAGNOSIS_DAILY_CAP_USD", 10.0)


@dataclass(frozen=True)
class Candidate:
    """A PR merged shortly before the incident started. Public data."""

    number: int
    title: str
    merged_at: datetime
    files: list[tuple[str, str]] = field(default_factory=list)  # (path, patch)


@dataclass(frozen=True)
class CodeHit:
    path: str
    line: int
    snippet: str


@dataclass
class Deps:
    """What diagnosing needs from the outside world; injected for tests."""

    call: Call
    model: str
    candidates: Callable[[Incident], list[Candidate]]
    code_root: Path | None = None
    known: list[str] = field(default_factory=list)  # replaced in samples before any call


# --- evidence ---------------------------------------------------------------

_PLACEHOLDER = re.compile(r"<[a-z]+>")


def literal_fragments(summary: str) -> list[str]:
    """The fixed text of an error message: the parts between placeholders,
    long enough to find in the code."""
    parts = [p.strip(" :;,.'\"()") for p in _PLACEHOLDER.split(summary)]
    return sorted({p for p in parts if len(p) >= 12}, key=len, reverse=True)


def find_code(fragments: Iterable[str], root: Path, *, limit: int = 3) -> list[CodeHit]:
    """Where those fragments appear in the package's own source."""
    frags = list(fragments)
    if not frags or not root.is_dir():
        return []
    hits: list[CodeHit] = []
    for path in sorted(root.rglob("*.py")):
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            continue
        for i, line in enumerate(lines):
            if any(f in line for f in frags):
                lo, hi = max(0, i - 15), min(len(lines), i + 16)
                rel = f"src/minions/{path.relative_to(root).as_posix()}"
                hits.append(CodeHit(rel, i + 1, "\n".join(lines[lo:hi])))
                break
        if len(hits) >= limit:
            break
    return hits


def build_messages(
    inc: Incident,
    candidates: list[Candidate],
    hits: list[CodeHit],
    known: Iterable[str] = (),
) -> list[dict[str, str]]:
    known = list(known)
    kinds = ", ".join(sorted({i.kind for i in inc.impacts})) or "unknown"
    samples = []
    for imp in inc.impacts[:MAX_SAMPLES]:
        names = [*known, imp.tenant_id, imp.project]
        sample = redact(imp.sample_error, names)[:MAX_SAMPLE_CHARS]
        samples.append(f"- {imp.kind}: {sample}")
    merges = []
    for c in candidates:
        files = "\n".join(
            f"--- {path}\n{(patch or '')[:MAX_PATCH_CHARS]}"
            for path, patch in c.files[:MAX_FILES_PER_PR]
        )
        merges.append(
            f"### PR #{c.number}: {c.title} (merged {c.merged_at:%Y-%m-%d %H:%M} UTC)\n{files}"
        )
    code = [f"### {h.path}:{h.line}\n{h.snippet}" for h in hits]
    user = "\n\n".join(
        [
            "## Incident",
            f"Summary (redacted): {inc.summary}",
            f"Job kinds: {kinds}. Severity: {inc.severity}. Regression: {inc.regression}.",
            f"First seen {inc.first_seen:%Y-%m-%d %H:%M} UTC, last seen "
            f"{inc.last_seen:%Y-%m-%d %H:%M} UTC, {inc.occurrences} failures across "
            f"{inc.tenant_count} workspace(s).",
            "## Sample errors (customer identifiers replaced with placeholders)",
            "\n".join(samples) or "(none)",
            "## PRs merged into main in the 24 h before it started",
            "\n\n".join(merges) or "(none)",
            "## Where the error text appears in the code",
            "\n\n".join(code) or "(not found)",
        ]
    )[:MAX_PROMPT_CHARS]
    system = (
        "You are the on-call principal engineer for the minions platform, an "
        "autonomous engineering org. A background job type is failing repeatedly "
        "in production. From the evidence, name the most likely cause.\n\n"
        "Reply with ONE JSON object and nothing else:\n"
        '{"suspected_pr": <a PR number from the list, or null>,\n'
        ' "cause": "<two or three sentences>",\n'
        ' "fix": "<the change you propose, naming files>",\n'
        ' "test": "<the test that would have caught it, naming the test file>",\n'
        ' "needs_human": <true if the evidence is not enough to say>,\n'
        ' "reason": "<why a human is needed, or empty>"}\n\n'
        "Never repeat a customer's project name, repository, URL, email or id: "
        "say 'the project' or 'the workspace'. Your reply is published after "
        "redaction, and anything that looks like an identifier hides all of it."
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def parse_reply(text: str, candidates: list[Candidate]) -> dict[str, object]:
    """The model's JSON, checked. Raises ValueError when there's none."""
    match = re.search(r"\{.*\}", text, re.S)
    if not match:
        raise ValueError("the reply holds no JSON object")
    raw: Any = json.loads(match.group(0))
    if not isinstance(raw, dict):
        raise ValueError("the reply's JSON is not an object")
    by_number = {c.number: c for c in candidates}
    pr = str(raw.get("suspected_pr") or "").lstrip("#")
    number = int(pr) if pr.isdigit() else None
    suspect = by_number.get(number) if number is not None else None

    def text_field(key: str) -> str:
        value = raw.get(key)
        return str(value).strip()[:MAX_FIELD_CHARS] if value else ""

    return {
        "suspected_pr": suspect.number if suspect else None,
        "suspected_title": suspect.title if suspect else "",
        "cause": text_field("cause"),
        "fix": text_field("fix"),
        "test": text_field("test"),
        "needs_human": bool(raw.get("needs_human")),
        "reason": text_field("reason"),
    }


def worst_case_usd(model: str) -> float:
    """The most one call can cost: the largest prompt this module builds plus
    the full output budget. Characters over-count tokens, which is the point."""
    from minions.cost import estimate_cost_usd

    return estimate_cost_usd(model, MAX_PROMPT_CHARS // 3 + 1_000, MAX_OUTPUT_TOKENS)


# --- composing --------------------------------------------------------------


def compose_public_comment(rec: DiagnosisRecord, inc: Incident, known: Iterable[str]) -> str:
    """The issue comment. Every model-written field passes the gate, or the
    comment is a pointer to the private record."""
    known = list(known)
    pointer = f"Diagnosis ready in incident `{inc.id}`.\n"
    r = rec.result
    if r.get("budget"):
        return (
            "**Needs a human.** The automated diagnosis reached its spending cap "
            f"for this incident. Details in incident `{inc.id}`.\n"
        )
    fields: dict[str, str] = {}
    for key in ("cause", "fix", "test", "reason"):
        value = str(r.get(key) or "")
        if not value:
            continue
        safe = redact_or_none(value, known)
        if safe is None:
            return pointer
        fields[key] = safe
    lines = ["**On-call diagnosis** (automated; a person reviews any fix before it merges)", ""]
    if r.get("suspected_pr"):
        lines.append(f"**Suspected change:** #{r['suspected_pr']}")
    else:
        lines.append("**Suspected change:** none of the PRs merged in the 24 h before it started")
    if "cause" in fields:
        lines.append(f"**Cause:** {fields['cause']}")
    if "fix" in fields:
        lines.append(f"**Proposed fix:** {fields['fix']}")
    if "test" in fields:
        lines.append(f"**Test that would catch it:** {fields['test']}")
    if rec.state == "needs_human":
        why = fields.get("reason") or "the evidence isn't enough to say."
        lines.append(f"**Needs a human:** {why}")
    return "\n".join(lines) + "\n"


def compose_operator_email(rec: DiagnosisRecord, inc: Incident) -> tuple[str, str]:
    """Private: the full reply, unredacted, plus what it cost."""
    r = rec.result
    head = {
        "done": "diagnosed",
        "needs_human": "needs a human",
        "failed": "diagnosis failed",
        "running": "diagnosing",
    }[rec.state]
    subject = f"[minions] Incident {head}: {inc.summary[:80]}"
    lines = [f"Incident {inc.id} ({inc.severity}).", ""]
    if rec.state == "failed":
        lines.append(f"Diagnosis failed {rec.attempts} times; the last error was:")
        lines.append(rec.error or "(none)")
    elif r.get("budget"):
        lines.append(
            f"Stopped at the ${incident_cap_usd():.2f} per-incident cap "
            f"(reserved ${rec.cost_usd:.2f}). Nothing more will be spent on it."
        )
    else:
        if r.get("suspected_pr"):
            lines.append(f"Suspected change: #{r['suspected_pr']} {r.get('suspected_title', '')}")
        else:
            lines.append("Suspected change: none of the recent merges.")
        for key, label in (("cause", "Cause"), ("fix", "Fix"), ("test", "Test")):
            if r.get(key):
                lines += ["", f"{label}: {r[key]}"]
        if rec.state == "needs_human":
            lines += ["", f"Needs a human: {r.get('reason') or 'no reason given'}"]
    lines += ["", f"Reserved spend so far: ${rec.cost_usd:.2f}."]
    return subject, "\n".join(lines) + "\n"


# --- running ----------------------------------------------------------------


def diagnose_next(
    *,
    incidents: list[Incident],
    store: DiagnosisStore,
    deps: Deps,
    now: datetime,
    notify: Notify,
    per_incident_cap: float | None = None,
    daily_cap: float | None = None,
) -> DiagnosisRecord | None:
    """Diagnose at most one open incident. Returns its record, or None when
    there was nothing to do (or the daily cap says wait)."""
    per_cap = incident_cap_usd() if per_incident_cap is None else per_incident_cap
    day_cap = daily_cap_usd() if daily_cap is None else daily_cap
    worst = worst_case_usd(deps.model)
    if store.spent_since(now - timedelta(hours=24)) + worst > day_cap:
        logger.info("incident diagnosis waits: the daily cap of $%.2f is reached", day_cap)
        return None

    by_id = {str(i.id): i for i in incidents}
    eligible: list[Incident] = []
    for inc in incidents:
        if inc.status == "resolved":
            continue
        rec = store.get(str(inc.id))
        if not claimable(rec, now):
            continue
        if rec is not None and rec.cost_usd + worst > per_cap:
            rec.state, rec.finished_at = "needs_human", now
            rec.result = {"needs_human": True, "budget": True}
            store.finish(rec)
            _tell(notify, rec, inc)
            continue
        eligible.append(inc)

    rec = store.claim(eligible, now, worst)
    if rec is None:
        return None
    inc = by_id[rec.incident_id]
    try:
        candidates = deps.candidates(inc)
        hits = find_code(literal_fragments(inc.summary), deps.code_root) if deps.code_root else []
        text = deps.call(build_messages(inc, candidates, hits, deps.known), str(inc.id))
        result = parse_reply(text, candidates)
    except Exception as e:  # noqa: BLE001 - recorded, refunded, retried
        rec.state, rec.finished_at = "failed", now
        rec.error = f"{type(e).__name__}: {e}"[:2_000]
        rec.cost_usd = max(0.0, rec.cost_usd - worst)  # a failed call bills nothing
        if _provider_outage(e):
            # Every provider refused (no credit, all down): says nothing about the
            # incident, so it doesn't use up an attempt. Retried in 30 minutes.
            rec.attempts -= 1
        store.finish_with_attempts(rec)
        logger.warning("incident diagnosis for %s failed: %s", inc.id, rec.error)
        if rec.attempts >= MAX_ATTEMPTS:
            _tell(notify, rec, inc)
        return rec

    rec.state = "needs_human" if result["needs_human"] else "done"
    rec.result, rec.finished_at = result, now
    store.finish(rec)
    _tell(notify, rec, inc)
    return rec


def _provider_outage(e: BaseException) -> bool:
    from minions.llm_failover import LLMProvidersExhaustedError

    return isinstance(e, LLMProvidersExhaustedError)


def _tell(notify: Notify, rec: DiagnosisRecord, inc: Incident) -> None:
    subject, body = compose_operator_email(rec, inc)
    try:
        notify(subject, body)
    except Exception as e:  # noqa: BLE001 - the record is the source of truth
        logger.warning("diagnosis email for %s failed: %s", inc.id, e)


# --- production wiring ------------------------------------------------------


def github_candidates(repo: str, token: str) -> Callable[[Incident], list[Candidate]]:
    """PRs merged into the product repo's default branch in the 24 h before
    the incident's first failure, with their diffs."""
    from minions.github.client import GitHubClient

    gh = GitHubClient(token=token, repo=repo)

    def _candidates(inc: Incident) -> list[Candidate]:
        base = gh.get_default_branch()
        prs = gh.list_merged_pull_requests(
            base=base, since=inc.first_seen - MERGE_WINDOW, until=inc.first_seen, limit=10
        )
        out = []
        for pr in prs:
            files = gh.list_pull_request_files(int(pr["number"]), per_page=MAX_FILES_PER_PR)
            out.append(
                Candidate(
                    number=int(pr["number"]),
                    title=str(pr["title"]),
                    merged_at=pr["merged_at"],
                    files=[(str(f["filename"]), str(f.get("patch") or "")) for f in files],
                )
            )
        return out

    return _candidates


def principal_call() -> tuple[Call, str]:
    """The Principal-tier model with provider failover, its spend attributed
    to the platform (``minions-platform``, decision id = incident id), never
    to a tenant."""
    from minions.cost import clear_attribution, set_attribution
    from minions.llm import llm_for_role
    from minions.models.roles import Role, resolve_model_id
    from minions.secrets import get_anthropic_api_key

    model = resolve_model_id(Role.PRINCIPAL)
    llm = llm_for_role(
        Role.PRINCIPAL, api_key=get_anthropic_api_key(), max_tokens=MAX_OUTPUT_TOKENS
    )

    def _call(messages: list[dict[str, str]], incident_id: str) -> str:
        set_attribution(
            project=PLATFORM_PROJECT,
            decision_id=incident_id,
            role=Role.PRINCIPAL.value,
            founder=True,
        )
        try:
            payload: Any = messages  # CrewAI's LLMMessage is this dict shape
            return str(llm.call(payload))
        finally:
            clear_attribution()

    return _call, model


def code_root() -> Path:
    return Path(__file__).resolve().parents[1]
