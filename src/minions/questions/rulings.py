"""Rulings are actions (beta R6).

When a crew PR uses up its repair attempts, the fix loop escalates it with a
question and stops touching the PR until the escalation is answered. Before
this module nothing read the answer: the PO's decision or the owner's reply
was stored as prose, ``escalated_question_id`` was never cleared, and the PR
sat there forever (wordtally #5).

``apply_pr_rulings`` runs in the tenant ``pr_review`` job, before the repair
queue. For each escalated open PR it reads the escalation's answer and
carries it out:

* ``another_round`` — the repair counters reset and the escalation clears, so
  the repair loop takes the PR up again. The crew may grant this once per PR;
  a second crew grant goes back to the owner instead.
* ``close`` — the PR is closed with a comment and the run is marked closed.
* ``leave`` — nothing changes; the PR stays open for the owner, who merges or
  closes it by hand.
* ``merge`` — a crew (PO) ruling only, producible only as the typed
  ``pr_action`` on a DECIDED question (never parsed from prose). It clears
  the escalation without resetting the attempt counters and routes the PR
  into the ordinary crew-merge path (exact-head review, CI and the
  budget / consent / hold / lease gates, ending in the two-write merge
  protocol). It is applied only when the scoped PR, the ruled head and
  the saved crew-merge consent all check out at apply time.

An owner's answer that names none of these, or names more than one, is put
back to the owner with a note saying what the worker can do. Nothing here
ever approves anything, and the ``merge`` ruling itself makes no GitHub
merge, approval or ready-marking call: the merge path does that, behind
its own gates.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel

from minions.models.question import QuestionRecord, QuestionStatus

if TYPE_CHECKING:
    from minions.crews.engineer_runs_store import EngineerRunRecord
    from minions.github.client import GitHubClient
    from minions.models.manifest import Manifest
    from minions.questions.store_factory import QuestionStoreLike

logger = logging.getLogger(__name__)

PrAction = Literal["another_round", "close", "leave", "merge"]
PR_ACTIONS: tuple[PrAction, ...] = ("another_round", "close", "leave", "merge")

# The crew may grant one extra round per PR; after that only the owner can.
CREW_ROUNDS_PER_PR = 1

RulingStatus = Literal["applied", "waiting", "reasked", "error"]

_ALIASES: dict[str, PrAction] = {
    "another_round": "another_round",
    "another round": "another_round",
    "another review round": "another_round",
    "retry": "another_round",
    "reset": "another_round",
    "close": "close",
    "close_pr": "close",
    "merge": "merge",
    "merge_pr": "merge",
    "leave": "leave",
    "leave_open": "leave",
    "keep_open": "leave",
}

_ANOTHER = re.compile(
    r"\b(reset|retry|try again|another (?:fix |repair |review )?(?:round|try|attempt)"
    r"|one more (?:round|try|attempt|fix)"
    # Dec 26, AaaG #32: "Make the changes then and merge it then".
    r"|make (?:the |these |those )?(?:changes|fixes)"
    r"|fix the (?:issues|comments|review)"
    r"|address (?:the |these |those )?(?:comments|changes|review|feedback))\b",
    re.IGNORECASE,
)
_CLOSE = re.compile(
    r"(?:^\s*close\b|\bclose (?:it|the pr|this pr|this|that pr|the pull request)\b"
    r"|\babandon\b|\bclosed (?:it|this|that)\b)",
    re.IGNORECASE,
)
_LEAVE = re.compile(
    r"\b(leave it|leave the pr|keep (?:it )?open|i'?ll (?:merge|fix|handle|look)"
    r"|merge (?:it )?(?:myself|manually|by hand)|let me (?:merge|fix|handle))\b",
    re.IGNORECASE,
)
_INSTRUCTION = re.compile(
    r"\b(fix|fixes|change|update|upgrade|bump|address|resolve|patch|remove|rename)\b",
    re.IGNORECASE,
)
_NEGATED = re.compile(r"\b(?:don'?t|do not|never|no)\s+\w+", re.IGNORECASE)


def normalize_pr_action(value: Any) -> PrAction | None:
    """The action a model wrote, or None for anything else."""
    if value is None:
        return None
    key = str(value).strip().lower().replace("-", "_")
    return _ALIASES.get(key) or _ALIASES.get(key.replace("_", " "))


def parse_pr_action(text: str | None) -> PrAction | None:
    """The action a written answer asks for; None when unclear or several.

    Deliberately has no ``merge`` pattern (clean-sprint-unblock D-A1):
    merge wording in prose — "Merge the PR as it is" — yields no ruling.
    A merge ruling exists only as the typed ``pr_action`` a structured
    proposal carries (``normalize_pr_action``)."""
    if not text:
        return None
    plain = _NEGATED.sub(" ", text)
    patterns: tuple[tuple[PrAction, re.Pattern[str]], ...] = (
        ("another_round", _ANOTHER),
        ("close", _CLOSE),
        ("leave", _LEAVE),
    )
    found = [action for action, pattern in patterns if pattern.search(plain)]
    return found[0] if len(found) == 1 else None


def parse_owner_answer(text: str | None) -> PrAction | None:
    """An owner's written answer: an action it names, or, when it names none
    but says what to fix (Dec 26, twin #120: "Security scan is failing so
    you need to fix that first"), another round with their words as the
    repair's brief. A crew decision never takes this reading."""
    action = parse_pr_action(text)
    if action is not None or not text:
        return action
    plain = _NEGATED.sub(" ", text)
    if any(p.search(plain) for p in (_ANOTHER, _CLOSE, _LEAVE)):
        return None  # several actions named: unclear
    return "another_round" if _INSTRUCTION.search(plain) else None


def ruling_of(q: QuestionRecord) -> tuple[PrAction | None, str]:
    """(action, who) for a settled escalation; (None, "") while it waits.

    ``merge`` is returned only here and only from the typed field:
    ``parse_pr_action`` never returns it, and an owner's answer is read
    through ``parse_owner_answer``, which never returns it either."""
    if q.status is QuestionStatus.DECIDED:
        action = normalize_pr_action(q.pr_action) or parse_pr_action(q.decision)
        return action, "crew"
    if q.status is QuestionStatus.ANSWERED:
        return parse_owner_answer(q.answer), "owner"
    if q.status is QuestionStatus.DROPPED:
        # High risk, owner silent: nothing merges and the PR stays open.
        return "leave", "crew"
    if q.status is QuestionStatus.ASKED and q.recommendation == _UNCLEAR:
        # An answer an earlier sweep couldn't read and put back to the owner.
        # Read it again, so a reading added since (AaaG #32, Dec 26: "make the
        # changes then merge it") applies without the owner answering twice.
        action = parse_owner_answer(q.answer)
        if action is not None:
            return action, "owner"
    return None, ""


class RulingOutcome(BaseModel):
    decision_id: str
    project: str
    pr_number: int | None = None
    question_id: str
    status: RulingStatus
    action: PrAction | None = None
    by: str = ""
    reason: str = ""


_UNCLEAR = (
    "I couldn't tell from your answer what to do with this pull request. Reply "
    "with one of: 'another round' (one more automatic fix), 'close it', or "
    "'leave it' (you'll merge or fix it yourself)."
)
_CREW_LIMIT = (
    "The crew already gave this pull request one extra repair round and it still "
    "didn't pass. Should it get another round, be closed, or be left for you?"
)


_MOVED = (
    "The pull request changed after this was decided (it's now at {head}). "
    "Should it get another repair round, be closed, or be left for you?"
)


def _current_head(
    record: EngineerRunRecord,
    manifest: Manifest | None,
    open_github: Callable[[Manifest], GitHubClient | None],
    *,
    client: GitHubClient | None = None,
) -> str | None:
    """The PR's current head, or None when it cannot be read.

    When ``client`` is given it is the ONLY client used (PR-A3c): the
    head is never read through a second ``open_github`` call."""
    head, _ok = _read_head(record, manifest, open_github, client=client)
    return head


def _read_head(
    record: EngineerRunRecord,
    manifest: Manifest | None,
    open_github: Callable[[Manifest], GitHubClient | None],
    *,
    client: GitHubClient | None = None,
    client_only: bool = False,
) -> tuple[str | None, bool]:
    """(head, read_ok) for the PR's current head. ``read_ok`` is False
    when the head could not be read at all — unknown is never equal.
    With ``client_only`` a missing client is unreadable, never a reason
    to open a second one."""
    if record.pr_number is None:
        return None, False
    github = client
    if github is None and client_only:
        return None, False
    if github is None:
        if manifest is None:
            return None, False
        try:
            github = open_github(manifest)
        except Exception:  # noqa: BLE001 - unreadable never loosens a gate
            return None, False
    if github is None:
        return None, False
    try:
        with github:
            head = github.get_pull_request(record.pr_number).head_sha
    except Exception:  # noqa: BLE001 - unreadable never loosens a gate
        return None, False
    return (head or None), bool(head)


def _head_check(
    record: EngineerRunRecord,
    manifest: Manifest | None,
    open_github: Callable[[Manifest], GitHubClient | None],
    *,
    client: GitHubClient | None = None,
    client_only: bool = False,
) -> tuple[str, str | None]:
    """Tri-state head comparison (PR-A3c): ("no_pin", None) when the
    escalation pinned no head, ("equal", head), ("moved", head), or
    ("unreadable", None) when the head could not be read successfully.
    Error/unknown NEVER reads as equal."""
    pinned = record.escalated_at_head
    if not pinned:
        return "no_pin", None
    head, ok = _read_head(record, manifest, open_github, client=client, client_only=client_only)
    if not ok or head is None:
        return "unreadable", None
    return ("equal", head) if head == pinned else ("moved", head)


def _head_moved(
    record: EngineerRunRecord,
    manifest: Manifest | None,
    open_github: Callable[[Manifest], GitHubClient | None],
    *,
    client: GitHubClient | None = None,
) -> str | None:
    """The PR's current head when it differs from the escalated one."""
    state, head = _head_check(record, manifest, open_github, client=client)
    return head if state == "moved" else None


def _decision_identity_mismatch(q: QuestionRecord, record: EngineerRunRecord) -> str | None:
    """Why the question's recorded decision/task identity does not bind
    to this run, or None when it does (PR-A3c): an explicit
    ``related_decision_id``, or a ``decision:`` blocks scope, that names
    a different decision than the run's. An absent identity binds
    nothing and is not a mismatch."""
    if q.related_decision_id is not None and str(q.related_decision_id) != str(record.decision_id):
        return (
            f"the question is recorded against decision {q.related_decision_id}, "
            f"but this run is decision {record.decision_id}"
        )
    if q.blocks and q.blocks.startswith("decision:"):
        bound = q.blocks[len("decision:") :].strip()
        if bound and bound != str(record.decision_id):
            return (
                f"the question blocks decision {bound}, "
                f"but this run is decision {record.decision_id}"
            )
    return None


def _prior_denial(record: EngineerRunRecord, qid: str) -> str | None:
    """Why an earlier sweep's denial still binds this question, or None."""
    if any(r.question_id == str(qid) and r.result == "denied" for r in record.ruling_receipts):
        return "this question was denied earlier and cannot authorize anything now"
    return None


def _still_at_pin(github: Any, record: EngineerRunRecord) -> bool:
    """Whether the PR is still open at the escalation's pinned head, read
    on the given (already validated) client. Unreadable is False."""
    pinned = record.escalated_at_head
    if not pinned or record.pr_number is None:
        return False
    try:
        pr = github.get_pull_request(record.pr_number)
    except Exception:  # noqa: BLE001 - unreadable never loosens a gate
        return False
    state = getattr(pr, "state", None)
    if state is not None and state != "open":
        return False
    return getattr(pr, "head_sha", None) == pinned


def _current_pin_problem(
    q: QuestionRecord,
    record: EngineerRunRecord,
    manifest: Manifest | None,
    open_github: Callable[[Manifest], GitHubClient | None],
) -> str | None:
    """Repair B round 4 (Dot): why the PR is not, as read now, open at the
    escalation's pinned head on one client scoped to the question's
    repository; None when it is. Unreadable never passes."""
    if not record.escalated_at_head:
        return "the escalation was not pinned to a version of the PR"
    identity, _ = _question_pr_identity(q)
    gh: Any = None
    if manifest is not None:
        with suppress(Exception):
            gh = open_github(manifest)
    state, client_repo = _client_repo_state(gh)
    if gh is None or state != "known" or identity is None or client_repo != identity[0]:
        return "the pull request could not be read on a client scoped to its repository"
    with gh:
        at_pin = _still_at_pin(gh, record)
    if not at_pin:
        return "the pull request is no longer open at the head this was asked about"
    return None


def _approval_problem(
    q: QuestionRecord, record: EngineerRunRecord, manifest: Manifest | None
) -> str | None:
    """Why the question's settled approval does not authorize an effect
    on this run now (repair B round 2), or None.

    The approval revision is the frozen settle-time fact set. It must
    exist, must not be marked stale, and must name the same PR (repo and
    number), decision and risk as the question does now and as this run
    does. A legacy question with no revision is read-unverified."""
    if q.approval_stale_reason:
        return f"the approval is stale ({q.approval_stale_reason})"
    rev = q.approval_revision
    if not isinstance(rev, dict):
        return "no approval revision was captured when this was settled; read-unverified"
    rev_state = rev.get("pr_state")
    if rev_state not in (None, "open"):
        return f"the PR was {rev_state} when this was approved"
    rev_repo = _norm_repo(rev.get("related_pr_repo"))
    rev_num = rev.get("related_pr_number")
    url_repo, url_num = _ref_parts(rev.get("related_pr_url"))
    if (rev_repo and url_repo and rev_repo != url_repo) or (
        rev_num is not None and url_num is not None and rev_num != url_num
    ):
        return "the approved revision names two different PRs"
    rev_repo = rev_repo or url_repo
    rev_num = rev_num if rev_num is not None else url_num
    identity, _ = _question_pr_identity(q)
    m_repo, u_repo, r_num, _ = _record_pr_parts(record, manifest)
    run_repo = m_repo or u_repo
    if identity is None or rev_repo != identity[0] or rev_num != identity[1]:
        return "the PR this was approved for is not the PR the question names now"
    if rev_repo != run_repo or rev_num != r_num:
        return "the PR this was approved for is not this run's PR"
    rev_dec = rev.get("related_decision_id")
    now_dec = str(q.related_decision_id) if q.related_decision_id else None
    if rev_dec != now_dec or (rev_dec is not None and rev_dec != str(record.decision_id)):
        return "the decision this was approved for has changed"
    if rev.get("risk") != q.risk:
        return "the risk this was approved at has changed"
    return None


def _scope_problem(
    q: QuestionRecord, record: EngineerRunRecord, manifest: Manifest | None
) -> tuple[str | None, str | None]:
    """Repair B: whether ``q`` is in this run's canonical scope.

    ``("foreign", why)`` when the question belongs to another project;
    ``("pr", why)`` when it is this project's but names a contradictory
    PR, or one other than the run's (round 2: it may be that PR's valid
    ruling, so it is never mutated from here); ``("unbound", why)`` when
    the question or run names no full PR identity; ``(None, None)``
    when the question is bound to exactly this run's PR."""
    if q.project != record.project:
        return "foreign", (
            f"the question is for project {q.project}, this run is for {record.project}"
        )
    identity, contradiction = _question_pr_identity(q)
    if contradiction is not None:
        return "pr", (
            f"The ruling cannot be applied: {contradiction}. Which pull request "
            "should it apply to, or should it be left for you?"
        )
    m_repo, u_repo, r_num, r_contra = _record_pr_parts(record, manifest)
    if r_contra is not None:
        return "pr", (
            f"The ruling cannot be applied: {r_contra}. Which pull request "
            "should it apply to, or should it be left for you?"
        )
    if identity is None or identity[0] is None or identity[1] is None:
        return "unbound", "the question names no full PR identity"
    s_repo, s_num = identity
    rec_repo = m_repo or u_repo
    if rec_repo is None or r_num is None:
        return "unbound", "the run names no full PR identity"
    if (s_repo is not None and rec_repo is not None and s_repo != rec_repo) or (
        s_num is not None and r_num is not None and s_num != r_num
    ):
        return "pr", (
            f"The ruling was made about {s_repo}#{s_num}, but this escalation is for "
            f"{rec_repo}#{r_num}. Should it be applied here, or left for you?"
        )
    return None, None


def _norm_repo(repo: str | None) -> str | None:
    if not repo:
        return None
    r = repo.strip().lower().rstrip("/")
    return r.removesuffix(".git") or None


def _ref_parts(text: str | None) -> tuple[str | None, int | None]:
    """(repo, number) named by one PR reference, either field possibly
    absent: a full GitHub PR URL names both, a bare ``/pull/<n>`` only
    the number."""
    if not text:
        return None, None
    from minions.questions.view import parse_pr_reference

    ref = parse_pr_reference(text)
    if ref is not None:
        return _norm_repo(ref[0]), ref[1]
    m = re.search(r"/pull/(\d+)", text)
    return None, int(m.group(1)) if m else None


def _question_pr_identity(
    q: QuestionRecord,
) -> tuple[tuple[str | None, int | None] | None, str | None]:
    """The question's canonical PR identity, reconciled across every
    stored fact that names one (PR-A3): the parsed ``related_pr_repo`` /
    ``related_pr_number`` pair, ``related_pr_url``, and the ``pr:``
    blocks scope.

    Returns ``(identity, None)`` where identity is ``(repo, number)``
    (either may be None when only the other is named), ``(None, None)``
    when the question names no PR at all, and ``(None, contradiction)``
    when the fields disagree — the contradiction is named, never
    silently resolved by picking one field over another."""
    repos: set[str] = set()
    numbers: set[int] = set()

    def add(repo: str | None, number: int | None) -> None:
        if repo:
            repos.add(repo)
        if number is not None:
            numbers.add(number)

    add(_norm_repo(q.related_pr_repo), q.related_pr_number)
    add(*_ref_parts(q.related_pr_url))
    if q.blocks and q.blocks.startswith("pr:"):
        add(*_ref_parts(q.blocks[3:]))
    if len(repos) > 1 or len(numbers) > 1:
        bits = []
        if len(repos) > 1:
            bits.append(f"repos {', '.join(sorted(repos))}")
        if len(numbers) > 1:
            bits.append(f"PR numbers {', '.join(f'#{n}' for n in sorted(numbers))}")
        return None, "the question's stored PR identity names " + " and ".join(bits)
    if not repos and not numbers:
        return None, None
    return (next(iter(repos), None), next(iter(numbers), None)), None


def _record_pr_identity(
    record: EngineerRunRecord, manifest: Manifest | None
) -> tuple[str | None, int | None]:
    """The run record's canonical PR identity: the manifest's repo (the
    record's own PR URL when no manifest names one) and its PR number."""
    repo = _norm_repo(getattr(getattr(manifest, "source", None), "repo", None))
    if repo is None:
        repo, _ = _ref_parts(record.pr_url)
    return repo, record.pr_number


def _record_pr_parts(
    record: EngineerRunRecord, manifest: Manifest | None
) -> tuple[str | None, str | None, int | None, str | None]:
    """(manifest_repo, url_repo, number, contradiction) for a run
    record (PR-A3b): the manifest's repo and the record's own PR-URL
    repo are reported SEPARATELY — when both name a repo and they
    disagree, that is a contradiction, never silently resolved by
    letting the manifest win over the record's URL (Dot's retest)."""
    manifest_repo = _norm_repo(getattr(getattr(manifest, "source", None), "repo", None))
    url_repo, url_number = _ref_parts(record.pr_url)
    if url_number is not None and record.pr_number is not None and url_number != record.pr_number:
        return (
            manifest_repo,
            url_repo,
            record.pr_number,
            f"the run record names PR #{record.pr_number} but its PR URL names #{url_number}",
        )
    if manifest_repo is not None and url_repo is not None and manifest_repo != url_repo:
        return (
            manifest_repo,
            url_repo,
            record.pr_number,
            f"the project's manifest names {manifest_repo} but the run record's "
            f"PR URL names {url_repo}#{record.pr_number}",
        )
    return manifest_repo, url_repo, record.pr_number, None


def _client_repo(
    manifest: Manifest | None,
    open_github: Callable[[Manifest], GitHubClient | None],
) -> str | None:
    """The repo the CURRENT GitHub client is scoped to, when it names
    one (the real client carries ``repo``; a client that names none
    contributes no identity fact)."""
    if manifest is None:
        return None
    try:
        github = open_github(manifest)
    except Exception:  # noqa: BLE001 - an unreadable client never loosens a gate
        return None
    if github is None:
        return None
    return _norm_repo(getattr(github, "repo", None))


_CLIENT_REPO_MISSING = object()


def _client_repo_state(github: Any) -> tuple[str, str | None]:
    """The scoped-client state of ONE opened client (PR-A3b residuals):
    ``("known", repo)`` when the client names its repo, ``("unknown",
    None)`` when the client carries a repo attribute but it is empty /
    None — an explicitly unverified client, never routed on — and
    ``("absent", None)`` when the client carries no repo attribute at
    all (a legacy test double; the real ``GitHubClient`` always names
    its repo)."""
    if github is None:
        return "absent", None
    repo = getattr(github, "repo", _CLIENT_REPO_MISSING)
    if repo is _CLIENT_REPO_MISSING:
        return "absent", None
    normed = _norm_repo(repo if isinstance(repo, str) else None)
    return ("known", normed) if normed else ("unknown", None)


def _scoped_pr_number(q: QuestionRecord) -> int | None:
    """The PR number a question is scoped to, when its stored identity
    names one consistently. None when it names none — or contradicts
    itself, which ``_question_pr_identity`` reports separately."""
    identity, contradiction = _question_pr_identity(q)
    if identity is None or contradiction is not None:
        return None
    return identity[1]


def _merge_permit_denial(
    q: QuestionRecord,
    record: EngineerRunRecord,
    settings_for: Callable[[EngineerRunRecord, QuestionRecord], Any] | None,
) -> str | None:
    """Why the saved consent does not permit a crew merge of this PR, or
    None when it does (clean-sprint-unblock D-A2, precondition 3).

    The settings are re-read at apply time through ``settings_for`` the
    way ``judgment._permit_allows_merge`` loads them: any load failure,
    a missing record, or a non-active consent denies (fail-closed). The
    ruling's risk is the question's recorded risk; an unknown risk reads
    as high inside ``may()``, and high is never crew-mergeable."""
    from minions.settings.permit import ActionContext, may

    if settings_for is None:
        return "no saved project settings could be loaded for the merge ruling"
    try:
        settings = settings_for(record, q)
    except Exception as e:  # noqa: BLE001 - an unreadable record never loosens a gate
        return f"the project's saved settings could not be read ({type(e).__name__})"
    if settings is None:
        return "the project has no saved settings permitting a crew merge"
    try:
        permit = may(settings, "merge_pr", ActionContext(effective_risk=q.risk))
    except Exception as e:  # noqa: BLE001 - a permit error never loosens a gate
        return f"the crew-merge permit could not be read ({type(e).__name__})"
    return None if permit.allowed else str(permit.reason)


def _same_text(a: str | None, b: str | None) -> bool:
    def norm(t: str | None) -> str:
        return re.sub(r"\W+", " ", (t or "").lower()).strip()

    return bool(norm(a)) and norm(a) == norm(b)


def _defers_to_po(q: QuestionRecord) -> bool:
    """The owner answered with the question's default, which leaves the
    decision to the Product Owner. Also true for such an answer that an
    earlier sweep put back to the owner as unclear."""
    if not _same_text(q.answer, q.default_answer):
        return False
    if q.status is QuestionStatus.ANSWERED:
        return True
    return q.status is QuestionStatus.ASKED and q.recommendation == _UNCLEAR


def _reask(q: QuestionRecord, *, reason: str, now: datetime) -> None:
    q.status = QuestionStatus.ASKED
    q.authority = "owner"
    q.asked_at = now
    q.nudges_sent = 0
    q.last_nudged_at = None
    q.decide_at = None
    q.escalation_reason = reason
    q.recommendation = reason


def apply_pr_rulings(
    *,
    tenant_id: str | None,
    records: list[EngineerRunRecord],
    manifests_by_name: dict[str, Manifest],
    questions_store: QuestionStoreLike,
    engineer_runs_store: Any,
    open_github: Callable[[Manifest], GitHubClient | None],
    now: datetime | None = None,
    dry_run: bool = False,
    settings_for: Callable[[EngineerRunRecord, QuestionRecord], Any] | None = None,
    notifier: Any | None = None,
) -> list[RulingOutcome]:
    """Carry out the answer to each escalated open PR's question."""
    from minions.crews.skip_reasons import close_episode

    now = now or datetime.now(tz=UTC)
    outcomes: list[RulingOutcome] = []
    for record in records:
        qid = record.escalated_question_id
        if qid is None or (tenant_id is not None and record.tenant_id != tenant_id):
            continue
        if record.pr_number is None or record.pr_state not in (None, "open"):
            continue
        if record.ruling_applied_question_id == qid:
            continue  # carried out already; "leave" stays left

        def out(
            status: RulingStatus,
            reason: str,
            *,
            _r: EngineerRunRecord = record,
            _q: str = qid,
            **kw: Any,
        ) -> RulingOutcome:
            o = RulingOutcome(
                decision_id=_r.decision_id,
                project=_r.project,
                pr_number=_r.pr_number,
                question_id=_q,
                status=status,
                reason=reason,
                **kw,
            )
            outcomes.append(o)
            return o

        # PR-A3b: the head this ruling was escalated at, captured
        # before ANY branch below can clear it — the immutable
        # application receipt is written from this, never from the
        # mutable escalation fields after the fact.
        escalation_head = record.escalated_at_head

        def write_receipt(
            receipt_action: PrAction | None,
            result: str,
            *,
            _r: EngineerRunRecord = record,
            _q: str = qid,
            _head: str | None = escalation_head,
        ) -> None:
            """Persist the immutable application receipt (PR-A3b)
            BEFORE the escalation fields are cleared: scoped question
            id, action, head, and result ("routed" / "applied" /
            "waiting" / "denied"). ``lead_decision_for_ruling`` reads
            this receipt; a waiting/denied receipt is never promoted
            by a later escalation re-setting ``escalated_at_head``."""
            _r.ruling_receipt_question_id = str(_q)
            _r.ruling_receipt_action = receipt_action
            _r.ruling_receipt_head = _head
            _r.ruling_receipt_result = result
            _r.ruling_receipt_at = now
            # PR-A3b residuals: APPEND-ONLY per-question receipt log.
            # An existing receipt for THIS question is its terminal
            # record and is never rewritten; a receipt for a LATER
            # question is appended alongside it, never over it.
            from minions.crews.engineer_runs_store import RulingReceipt

            if not any(r.question_id == str(_q) for r in _r.ruling_receipts):
                _repo, _num = _ref_parts(_r.pr_url)
                _r.ruling_receipts.append(
                    RulingReceipt(
                        question_id=str(_q),
                        action=receipt_action,
                        head=_head,
                        result=result,
                        at=now,
                        project=_r.project,
                        repo=_repo,
                        pr_number=_num if _num is not None else _r.pr_number,
                    )
                )

        def clear_without_routing(
            applied_action: PrAction,
            *,
            receipt_result: str = "denied",
            _r: EngineerRunRecord = record,
            _q: str = qid,
        ) -> None:
            """The D-A6 clearing shape: the escalation clears and the
            ruling is stamped, but the PR is NOT routed — no counter
            reset, no crew round spent, no review/hold change. The
            ordinary owner path owns the PR from here.

            Repair B round 3 (Dot): only the escalation's own fields are
            cleared. A repair lease and the repair episode may belong to
            live work this ruling cannot prove it owns, so both stay."""
            write_receipt(applied_action, receipt_result)
            _r.escalated_question_id = None
            _r.escalated_at_head = None
            _r.ruling_applied_question_id = str(_q)
            _r.ruling_applied_action = applied_action
            _r.ruling_applied_at = now
            engineer_runs_store.update(_r)

        def deny_keep(
            denied_action: PrAction | None,
            reason: str,
            *,
            by_role: str | None = None,
            _r: EngineerRunRecord = record,
            _q: str = qid,
        ) -> None:
            """Repair B round 2: deny with no side effect. One denied
            receipt per question (append-only, so repeat sweeps add
            nothing), and the escalation, holds, repair lease, episode
            and counters all stay as they are."""
            # Round 4 (Dot): a settled answer that names no action (the
            # producer's default string, an unreadable reply) is denied
            # with its own receipt too, so recovery can recognise it.
            if not dry_run and not any(r.question_id == str(_q) for r in _r.ruling_receipts):
                write_receipt(denied_action, "denied")
                engineer_runs_store.update(_r)
            out("waiting", reason, action=denied_action, by=by_role)

        try:
            q = questions_store.get(qid)
            if q is None:
                out("waiting", "escalation question not found")
                continue
            # PR-A3c (4): the recorded decision/task identity is
            # validated BEFORE any re-ask, default delegation,
            # routing or hold-clearing. A mismatch is denied with its
            # own scoped receipt and no side effects — independent
            # holds are preserved exactly (clear_without_routing never
            # touches owner_must_merge).
            # Repair B (Dot #749, rounds 1 and 2): the question's
            # canonical scope (project, PR identity, decision) is checked
            # BEFORE any question mutation or clearing. A question that is
            # out of scope may be another PR's valid ruling: it is never
            # re-asked, delegated, routed or cleared from here. This run
            # gets one denied receipt (append-only per question) and
            # keeps its escalation, holds, lease and counters.
            early_manifest = manifests_by_name.get(record.project)
            manifest_for_scope = early_manifest
            scope_kind, scope_reason = _scope_problem(q, record, early_manifest)
            if scope_kind is None:
                decision_mismatch = _decision_identity_mismatch(q, record)
                if decision_mismatch is not None:
                    scope_kind, scope_reason = "decision", decision_mismatch
            if scope_kind in ("foreign", "pr", "decision"):
                f_action, f_by = ruling_of(q)
                logger.info("ruling for %s denied: %s", record.pr_url, scope_reason)
                deny_keep(
                    f_action,
                    f"the ruling's question is out of this run's scope: {scope_reason}; "
                    "it was denied, nothing was routed or cleared, and the question "
                    "was left untouched",
                    by_role=f_by,
                )
                continue
            # Legacy or incomplete identity: no authority handoff and no
            # re-ask on a guess (round 2). Effectful actions on an unbound
            # question keep their existing PR-A3b/A3c denial below.
            unbound = scope_kind == "unbound"

            def unverified(_q: QuestionRecord = q) -> None:
                # Round 4 (Dot): a settled answer on an unbound question
                # is denied with a receipt (the question itself is not
                # changed), so recovery can ask a fresh scoped question
                # instead of waiting on this one for ever.
                u_action, u_by = ruling_of(_q)
                deny_keep(
                    u_action,
                    "the question names no full PR identity (repo and number); "
                    "it is read-unverified and the question was not changed",
                    by_role=u_by,
                )

            if _defers_to_po(q) and unbound:
                unverified()
                continue
            # Repair B round 3 (Dot): before ANY authority transfer or
            # re-ask on a bound question, the same settled-approval checks
            # the effects use: a question denied once, a stale or missing
            # approval revision, or one that no longer matches. A default
            # handed to the PO is an authority transfer, so it also needs
            # the head the escalation was pinned to.
            pre_action, pre_by = ruling_of(q)
            capped_reask = (
                pre_action == "another_round"
                and pre_by == "crew"
                and record.rounds_granted_by_crew >= CREW_ROUNDS_PER_PR
            )
            mutates = _defers_to_po(q) or (pre_by and pre_action is None) or capped_reask
            if mutates and not dry_run:
                pre_problem = _prior_denial(record, qid) or _approval_problem(
                    q, record, manifest_for_scope
                )
                if pre_problem is None and _defers_to_po(q):
                    # Round 4 (Dot): pinned is not current. The PO handoff
                    # is an authority transfer, so the PR must still be
                    # open at the pinned head, read now on one client
                    # scoped to the question's repository.
                    pre_problem = _current_pin_problem(q, record, manifest_for_scope, open_github)
                if pre_problem is not None:
                    deny_keep(
                        pre_action,
                        f"{pre_problem}; the question was left as it is and a fresh "
                        "scoped question is needed",
                        by_role=pre_by,
                    )
                    continue
            if _defers_to_po(q):
                # The owner picked the default, which says the Product Owner
                # decides. Hand it to the PO's judgment now instead of asking
                # the owner again (Dec 26: twin #120/#121 sat re-asked).
                if not dry_run:
                    q.status = QuestionStatus.ASKED
                    q.authority = "po"
                    q.decide_at = now
                    q.judgment_queued_at = None
                    q.escalation_reason = "You left this to the Product Owner."
                    q.recommendation = None
                    questions_store.save(q)
                out("waiting", "the owner left it to the Product Owner", by="owner")
                continue
            action, by = ruling_of(q)
            if not by:
                out("waiting", f"escalation is {q.status.value}")
                continue
            if action is None and unbound:
                unverified()
                continue
            if action is None:
                if by == "owner":
                    if not dry_run:
                        _reask(q, reason=_UNCLEAR, now=now)
                        questions_store.save(q)
                    out("reasked", "the owner's answer named no action", by=by)
                else:
                    # A crew decision with no action is the old prose ruling:
                    # put it to the owner instead of letting it sit.
                    if not dry_run:
                        _reask(q, reason=_CREW_LIMIT if record.rounds_granted_by_crew else
                               "The crew's decision didn't say what to do with the PR. "
                               "Another round, close it, or leave it for you?", now=now)  # fmt: skip
                        questions_store.save(q)
                    out("reasked", "the crew's decision named no action", by=by)
                continue
            if (
                action == "another_round"
                and by == "crew"
                and record.rounds_granted_by_crew >= CREW_ROUNDS_PER_PR
                and unbound
            ):
                unverified()
                continue
            if (
                action == "another_round"
                and by == "crew"
                and record.rounds_granted_by_crew >= CREW_ROUNDS_PER_PR
            ):
                if not dry_run:
                    _reask(q, reason=_CREW_LIMIT, now=now)
                    questions_store.save(q)
                out("reasked", "the crew already granted its extra round", by=by)
                continue

            manifest = manifests_by_name.get(record.project)
            # PR-A3b residuals (i)+(ii): scope validation for EVERY
            # effectful action (merge, close, another_round/repair),
            # BEFORE any read/write side effect — not only inside the
            # merge branch. Exact question/run/project binding and ONE
            # scoped client (opened here, reused for the action below):
            # an explicitly unknown-repo client holds the ruling as
            # unverified; ambiguous/unreadable identities are denied,
            # never routed.
            scoped_gh: GitHubClient | None = None
            # PR-A3c: for a live effectful ruling the scoped client
            # opened in validation is the ONLY client the action may
            # use — a missing scoped client is never replaced by a
            # second open further down.
            effectful_live = action in ("merge", "close", "another_round") and not dry_run
            client_state, scoped_client_repo = "absent", None
            if action in ("merge", "close", "another_round") and not dry_run:
                if manifest is not None:
                    with suppress(Exception):
                        scoped_gh = open_github(manifest)
                client_state, scoped_client_repo = _client_repo_state(scoped_gh)
                if q.project != record.project:
                    reason = (
                        f"The ruling was decided on a question for project "
                        f"{q.project}, but this escalation is for project "
                        f"{record.project}. Should it be applied here, or left for you?"
                    )
                    _reask(q, reason=reason, now=now)
                    questions_store.save(q)
                    out("reasked",
                        f"the ruling's project {q.project} is not this run's {record.project}",
                        action=action, by=by)  # fmt: skip
                    continue
                v_identity, v_contradiction = _question_pr_identity(q)
                if v_contradiction is not None:
                    reason = (
                        f"The ruling cannot be applied: {v_contradiction}. "
                        "Which pull request should it apply to, or should it "
                        "be left for you?"
                    )
                    _reask(q, reason=reason, now=now)
                    questions_store.save(q)
                    out("reasked", f"contradictory PR identity: {v_contradiction}",
                        action=action, by=by)  # fmt: skip
                    continue
                v_mrepo, v_urepo, v_rnum, v_rcontra = _record_pr_parts(record, manifest)
                if v_rcontra is not None:
                    reason = (
                        f"The ruling cannot be applied: {v_rcontra}. "
                        "Which pull request should it apply to, or should it "
                        "be left for you?"
                    )
                    _reask(q, reason=reason, now=now)
                    questions_store.save(q)
                    out("reasked", f"contradictory run PR identity: {v_rcontra}",
                        action=action, by=by)  # fmt: skip
                    continue
                v_rec_repo = v_mrepo or v_urepo
                if v_identity is None:
                    # PR-A3c (1): NO PR identity at all on the question.
                    # Complete binding is required for EVERY effectful
                    # action, not only merge — a close / another_round
                    # with no verifiable PR identity is denied (waiting
                    # receipt, cleared without routing), never routed
                    # on the run's PR by default.
                    clear_without_routing(action, receipt_result="waiting")
                    out("waiting",
                        "the ruling names no PR with a full identity (repo and "
                        "number) on the question; it does not apply",
                        action=action, by=by)  # fmt: skip
                    continue
                if v_rec_repo is None or v_rnum is None:
                    clear_without_routing(action, receipt_result="waiting")
                    out("waiting",
                        "the run record does not name a full PR (repo and number); "
                        "the ruling does not apply",
                        action=action, by=by)  # fmt: skip
                    continue
                if v_identity is not None:
                    v_srepo, v_snum = v_identity
                    if v_srepo is None or v_snum is None:
                        if action != "merge":
                            # A partial scope names no exact PR this
                            # effectful ruling can bind to (the merge
                            # branch below keeps its own waiting shape).
                            clear_without_routing(action, receipt_result="waiting")
                            out("waiting",
                                "the ruling names no PR with a full identity (repo and "
                                "number) on the question; it does not apply",
                                action=action, by=by)  # fmt: skip
                            continue
                    elif (
                        v_rec_repo is None
                        or v_rnum is None
                        or v_srepo != v_rec_repo
                        or v_snum != v_rnum
                    ):
                        reason = (
                            f"The ruling was made about {v_srepo}#{v_snum}, but this "
                            f"escalation is for {v_rec_repo}#{v_rnum}. Should it be "
                            "applied here, or left for you?"
                        )
                        _reask(q, reason=reason, now=now)
                        questions_store.save(q)
                        out("reasked",
                            f"the ruling scoped {v_srepo}#{v_snum}, not {v_rec_repo}#{v_rnum}",
                            action=action, by=by)  # fmt: skip
                        continue
                if client_state == "unknown":
                    logger.info(
                        "ruling for %s held unverified: the GitHub client's repository is unknown",
                        record.pr_url,
                    )
                    clear_without_routing(action, receipt_result="denied")
                    out("waiting",
                        "the GitHub client's repository could not be verified; "
                        "the ruling is held unverified and was not routed",
                        action=action, by=by)  # fmt: skip
                    continue
                if client_state == "known":
                    expected_repo = (
                        v_identity[0]
                        if v_identity is not None and v_identity[0] is not None
                        else v_rec_repo
                    )
                    if expected_repo is not None and scoped_client_repo != expected_repo:
                        reason = (
                            f"The ruling was made about {expected_repo}, but the "
                            f"current GitHub client is scoped to {scoped_client_repo}. "
                            "Should it be applied here, or left for you?"
                        )
                        _reask(q, reason=reason, now=now)
                        questions_store.save(q)
                        out("reasked",
                            f"the ruling scoped {expected_repo}, not the client's {scoped_client_repo}",
                            action=action, by=by)  # fmt: skip
                        continue
            # PR-A3c (2)+(3): the head comparison uses the ONE
            # validated scoped client for effectful actions — never a
            # second open, never a fallback — and an unreadable head
            # is unverified, never "not moved": the ruling is held
            # with a denied receipt and no side effect.
            if action in ("merge", "close", "another_round") and not dry_run:
                head_state, head_now = _head_check(
                    record, manifest, open_github, client=scoped_gh, client_only=True
                )
            else:
                head_state, head_now = _head_check(record, manifest, open_github)
            if (
                head_state in ("unreadable", "no_pin")
                and action
                in (
                    "merge",
                    "close",
                    "another_round",
                )
                and not dry_run
            ):
                # Repair B (Dot #749): only an exact equal pinned head
                # authorizes an effectful action. No pin means the ruling
                # was not made about any known version of the PR, so it
                # is denied like an unreadable head; it never reads as
                # equal. The PR falls back to the owner's ordinary path,
                # where a fresh, scoped question can be asked.
                logger.info(
                    "ruling for %s held unverified: %s",
                    record.pr_url,
                    "no head was pinned" if head_state == "no_pin" else "the head was unreadable",
                )
                clear_without_routing(action, receipt_result="denied")
                if head_state == "no_pin":
                    reason = (
                        "the ruling was not pinned to a version of the pull request; "
                        "it was denied and not routed, and a fresh scoped question is needed"
                    )
                else:
                    reason = (
                        "the pull request's current head could not be verified against "
                        "the head this ruling was decided on; the ruling is held "
                        "unverified and was not routed"
                    )
                out("waiting", reason, action=action, by=by)
                continue
            moved = head_now if head_state == "moved" else None
            if moved is not None and action != "leave":
                # The ruling was made about another version of the PR, for
                # example the owner pushed a fix since. Ask again about this one.
                if not dry_run:
                    _reask(q, reason=_MOVED.format(head=moved[:7]), now=now)
                    questions_store.save(q)
                out("reasked", f"the PR moved to {moved[:7]} since the escalation",
                    action=action, by=by)  # fmt: skip
                continue
            if action == "merge":
                # D-A2: the merge preconditions are re-read now, at apply
                # time — scoped PR, ruled head, saved consent. A moved head
                # was re-asked above; the failures named here deny.
                #
                # PR-A3: the scope is the question's canonical PR identity
                # (repo + number reconciled across its stored facts),
                # matched against the run record's repo + number — never
                # the number alone, and never absent.
                identity, contradiction = _question_pr_identity(q)
                if contradiction is not None:
                    reason = (
                        f"The merge ruling cannot be applied: {contradiction}. "
                        "Which pull request should the crew merge, or should it "
                        "be left for you?"
                    )
                    if not dry_run:
                        _reask(q, reason=reason, now=now)
                        questions_store.save(q)
                    out("reasked", f"contradictory PR identity: {contradiction}",
                        action=action, by=by)  # fmt: skip
                    continue
                if identity is None or identity[0] is None or identity[1] is None:
                    # Absent OR PARTIAL scope (PR-A3b): the question
                    # must name a FULL PR identity — repo AND number.
                    # A number-only question (related_pr_number set, no
                    # repo/URL/blocks) names no exact PR this ruling can
                    # bind to, so it does not apply — partial identities
                    # are denied, never routed on the fields that happen
                    # to be present. No re-ask: re-asking cannot
                    # manufacture the scope a ruling was decided
                    # without, and a re-ask would loop on every sweep.
                    # Like the consent denial below (D-A6), the
                    # escalation clears without routing (receipt result
                    # "waiting") and the PR falls back to the owner's
                    # ordinary path.
                    logger.info(
                        "merge ruling for %s not applied: the question names "
                        "no full PR scope (identity=%s)",
                        record.pr_url,
                        identity,
                    )
                    if not dry_run:
                        clear_without_routing(action, receipt_result="waiting")
                    out("waiting",
                        "the merge ruling names no PR with a full identity (repo and "
                        "number) on the question; it does not apply",
                        action=action, by=by)  # fmt: skip
                    continue
                scoped_repo, scoped_number = identity
                manifest_repo, url_repo, record_number, record_contradiction = _record_pr_parts(
                    record, manifest
                )
                if record_contradiction is not None:
                    # PR-A3b: the run's own facts disagree (manifest
                    # repo vs the record's PR URL) — denied, naming
                    # both sides; the manifest never silently wins.
                    reason = (
                        f"The merge ruling cannot be applied: {record_contradiction}. "
                        "Which pull request should the crew merge, or should it "
                        "be left for you?"
                    )
                    if not dry_run:
                        _reask(q, reason=reason, now=now)
                        questions_store.save(q)
                    out("reasked", f"contradictory run PR identity: {record_contradiction}",
                        action=action, by=by)  # fmt: skip
                    continue
                record_repo = manifest_repo or url_repo
                if record_repo is None or record_number is None:
                    # The run itself names no full identity to bind
                    # against: denied without routing, visibly.
                    logger.info(
                        "merge ruling for %s not applied: the run record names "
                        "no full PR identity (repo=%s, number=%s)",
                        record.pr_url,
                        record_repo,
                        record_number,
                    )
                    if not dry_run:
                        clear_without_routing(action, receipt_result="waiting")
                    out("waiting",
                        "the run record does not name a full PR (repo and number); "
                        "the merge ruling does not apply",
                        action=action, by=by)  # fmt: skip
                    continue
                if scoped_number != record_number:
                    reason = (
                        f"The merge ruling was made about PR #{scoped_number}, but this "
                        f"escalation is for PR #{record_number}. Should the crew "
                        "merge this one, or leave it for you?"
                    )
                    if not dry_run:
                        _reask(q, reason=reason, now=now)
                        questions_store.save(q)
                    out("reasked", f"the ruling scoped PR #{scoped_number}, not #{record_number}",
                        action=action, by=by)  # fmt: skip
                    continue
                if scoped_repo != record_repo:
                    reason = (
                        f"The merge ruling was made about {scoped_repo}#{scoped_number}, "
                        f"but this escalation is for {record_repo}#{record_number}. "
                        "Should the crew merge this one, or leave it for you?"
                    )
                    if not dry_run:
                        _reask(q, reason=reason, now=now)
                        questions_store.save(q)
                    out("reasked",
                        f"the ruling scoped {scoped_repo}, not {record_repo}",
                        action=action, by=by)  # fmt: skip
                    continue
                # The ONE scoped client opened during validation above
                # is the client of record; only a dry run (no scoped
                # client opened) falls back to opening one here.
                client_repo = (
                    scoped_client_repo
                    if scoped_gh is not None
                    else _client_repo(manifest, open_github)
                )
                if client_repo is not None and client_repo != scoped_repo:
                    reason = (
                        f"The merge ruling was made about {scoped_repo}#{scoped_number}, "
                        f"but the current GitHub client is scoped to {client_repo}. "
                        "Should the crew merge this one, or leave it for you?"
                    )
                    if not dry_run:
                        _reask(q, reason=reason, now=now)
                        questions_store.save(q)
                    out("reasked",
                        f"the ruling scoped {scoped_repo}, not the client's {client_repo}",
                        action=action, by=by)  # fmt: skip
                    continue
                pinned = record.escalated_at_head
                current = None
                if pinned and scoped_gh is not None:
                    with suppress(Exception):
                        current = scoped_gh.get_pull_request(record.pr_number).head_sha or None
                elif pinned and dry_run:
                    # Only a dry run (no scoped client was opened, and
                    # it makes no side effect) may read through
                    # open_github here; a live ruling never opens a
                    # second client (PR-A3c).
                    current = _current_head(record, manifest, open_github)
                if not pinned or current is None or current != pinned:
                    reason = (
                        "The pull request's current head could not be checked against "
                        "the head this merge was decided on. Should it get another "
                        "repair round, be closed, or be left for you?"
                    )
                    if not dry_run:
                        _reask(q, reason=reason, now=now)
                        questions_store.save(q)
                    out("reasked", "the ruled head could not be verified at apply time",
                        action=action, by=by)  # fmt: skip
                    continue
                denial = _merge_permit_denial(q, record, settings_for)
                if denial is not None:
                    # Consent failure (D-A6, Amendment 1 / A2): consent is
                    # the owner's to renew and re-asking cannot renew it, so
                    # no re-ask is filed — but leaving the escalation set
                    # would strand the PR (pr_owner_sweep would keep
                    # reporting "awaiting operator answer" and the ordinary
                    # merge_pr ask would never be filed). Clear the
                    # escalation exactly as an applied merge ruling does
                    # (D-A3 clearing set + close_episode + the ruling
                    # stamp), WITHOUT zeroing the attempt counters,
                    # WITHOUT spending a crew round, and WITHOUT routing
                    # the PR (no review_status reset, no owner_must_merge
                    # change): the ordinary path owns it from here.
                    logger.info("merge ruling for %s not applied: %s", record.pr_url, denial)
                    if not dry_run:
                        clear_without_routing(action)
                    effective_risk = q.risk if q.risk in ("low", "medium", "high") else "high"
                    out("waiting",
                        f"consent does not cover merge at {effective_risk}",
                        action=action, by=by)  # fmt: skip
                    continue
            if action in ("merge", "close", "another_round") and not dry_run:
                # Repair B round 2 (Dot): the action binds to the revision
                # the question was settled on, not only to its live fields.
                prior_denial = _prior_denial(record, qid) is not None
                if prior_denial:
                    # A question denied once never authorizes later: a new
                    # answer needs a fresh question with its own revision.
                    deny_keep(
                        action,
                        "this question was denied earlier and cannot authorize an "
                        "action now; a fresh scoped question is needed",
                        by_role=by,
                    )
                    continue
                approval_problem = _approval_problem(q, record, manifest)
                if approval_problem is not None:
                    deny_keep(
                        action,
                        f"{approval_problem}; the ruling was denied and nothing changed",
                        by_role=by,
                    )
                    continue
                holder = record.repair_lease_holder
                if action == "another_round" and holder is not None:
                    # A live repair lease is never cleared or overridden by
                    # a ruling: ownership cannot be inferred from a name.
                    deny_keep(
                        action,
                        f"a repair lease is held by {holder}; the ruling waits and nothing changed",
                        by_role=by,
                    )
                    continue
            if dry_run:
                out("applied", "dry run", action=action, by=by)
                continue

            if action == "close":
                # Repair B round 3 (Dot): GitHub's close is an unconditional
                # state change with no expected-head condition, so a crew
                # close cannot be proven to land on the pinned head. The
                # close goes to the owner: the escalation clears without
                # routing, nothing is posted or closed, and the outcome
                # names the exact PR and head.
                handoff_reason = (
                    f"closing is left to you: close {record.pr_url} if you still want it "
                    f"closed (decided at head {(escalation_head or 'unknown')[:12]}); "
                    "nothing was posted or closed"
                )
                # Round 4 (Dot): the handoff is persisted with the clearing
                # in one write, and the repair loops ask nothing more about
                # this PR while it stands at this head.
                record.owner_action_handoff = {
                    "action": "close",
                    "pr_url": record.pr_url,
                    "head": escalation_head,
                    "question_id": str(qid),
                    "reason": handoff_reason,
                    "at": now.isoformat(),
                }
                clear_without_routing(action, receipt_result="waiting")
                if notifier is not None:
                    with suppress(Exception):
                        notifier.notify_text(
                            subject=(
                                f"[minions] Close left to you: {record.project} "
                                f"PR #{record.pr_number}"
                            ),
                            body=handoff_reason,
                        )
                out("waiting", handoff_reason, action=action, by=by)
                continue
            if action == "another_round":
                if effectful_live and scoped_gh is not None:
                    with scoped_gh:
                        pinned_now = _still_at_pin(scoped_gh, record)
                    if not pinned_now:
                        deny_keep(
                            action,
                            "the pull request moved just before the repair round was "
                            "granted; nothing was reset and it is left for you",
                            by_role=by,
                        )
                        continue
                record.followup_attempts = 0
                record.review_round = 0
                record.escalated_question_id = None
                record.escalated_at_head = None
                close_episode(record)
                if by == "crew":
                    record.rounds_granted_by_crew += 1
                elif q.answer and normalize_pr_action(q.answer) is None:
                    # The owner's own words go into the repair's plan.
                    record.owner_feedback = q.answer
                github = (
                    scoped_gh
                    if scoped_gh is not None or effectful_live
                    else (open_github(manifest) if manifest is not None else None)
                )
                if github is not None:
                    with suppress(Exception), github:
                        github.comment_on_pull_request(
                            number=record.pr_number,
                            body=(
                                "🔁 **Another repair round**\n\n"
                                "Decided on the escalation: the repair counters are reset "
                                "and the crew picks this pull request up again."
                            ),
                        )
            elif action == "merge":
                # D-A3: clear the escalation with another_round's clearing
                # set, minus the reset — no followup_attempts / review_round
                # zeroing, no rounds_granted_by_crew increment (above, the
                # crew-round cap does not guard merges either). Then route:
                # the PR re-enters the ordinary crew-merge path, whose
                # entry is a fresh exact-head review, so it is queued for
                # review again. This branch makes no GitHub merge, approval
                # or ready-marking call — the merge path's gates and the
                # two-write protocol do that, or refuse and record why.
                #
                # PR-A3 (hold provenance): routing lifts ONLY the
                # escalation-owned owner-merge hold — the one whose
                # provenance marker names this escalation. An independent
                # hold (uncertain merge outcome, conflict resolution, a
                # permit refusal — those setters clear the marker) and its
                # reason survive untouched, and so does a repair lease:
                # no field distinguishes an escalation-owned lease from
                # another holder's live one, so routing clears none.
                record.escalated_question_id = None
                record.escalated_at_head = None
                close_episode(record)
                if (
                    record.owner_must_merge_escalation_id == str(qid)
                    and not record.owner_must_merge_independent
                ):
                    record.owner_must_merge = False
                    record.merge_blocked_reason = None
                    record.owner_must_merge_escalation_id = None
                record.review_status = "not_started"
                github = (
                    scoped_gh
                    if scoped_gh is not None or effectful_live
                    else (open_github(manifest) if manifest is not None else None)
                )
                if github is not None:
                    with suppress(Exception), github:
                        github.comment_on_pull_request(
                            number=record.pr_number,
                            body=(
                                "🔀 **Merge ruling applied**\n\n"
                                "Decided on the escalation: this pull request re-enters "
                                "the crew merge path — exact-head review, CI and the "
                                "merge gates decide whether it merges."
                            ),
                        )
            # PR-A3b: the immutable receipt is written BEFORE the
            # record is persisted with its escalation fields cleared —
            # a merge ruling's result is "routed" (it made no merge
            # itself); any other carried-out action is "applied".
            write_receipt(action, "routed" if action == "merge" else "applied")
            record.ruling_applied_question_id = str(qid)
            record.ruling_applied_action = action
            record.ruling_applied_at = now
            engineer_runs_store.update(record)
            out("applied", f"{action} ({by})", action=action, by=by)
        except Exception as e:  # noqa: BLE001 - one PR never stops the sweep
            logger.warning("ruling for %s failed: %s", record.pr_url, e)
            out("error", f"{type(e).__name__}: {e}"[:300])
    return outcomes


__all__ = [
    "CREW_ROUNDS_PER_PR",
    "PR_ACTIONS",
    "PrAction",
    "RulingOutcome",
    "apply_pr_rulings",
    "normalize_pr_action",
    "parse_owner_answer",
    "parse_pr_action",
    "ruling_of",
]
