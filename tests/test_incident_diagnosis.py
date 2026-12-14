"""On-call diagnosis (self-healing-ops D5): evidence, caps, retries, and a
public comment that never names a customer."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from minions.incidents.diagnosis import (
    MAX_PROMPT_CHARS,
    Candidate,
    Deps,
    build_messages,
    code_root,
    compose_public_comment,
    diagnose_next,
    find_code,
    literal_fragments,
    parse_reply,
    worst_case_usd,
)
from minions.incidents.diagnosis_store import DiagnosisRecord, InMemoryDiagnosisStore
from minions.incidents.issue import marker, publish
from minions.incidents.models import Impact, Incident
from minions.incidents.store import InMemoryIncidentStore
from minions.models.roles import Role, resolve_model_id

NOW = datetime(2026, 12, 10, 21, 0, tzinfo=UTC)
TENANT = "0d1e5a7c-3b2f-4c8e-9a61-5f2d7b9e4c10"
KNOWN = [
    "demo-site",
    "acme-labs/demo-site",
    "https://acme-labs.github.io/demo-site/",
    "owner@acme-labs.dev",
]
RAW = f"project 'demo-site' not found in tenant manifests (tenant {TENANT})"
MODEL = resolve_model_id(Role.PRINCIPAL)
WORST = worst_case_usd(MODEL)

# #269: the merge that wrote production_url_seen_at as Postgres text.
CAUSE_PR = Candidate(
    number=268,
    title="Site Sentry: remember when the production URL was last seen",
    merged_at=datetime(2026, 12, 10, 2, 10, tzinfo=UTC),
    files=[
        (
            "src/minions/sentry/tenant.py",
            '+    cur.execute("UPDATE tenant_projects SET manifest = jsonb_set(manifest, '
            "'{deploy,production_url_seen_at}', to_jsonb(%s::text))\", (now,))",
        )
    ],
)
OTHER_PR = Candidate(
    number=267,
    title="Docs: beta access README",
    merged_at=datetime(2026, 12, 9, 22, 0, tzinfo=UTC),
    files=[("README.md", "+Turn off Vercel Authentication")],
)


def _incident(severity: str = "high", *, first_seen: datetime | None = None) -> Incident:
    first = first_seen or datetime(2026, 12, 10, 4, 36, tzinfo=UTC)
    inc = Incident(
        signature="01fd74ff97e6",
        summary="project <name> not found in tenant manifests",
        severity=severity,  # type: ignore[arg-type]
        first_seen=first,
        last_seen=first + timedelta(hours=14),
    )
    inc.impacts.append(
        Impact(TENANT, "demo-site", "scrum", ["j1", "j2", "j3"], RAW, first, inc.last_seen)
    )
    return inc


def _reply(**over: object) -> str:
    body: dict[str, object] = {
        "suspected_pr": 268,
        "cause": "PR 268 stores production_url_seen_at as Postgres text; DeployConfig in "
        "src/minions/models/manifest.py rejects it, so the whole tenant manifest fails to load.",
        "fix": "Parse the text timestamp in a before-validator and write it with to_jsonb(::timestamptz).",
        "test": "tests/test_manifest.py: a row with production_url_seen_at as text round-trips.",
        "needs_human": False,
        "reason": "",
    }
    body.update(over)
    return "Here is my diagnosis:\n```json\n" + json.dumps(body) + "\n```"


class Recorder:
    def __init__(self, reply: str | Exception = "") -> None:
        self.reply = reply or _reply()
        self.prompts: list[list[dict[str, str]]] = []
        self.emails: list[tuple[str, str]] = []

    def call(self, messages: list[dict[str, str]], incident_id: str) -> str:
        self.prompts.append(messages)
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply

    def notify(self, subject: str, body: str) -> None:
        self.emails.append((subject, body))

    def deps(self) -> Deps:
        return Deps(
            call=self.call,
            model=MODEL,
            candidates=lambda _i: [CAUSE_PR, OTHER_PR],
            code_root=code_root(),
        )


def _run(
    rec: Recorder,
    store: InMemoryDiagnosisStore,
    incidents: list[Incident],
    now: datetime = NOW,
    **caps: float,
) -> DiagnosisRecord | None:
    return diagnose_next(
        incidents=incidents, store=store, deps=rec.deps(), now=now, notify=rec.notify, **caps
    )


# --- evidence ---------------------------------------------------------------


def test_the_error_text_is_found_where_the_code_raises_it() -> None:
    assert literal_fragments("project <name> not found in tenant manifests") == [
        "not found in tenant manifests"
    ]
    hits = find_code(literal_fragments("project <name> not found in tenant manifests"), code_root())
    assert [h.path for h in hits] == ["src/minions/scheduled/worker.py"]
    assert "not found in tenant manifests" in hits[0].snippet


def test_269_evidence_holds_the_merge_that_writes_production_url_seen_at() -> None:
    inc = _incident()
    hits = find_code(literal_fragments(inc.summary), code_root())
    user = build_messages(inc, [CAUSE_PR, OTHER_PR], hits)[1]["content"]
    assert "PR #268" in user and "production_url_seen_at" in user
    assert "src/minions/scheduled/worker.py" in user
    # The model sees the error's shape, never the customer's identifiers: the
    # call may land on a fallback provider's free tier.
    assert "not found in tenant manifests" in user
    assert "demo-site" not in user and TENANT not in user


def test_the_prompt_is_bounded() -> None:
    huge = Candidate(1, "big", NOW, [(f"f{i}.py", "x" * 50_000) for i in range(20)])
    messages = build_messages(_incident(), [huge] * 10, [])
    assert len(messages[1]["content"]) <= MAX_PROMPT_CHARS


def test_reply_parsing_keeps_only_listed_prs() -> None:
    assert parse_reply(_reply(), [CAUSE_PR])["suspected_pr"] == 268
    assert parse_reply(_reply(suspected_pr="#268"), [CAUSE_PR])["suspected_pr"] == 268
    assert parse_reply(_reply(suspected_pr=999), [CAUSE_PR])["suspected_pr"] is None
    assert parse_reply(_reply(suspected_pr=None), [CAUSE_PR])["suspected_pr"] is None
    with pytest.raises(ValueError, match="no JSON"):
        parse_reply("I think it's the database.", [CAUSE_PR])


# --- running ----------------------------------------------------------------


def test_diagnoses_the_269_incident_and_emails_the_operator() -> None:
    rec, store, inc = Recorder(), InMemoryDiagnosisStore(), _incident()
    out = _run(rec, store, [inc])
    assert out is not None and out.state == "done" and out.attempts == 1
    assert out.result["suspected_pr"] == 268
    assert out.cost_usd == pytest.approx(WORST)
    subject, body = rec.emails[0]
    assert subject.startswith("[minions] Incident diagnosed")
    assert "Suspected change: #268" in body
    # A second pass has nothing to do: done is final.
    assert _run(rec, store, [inc], NOW + timedelta(hours=2)) is None
    assert len(rec.prompts) == 1


def test_most_severe_incident_goes_first_and_resolved_ones_never() -> None:
    rec, store = Recorder(), InMemoryDiagnosisStore()
    high, critical, resolved = _incident("high"), _incident("critical"), _incident("critical")
    resolved.status = "resolved"
    out = _run(rec, store, [high, resolved, critical])
    assert out is not None and out.incident_id == str(critical.id)
    assert store.get(str(resolved.id)) is None


def test_model_saying_needs_human_is_recorded() -> None:
    rec, store = (
        Recorder(_reply(needs_human=True, reason="Two merges touch this path.")),
        InMemoryDiagnosisStore(),
    )
    out = _run(rec, store, [_incident()])
    assert out is not None and out.state == "needs_human"
    assert "Needs a human: Two merges touch this path." in rec.emails[0][1]


def test_failure_is_refunded_and_retried_then_given_up() -> None:
    rec, store, inc = (
        Recorder(RuntimeError("all LLM providers exhausted")),
        InMemoryDiagnosisStore(),
        _incident(),
    )
    out = _run(rec, store, [inc])
    assert out is not None and out.state == "failed" and out.cost_usd == 0.0
    assert rec.emails == []  # not yet: it will retry
    assert _run(rec, store, [inc], NOW + timedelta(minutes=10)) is None  # too soon
    _run(rec, store, [inc], NOW + timedelta(minutes=31))
    last = _run(rec, store, [inc], NOW + timedelta(minutes=62))
    assert last is not None and last.attempts == 3
    assert len(rec.emails) == 1 and "failed 3 times" in rec.emails[0][1]
    assert _run(rec, store, [inc], NOW + timedelta(hours=5)) is None
    assert len(rec.prompts) == 3


def test_incident_cap_stops_spend_and_asks_for_a_human() -> None:
    rec, store, inc = Recorder(RuntimeError("boom")), InMemoryDiagnosisStore(), _incident()
    store.finish(
        DiagnosisRecord(str(inc.id), "failed", NOW - timedelta(hours=1), attempts=1, cost_usd=1.95)
    )
    out = _run(rec, store, [inc], per_incident_cap=2.0)
    assert out is None and rec.prompts == []
    saved = store.get(str(inc.id))
    assert saved is not None and saved.state == "needs_human" and saved.result["budget"]
    assert "per-incident cap" in rec.emails[0][1]


def test_daily_cap_waits_without_spending() -> None:
    rec, store = Recorder(), InMemoryDiagnosisStore()
    store.finish(DiagnosisRecord("other", "done", NOW - timedelta(hours=3), cost_usd=9.95))
    assert _run(rec, store, [_incident()], daily_cap=10.0) is None
    assert rec.prompts == [] and rec.emails == []
    # A day later the spend has rolled off.
    assert _run(rec, store, [_incident()], NOW + timedelta(hours=22), daily_cap=10.0) is not None


# --- the public comment -----------------------------------------------------


def _done(result: dict[str, object], state: str = "done") -> DiagnosisRecord:
    return DiagnosisRecord("x", state, NOW, attempts=1, result=result)  # type: ignore[arg-type]


def _assert_clean(text: str) -> None:
    for ident in [*KNOWN, TENANT, "acme-labs"]:
        assert ident.lower() not in text.lower(), ident


def test_public_comment_names_the_pr_and_redacts_known_identifiers() -> None:
    inc = _incident()
    result = parse_reply(
        _reply(
            cause="The demo-site manifest at https://acme-labs.github.io/demo-site/ failed to load."
        ),
        [CAUSE_PR],
    )
    text = compose_public_comment(_done(result), inc, KNOWN)
    assert "**Suspected change:** #268" in text
    assert "**Cause:** The <name> manifest at <name> failed to load." in text
    assert "tests/test_manifest.py" in text
    _assert_clean(text)


def test_a_field_the_gate_cannot_vouch_for_hides_the_whole_diagnosis() -> None:
    inc = _incident()
    result = parse_reply(_reply(fix="Ask @someone-unknown to rotate the key."), [CAUSE_PR])
    assert compose_public_comment(_done(result), inc, KNOWN) == (
        f"Diagnosis ready in incident `{inc.id}`.\n"
    )


def test_budget_comment_says_needs_a_human() -> None:
    inc = _incident()
    text = compose_public_comment(_done({"budget": True}, "needs_human"), inc, KNOWN)
    assert text.startswith("**Needs a human.**")


# --- posting ----------------------------------------------------------------


class Tracker:
    def __init__(self) -> None:
        self.issues: dict[int, dict[str, object]] = {}
        self.comments: list[tuple[int, str]] = []

    def find_incident_issue(self, incident_id: str) -> int | None:
        return None

    def create_issue(self, *, title: str, body: str, labels: list[str]) -> int:
        n = len(self.issues) + 1
        self.issues[n] = {"body": body, "labels": labels, "state": "open"}
        return n

    def fixing_prs(self, issues: list[int], since: datetime) -> dict[int, object]:
        return {}

    def comment(self, number: int, body: str) -> None:
        self.comments.append((number, body))

    def update(self, number: int, *, state: str, labels: list[str]) -> None:
        self.issues[number].update(state=state, labels=labels)


def test_diagnosis_is_posted_once_after_the_issue_exists() -> None:
    rec, diag, incs, tracker = (
        Recorder(),
        InMemoryDiagnosisStore(),
        InMemoryIncidentStore(),
        Tracker(),
    )
    inc = _incident()
    _run(rec, diag, [inc])
    # No issue yet (e.g. the token can't file one): nothing posted, nothing lost.
    report = publish([], tracker, NOW, KNOWN, incs.save, diagnoses=diag)
    assert report.diagnosed == [] and len(diag.unposted()) == 1
    publish([inc], tracker, NOW, KNOWN, incs.save, diagnoses=diag)
    assert marker(inc.id) in str(tracker.issues[1]["body"])
    assert [n for n, _ in tracker.comments] == [1]
    assert "**Suspected change:** #268" in tracker.comments[0][1]
    publish([inc], tracker, NOW + timedelta(hours=2), KNOWN, incs.save, diagnoses=diag)
    assert len(tracker.comments) == 1
    _assert_clean("\n".join(c for _, c in tracker.comments))


def test_needs_human_label_is_added_and_kept() -> None:
    rec, diag, incs, tracker = (
        Recorder(_reply(needs_human=True, reason="Not enough evidence.")),
        InMemoryDiagnosisStore(),
        InMemoryIncidentStore(),
        Tracker(),
    )
    inc = _incident()
    _run(rec, diag, [inc])
    publish([inc], tracker, NOW, KNOWN, incs.save, diagnoses=diag)
    assert "needs-human" in tracker.issues[1]["labels"]  # type: ignore[operator]
    inc.severity = "critical"  # a later severity change relabels the issue
    publish([inc], tracker, NOW + timedelta(hours=2), KNOWN, incs.save, diagnoses=diag)
    labels = tracker.issues[1]["labels"]
    assert "severity:critical" in labels and "needs-human" in labels  # type: ignore[operator]


def test_migration_creates_the_diagnosis_table() -> None:
    from pathlib import Path

    sql = (
        Path(__file__).resolve().parents[1]
        / "src/minions/db/migrations/0035_incident_diagnoses.sql"
    ).read_text()
    assert "CREATE TABLE IF NOT EXISTS incident_diagnoses" in sql
    assert "REFERENCES incidents (id) ON DELETE CASCADE" in sql


def test_incident_id_is_a_uuid() -> None:
    assert isinstance(_incident().id, UUID)


def test_a_provider_outage_does_not_use_up_attempts() -> None:
    from minions.llm_failover import LLMProvidersExhaustedError

    rec, store, inc = (
        Recorder(LLMProvidersExhaustedError(["anthropic: credit balance is too low"])),
        InMemoryDiagnosisStore(),
        _incident(),
    )
    for k in range(5):
        _run(rec, store, [inc], NOW + timedelta(minutes=31 * k))
    saved = store.get(str(inc.id))
    assert saved is not None and saved.state == "failed" and saved.attempts == 0
    assert saved.cost_usd == 0.0 and rec.emails == []
    rec.reply = _reply()  # credit is back
    out = _run(rec, store, [inc], NOW + timedelta(hours=4))
    assert out is not None and out.state == "done" and out.attempts == 1
