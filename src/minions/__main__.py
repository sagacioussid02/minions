"""CLI entry point for ``minions``.

Top-level commands:
  check        — validate config/portfolio.yaml and all project manifests
  org          — print the resolved org topology with model tiers
  roster       — print the agent roster for a given project (or all)
  plan         — run the weekly planning crew for a project (defaults to dry-run)

Subgroups:
  decisions list / show / approve / reject — inspect and resolve Decision Records
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, cast

import typer
from rich import print as rprint
from rich.console import Console
from rich.table import Table

from minions import anthropic_check
from minions import secrets as secrets_module
from minions.agents.roster import (
    AUDIT,
    SHARED_EXECUTIVE,
    SHARED_SPECIALIST,
    build_project_agents,
    build_shared_agents,
)
from minions.approval.service import resolve, submit_for_approval
from minions.approval.store import DecisionStore
from minions.baseline.store_factory import make_baseline_store
from minions.config.portfolio import load_portfolio_config
from minions.crews.engineer import run_engineer_crew
from minions.crews.planning import run_planning_crew
from minions.direction.store_factory import make_direction_store
from minions.github.auth import get_github_token
from minions.github.client import GitHubClient, GitHubError
from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.models.manifest import Manifest, load_active_manifests
from minions.notify.base import Notifier
from minions.notify.console import ConsoleNotifier
from minions.notify.gmail import GmailNotifier
from minions.observability import (
    auth_check,
    init_langfuse,
)
from minions.observability import (
    has_credentials as langfuse_has_credentials,
)
from minions.observability import (
    host_url as langfuse_host_url,
)
from minions.runs.store_factory import make_run_store
from minions.secrets import SecretNotFound, get_anthropic_api_key
from minions.settings.store_factory import make_settings_store

app = typer.Typer(
    help="Minions — autonomous AI engineering organization.",
    no_args_is_help=True,
)
decisions_app = typer.Typer(
    help="Inspect and resolve Decision Records.",
    no_args_is_help=True,
)
secrets_app = typer.Typer(
    help="Diagnose secret resolution (env + AWS Secrets Manager).",
    no_args_is_help=True,
)
github_app = typer.Typer(
    help="GitHub diagnostics (read-only — never merges, never pushes to main).",
    no_args_is_help=True,
)
cron_app = typer.Typer(
    help="Manually trigger scheduled entrypoints (weekly planning, daily monitor, Friday digest).",
    no_args_is_help=True,
)
cost_app = typer.Typer(
    help="Inspect per-project LLM cost (read from data/local/cost_log.jsonl).",
    no_args_is_help=True,
)
kpis_app = typer.Typer(help="A project's technical KPIs.", no_args_is_help=True)
audit_app = typer.Typer(
    help="Inspect Audit & Challenge findings (Code/Process/Cost auditor + Devil's Advocate).",
    no_args_is_help=True,
)
db_app = typer.Typer(
    help="Postgres (Neon) backend management — migrations, status, JSON backfill.",
    no_args_is_help=True,
)
questions_app = typer.Typer(
    help="Inter-agent Question Records (escalation channel).",
    no_args_is_help=True,
)
dossier_app = typer.Typer(
    help="Inspect per-project PROJECT_DOSSIER.md state (latest draft + freshness).",
    no_args_is_help=True,
)
backlog_app = typer.Typer(
    help="Propose and create GitHub issues from a merged PROJECT_DOSSIER.md.",
    no_args_is_help=True,
)
transcripts_app = typer.Typer(
    help="Inspect per-run crew transcripts (what each agent said in a session).",
    no_args_is_help=True,
)
projects_app = typer.Typer(
    help="Manage project manifests (projects/*.yaml).",
    no_args_is_help=True,
)
app.add_typer(projects_app, name="projects")
app.add_typer(decisions_app, name="decisions")
app.add_typer(secrets_app, name="secrets")
app.add_typer(github_app, name="github")
app.add_typer(cron_app, name="cron")
app.add_typer(cost_app, name="cost")
app.add_typer(audit_app, name="audit")
app.add_typer(db_app, name="db")
app.add_typer(kpis_app, name="kpis")
app.add_typer(questions_app, name="questions")
app.add_typer(dossier_app, name="dossier")
app.add_typer(backlog_app, name="backlog")
app.add_typer(transcripts_app, name="transcripts")
war_room_app = typer.Typer(
    no_args_is_help=True,
    help="War Room mode: a time-boxed push on one outcome (#178).",
)
app.add_typer(war_room_app, name="war-room")
initiative_app = typer.Typer(
    no_args_is_help=True,
    help="Crew initiative: low-risk work the crew takes on by itself (#337).",
)
app.add_typer(initiative_app, name="initiative")
launch_app = typer.Typer(no_args_is_help=True, help="Launch cost and output reporting.")
app.add_typer(launch_app, name="launch")
settings_app = typer.Typer(
    no_args_is_help=True,
    help="Project settings: what the crew may do without the owner.",
)
app.add_typer(settings_app, name="settings")
direction_app = typer.Typer(
    no_args_is_help=True,
    help="Project direction: baselines, what changed, and the crew's direction.",
)
app.add_typer(direction_app, name="direction")
intelligence_app = typer.Typer(
    no_args_is_help=True,
    help="Company knowledge: refresh a project's knowledge baseline and show its receipts.",
)
app.add_typer(intelligence_app, name="intelligence")
resilience_app = typer.Typer(
    no_args_is_help=True,
    help="Team resilience (Stage 1, observe only): the project picture and its concerns.",
)
app.add_typer(resilience_app, name="resilience")
throughput_app = typer.Typer(
    no_args_is_help=True,
    help="Throughput and value: read-only stage measurement (#751 T-1).",
)
app.add_typer(throughput_app, name="throughput")


@throughput_app.command("stages")
def throughput_stages(
    tenant: Annotated[
        str | None, typer.Option("--tenant", help="Tenant id (required unless --all-tenants).")
    ] = None,
    project: Annotated[str | None, typer.Option("--project", help="One project.")] = None,
    days: Annotated[int, typer.Option("--days", help="Plans created in the last N days.")] = 14,
    all_tenants: Annotated[
        bool, typer.Option("--all-tenants", help="Operator-only read across tenants.")
    ] = False,
    as_json: Annotated[
        bool, typer.Option("--json", help="The whole report, with per-order chains, as JSON.")
    ] = False,
) -> None:
    """How long approved orders take to merge and release, from authoritative
    times only (one snapshot, read-only). Unknown, censored, not applicable
    and invalid are counted, never read as zero."""
    import json as _json

    from minions.throughput.load import read as read_stages
    from minions.throughput.stages import render, to_json

    if not tenant and not all_tenants:
        typer.echo("Pass --tenant <id>, or --all-tenants for the operator-only read.", err=True)
        raise typer.Exit(code=2)
    if tenant and all_tenants:
        typer.echo("Pass either --tenant or --all-tenants, not both.", err=True)
        raise typer.Exit(code=2)
    report = read_stages(tenant=tenant, project=project, days=days)
    if as_json:
        typer.echo(_json.dumps(to_json(report), default=str, indent=2))
        return
    for line in render(report):
        typer.echo(line)


def _intelligence_manifest(project: str, tenant: str | None) -> Any:
    if tenant:
        from minions.config.portfolio_per_tenant import load_tenant_manifests

        m = load_tenant_manifests().get(f"{tenant}:{project}")
    else:
        m = load_active_manifests(PROJECTS_DIR).get(project)
    if m is None:
        typer.echo(f"No project {project!r} in that workspace.")
        raise typer.Exit(1)
    return m


@intelligence_app.command("refresh")
def intelligence_refresh(
    project: str,
    tenant: str | None = typer.Option(None, help="Tenant uuid for a tenant project."),
    dry_run: bool = typer.Option(True, "--dry-run/--no-dry-run"),
) -> None:
    """Refresh one project's knowledge baseline (company-knowledge K-2).

    Dry run by default: it reads and reports what it would write, and writes
    nothing (no claim, no version, no receipt). Calls no model."""
    from minions.intelligence.live import refresh_project

    m = _intelligence_manifest(project, tenant)
    result = refresh_project(m, reason="manual", dry_run=dry_run)
    prefix = "dry run: " if dry_run else ""
    typer.echo(f"{prefix}{project}: {result.summary()}")


@intelligence_app.command("show")
def intelligence_show(
    project: str,
    tenant: str | None = typer.Option(None, help="Tenant uuid for a tenant project."),
    limit: int = typer.Option(10, help="How many recent refresh receipts to show."),
) -> None:
    """The project's current baseline and its recent refresh receipts."""
    from minions.db.connection import tenant_scope
    from minions.intelligence.cohort import enabled
    from minions.intelligence.live import resolve_ref
    from minions.intelligence.store_factory import make_intelligence_store

    m = _intelligence_manifest(project, tenant)
    ref, why = resolve_ref(m)
    if ref is None:
        typer.echo(f"{project}: identity unknown ({why}); nothing to show")
        return
    on, off_why = enabled(ref.tenant_id, ref.project_id)
    typer.echo(f"{project}: {'enabled' if on else 'not enabled (' + off_why + ')'}")
    with tenant_scope(ref.tenant_id):
        st: Any = make_intelligence_store()
        cur = st.current(ref.tenant_id, ref.project_id, ref.generation)
        typer.echo(
            f"current baseline: v{cur.version} ({cur.baseline_id})"
            if cur
            else "no current baseline"
        )
        if not hasattr(st, "refresh_receipts"):
            return
        try:
            rows = st.refresh_receipts(ref.tenant_id, ref.project_id, ref.generation)
        except Exception as e:  # noqa: BLE001 - e.g. the receipts table is not applied yet
            typer.echo(f"refresh receipts could not be read ({type(e).__name__})")
            return
        for r in rows[-limit:]:
            sha = (r.observed_sha or "")[:12] or "-"
            code = f" {r.reason_code}" if r.reason_code else ""
            typer.echo(f"  {r.started_at:%Y-%m-%d %H:%M} {r.reason}: {r.outcome}{code} sha {sha}")


@app.callback()
def _startup(ctx: typer.Context) -> None:
    """Startup assertion (One Source of Truth PR 1 observe; PR 4 enforce).

    Every CLI entry point — every ``cron`` subcommand, the worker, the
    tenant commands the workflows invoke — verifies this process's writer
    identity (fleet, deployment commit, database + branch) and logs it
    before doing any work. The observe half never raises and never
    refuses. The enforce half (PR 4) is dark unless the deployment sets
    ``MINIONS_ENFORCE_SOURCE_OF_TRUTH=1`` — the flip the cutover gate
    authorizes — and then an unverified identity refuses startup:
    visible unavailability instead of an unverified writer.
    """
    from minions.db.enforcement import (
        StartupRefusedError,
        emit_enforcement_alert,
        enforce_startup_identity,
    )
    from minions.db.identity import observe_startup_identity, writer_stamp

    entry = f"cli:{ctx.invoked_subcommand or 'root'}"
    try:
        observe_startup_identity(entry)
        enforce_startup_identity(entry)
    except StartupRefusedError as e:
        rprint(f"[red]Refusing to start: {e}[/red]")
        raise typer.Exit(code=1) from e
    except Exception as e:  # noqa: BLE001 — a failed startup still leaves a receipt
        # PR 5 task 10: a startup that fails emits its receipt out-of-band
        # via the PR 4 alert channel (stderr + webhook, never Postgres —
        # the database may be exactly what's broken), then still fails.
        stamp = writer_stamp()
        emit_enforcement_alert(
            "startup_failed",
            entry=entry,
            fleet=stamp.fleet,
            commit=stamp.commit[:12],
            db=stamp.db_label,
            error=f"{type(e).__name__}: {e}"[:300],
        )
        raise


@direction_app.command("draft")
def direction_draft(
    project: str = typer.Option(..., "--project", "-p"),
    tenant: str | None = typer.Option(
        None, "--tenant", help="Tenant id; omit for the founder workspace."
    ),
    dry_run: bool = typer.Option(True, "--dry-run/--no-dry-run"),
) -> None:
    """Hold the direction meeting for one project: the PO, CTO and Engineering
    Manager draft a 10-sprint direction and ask the owner up to 5 questions.
    Dry run: no model call, nothing written."""
    from contextlib import nullcontext
    from datetime import UTC, datetime

    from minions.baseline.store_factory import make_baseline_store
    from minions.db.connection import tenant_scope
    from minions.direction.session import run_direction_draft
    from minions.direction.store_factory import make_direction_store
    from minions.direction.wiring import gather_inputs, seat_call, transcript_recorder
    from minions.dossiers.store_factory import make_dossier_store
    from minions.onboarding import build_profile
    from minions.progress.store_factory import make_summary_store
    from minions.questions.store_factory import make_question_store
    from minions.settings.store_factory import make_settings_store
    from minions.transcripts.store_factory import make_transcript_store

    tid = tenant or (os.environ.get("MINIONS_FOUNDER_TENANT_ID") or "").strip()
    if not tid:
        typer.echo("No tenant: pass --tenant, or set MINIONS_FOUNDER_TENANT_ID.")
        raise typer.Exit(1)
    if tenant:
        from minions.config.portfolio_per_tenant import load_tenant_manifests

        m = load_tenant_manifests().get(f"{tenant}:{project}")
    else:
        m = load_active_manifests(PROJECTS_DIR).get(project)
    if m is None:
        typer.echo(f"No project {project!r} in that workspace.")
        raise typer.Exit(1)
    with tenant_scope(tenant) if tenant else nullcontext():
        profile = None
        if not dry_run:
            try:
                profile = build_profile(m, github_client=_open_github_client(m, required=False))
            except Exception as e:  # noqa: BLE001 - the meeting is told the profile is missing
                typer.echo(
                    f"Repo profile unavailable ({type(e).__name__}); claims about the repo are off."
                )
        directions = make_direction_store()
        inputs = gather_inputs(
            tenant_id=tid,
            manifest=m,
            profile=profile,
            decisions=_store().list_all(),
            baselines=make_baseline_store(),
            summaries=make_summary_store(),
            directions=directions,
            settings=make_settings_store(),
            dossiers=make_dossier_store(DOSSIER_DRAFTS_PATH),
        )
        questions = make_question_store(QUESTIONS_PATH)
        out = run_direction_draft(
            run_store=make_run_store(),
            tenant_id=tid,
            inputs=inputs,
            call=None if dry_run else seat_call(tenant_id=tid, project=m.name),
            directions=directions,
            save_question=questions.save,
            record_turns=transcript_recorder(tid, make_transcript_store(CREW_TRANSCRIPTS_PATH)),
            now=datetime.now(tz=UTC),
            dry_run=dry_run,
        )
    typer.echo(f"{m.name}: {out}")


@direction_app.command("backfill-baselines")
def direction_backfill_baselines(
    project: str | None = typer.Option(None, "--project", "-p"),
    dry_run: bool = typer.Option(True, "--dry-run/--no-dry-run"),
) -> None:
    """Rebuild a baseline for projects that predate baselines, from the repo
    as it stood before their first sprint proposal. Read-only on GitHub."""
    from datetime import datetime

    from minions.baseline.backfill import backfill_baselines
    from minions.db.connection import has_database_url, tenant_scope

    manifests: dict[str, Manifest] = dict(load_active_manifests(PROJECTS_DIR))
    if has_database_url():
        from minions.config.portfolio_per_tenant import load_tenant_manifests

        manifests.update(load_tenant_manifests())
    if project:
        manifests = {k: m for k, m in manifests.items() if m.name == project}

    def _first_proposal_at(m: Manifest) -> datetime | None:
        def _read() -> datetime | None:
            times = [
                d.created_at
                for d in _store().list_all()
                if d.project == m.name and d.sprint_number is not None
            ]
            return min(times) if times else None

        if m.tenant_id:
            with tenant_scope(m.tenant_id):
                return _read()
        return _read()

    def _open(m: Manifest) -> GitHubClient | None:
        return _open_github_client(m, required=False)

    results = backfill_baselines(
        manifests,
        make_baseline_store(),
        open_github=_open,
        first_proposal_at=_first_proposal_at,
        dry_run=dry_run,
    )
    for key, what in results:
        typer.echo(f"{key}: {what}")
    if dry_run:
        typer.echo("Dry run: nothing written. Re-run with --no-dry-run to write.")


@launch_app.command("report")
def launch_report(
    project: str | None = typer.Option(None, "--project", "-p"),
    tenant: Annotated[
        list[str] | None, typer.Option("--tenant", help="Tenant id; repeat for a cohort.")
    ] = None,
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Spend, PRs, cost per PR and retries per project. Read-only."""
    import dataclasses
    import json

    from minions.launch.load import load_report_inputs
    from minions.launch.report import build_report, render_text

    reports = build_report(**load_report_inputs(tenant or None, project))
    if as_json:
        typer.echo(json.dumps([dataclasses.asdict(r) for r in reports], indent=2, default=str))
    else:
        typer.echo(render_text(reports))


@launch_app.command("cap")
def launch_cap() -> None:
    """The operator's daily cap and today's cohort total. Read-only."""
    from minions.launch.operator_cap import status

    s = status(use_cache=False)
    typer.echo(s.line())
    if s.error:
        typer.echo(f"could not read the day's total ({s.error})")


console = Console()


REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = REPO_ROOT / "config" / "portfolio.yaml"
PROJECTS_DIR = REPO_ROOT / "projects"
DECISION_STORE_PATH = REPO_ROOT / "data" / "local" / "decisions.json"
CREW_TRANSCRIPTS_PATH = REPO_ROOT / "data" / "local" / "crew_transcripts.json"
DEPLOYMENTS_PATH = REPO_ROOT / "data" / "local" / "deployments.json"
DOSSIER_DRAFTS_PATH = REPO_ROOT / "data" / "local" / "dossier_drafts.json"
DOTENV_PATH = REPO_ROOT / ".env"


def _parse_dotenv() -> dict[str, str]:
    """Parse REPO_ROOT/.env into a dict (no env mutation). Empty if file missing."""
    out: dict[str, str] = {}
    if not DOTENV_PATH.exists():
        return out
    for raw_line in DOTENV_PATH.read_text().splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if (value.startswith('"') and value.endswith('"')) or (
            value.startswith("'") and value.endswith("'")
        ):
            value = value[1:-1]
        out[key] = value
    return out


def _load_dotenv() -> None:
    """Load REPO_ROOT/.env into os.environ — orchestrator-only convenience.

    Agents NEVER read .env (filesystem deny-list). By default existing env
    vars take precedence (12-factor pattern: shell/CI wins over the dev
    fallback). Set ``MINIONS_DOTENV_OVERRIDE=1`` to flip — useful when you
    have a stale shell var hiding a fresh .env value.
    """
    parsed = _parse_dotenv()
    override = os.environ.get("MINIONS_DOTENV_OVERRIDE", "").lower() in {"1", "true", "yes"}
    for key, value in parsed.items():
        if override or key not in os.environ:
            os.environ[key] = value


_load_dotenv()
init_langfuse()  # no-op if LANGFUSE_PUBLIC_KEY/SECRET_KEY not set

# Cost tracking uses Postgres when configured, otherwise a local JSONL file.
from minions.cost import _use_postgres, init_cost_tracking  # noqa: E402

COST_LOG_PATH = None if _use_postgres() else REPO_ROOT / "data" / "local" / "cost_log.jsonl"
BUDGET_NOTIFICATIONS_PATH = REPO_ROOT / "data" / "local" / "budget_notifications.json"
ACTIVITY_LOG_PATH = REPO_ROOT / "data" / "local" / "activity.jsonl"
ENGINEER_RUNS_PATH = REPO_ROOT / "data" / "local" / "engineer_runs.json"
AUDIT_FINDINGS_PATH = REPO_ROOT / "data" / "local" / "audit_findings.json"
QUESTIONS_PATH = REPO_ROOT / "data" / "local" / "questions.json"
AGILE_PATH = REPO_ROOT / "data" / "local" / "agile.json"
INTERVIEWS_PATH = REPO_ROOT / "data" / "local" / "interviews.json"
SPRINTS_PATH = REPO_ROOT / "data" / "local" / "sprints.json"
CLONE_HEALTH_PATH = REPO_ROOT / "data" / "local" / "clone_health.json"
SITE_INCIDENTS_PATH = REPO_ROOT / "data" / "local" / "site_incidents.json"
TASKS_PATH = REPO_ROOT / "data" / "local" / "tasks.json"
AGENT_MEMORY_PATH = REPO_ROOT / "data" / "local" / "agent_memory.json"
AGENT_LEARNING_PATH = REPO_ROOT / "data" / "local" / "agent_learning.json"
init_cost_tracking(log_path=COST_LOG_PATH)

from minions.activity import set_log_path as _set_activity_log_path  # noqa: E402

_set_activity_log_path(ACTIVITY_LOG_PATH, force_jsonl=False)


if TYPE_CHECKING:
    import datetime as _dt

    from minions.approval.store_factory import DecisionStoreLike
    from minions.incidents.issue import IssueTracker
    from minions.initiative.run import InitiativeReport
    from minions.scheduled.execute_approved import ExecuteApprovedReport


def _store() -> DecisionStoreLike:
    from minions.approval.store_factory import make_decision_store

    return make_decision_store(DECISION_STORE_PATH)


def _site_incident_deps(*, decision_tenant_id: str | None, send: Any) -> Any:
    """Wire the site-incident lifecycle (#532) to the live stores.

    ``decision_tenant_id`` is the tenant stamped on the filed Decision
    (None for founder projects); ``send`` is the owner's email channel
    for the caller's context (tenant mail in the worker, the operator
    notifier in the founder cron — for founder projects they are the
    same person).
    """
    from minions.activity import append as append_activity
    from minions.sentry.incident_store_factory import make_site_incident_store
    from minions.sentry.incidents import IncidentDeps
    from minions.tasks.store_factory import make_task_store

    return IncidentDeps(
        store=make_site_incident_store(SITE_INCIDENTS_PATH),
        decision_store=_store(),
        task_store=make_task_store(TASKS_PATH),
        send=send,
        record=append_activity,
        decision_tenant_id=decision_tenant_id,
    )


def _sprint_audit_store() -> object | None:
    """The sprint audit store for planning, or None when it can't be opened."""
    try:
        from minions.sprint_audit.store_factory import make_sprint_audit_store

        return make_sprint_audit_store()
    except Exception:  # noqa: BLE001
        return None


def _goal_deps(m: Any, tid: str, *, live: bool) -> Any:
    """Sprint goal settling for one project (ten-sprint-plan D5). Without
    ``live`` there is no model call: a dry run says what it would do."""
    from minions.crews.engineer_runs_store_factory import make_engineer_runs_store
    from minions.direction.store_factory import make_direction_store
    from minions.direction.wiring import seat_call
    from minions.dossiers.store_factory import make_dossier_store
    from minions.goals.wiring import goal_deps, transcript_recorder
    from minions.questions.store_factory import make_question_store
    from minions.settings.store_factory import make_settings_store
    from minions.transcripts.store_factory import make_transcript_store

    store = _store()
    return goal_deps(
        manifest=m,
        tenant_id=tid,
        decisions=store.list_all,
        settings=make_settings_store(),
        directions=make_direction_store(),
        dossiers=make_dossier_store(DOSSIER_DRAFTS_PATH),
        audits=_sprint_audit_store(),
        runs=make_engineer_runs_store(ENGINEER_RUNS_PATH),
        questions=make_question_store(QUESTIONS_PATH),
        call=seat_call(tenant_id=tid, project=m.name) if live else None,
        record_turns=transcript_recorder(tid, make_transcript_store(CREW_TRANSCRIPTS_PATH)),
    )


def _goal_settler(*, live: bool) -> Any:
    """What weekly planning calls for a sprint's settled goal (ten-sprint-plan
    D6). Not live: no model call, so an unanswered goal is not settled."""
    from datetime import UTC, datetime

    from minions.goals.settle import goal_for_planning

    def settle(m: Any, sprint: int) -> Any:
        tid = str(m.tenant_id or os.environ.get("MINIONS_FOUNDER_TENANT_ID") or "").strip()
        if not tid:
            return None
        return goal_for_planning(
            m.name, sprint, _goal_deps(m, tid, live=live),
            now=datetime.now(tz=UTC), dry_run=not live,
        )  # fmt: skip

    return settle


def _ensure_next_goals(keys: list[str]) -> None:
    """After a scrum: draft and ask the next sprint's goal where it is due.
    Never raises; a failure leaves the sprint to plan without a goal."""
    from datetime import UTC, datetime

    from minions.config.portfolio_per_tenant import load_tenant_manifests
    from minions.goals.settle import ensure_next_goal

    try:
        manifests = load_tenant_manifests()
    except Exception as e:  # noqa: BLE001
        rprint(f"[yellow]Sprint goals skipped:[/yellow] {type(e).__name__}: {e}")
        return
    for key in keys:
        m = manifests.get(key)
        if m is None or not m.tenant_id:
            continue
        try:
            out = ensure_next_goal(
                m.name, _goal_deps(m, str(m.tenant_id), live=True),
                now=datetime.now(tz=UTC), dry_run=False,
            )  # fmt: skip
            rprint(f"[dim]Sprint goal for {m.name}: {out}[/dim]")
        except Exception as e:  # noqa: BLE001 - the scrum job already succeeded
            rprint(f"[yellow]Sprint goal for {m.name} failed:[/yellow] {type(e).__name__}: {e}")


context_app = typer.Typer(
    help="The crew's shared context for a project (crew-context).", no_args_is_help=True
)
app.add_typer(context_app, name="context")


@context_app.command("show")
def context_show(
    project: str,
    tenant: str | None = typer.Option(None, "--tenant", help="Tenant id (tenant projects)."),
) -> None:
    """Print the context every crew agent reads for PROJECT. Reads only: no model call."""
    from minions.crew_context.build import context_for
    from minions.crew_context.model import render

    if tenant:
        from minions.config.portfolio_per_tenant import load_tenant_manifests

        m = load_tenant_manifests().get(f"{tenant}:{project}")
    else:
        m = load_active_manifests(PROJECTS_DIR).get(project)
    if m is None:
        typer.echo(f"No project {project!r} in that workspace.")
        raise typer.Exit(1)
    typer.echo(render(context_for(m)))


engineer_app = typer.Typer(
    help="What the engineer seats learn from their reviews (engineer-learning).",
    no_args_is_help=True,
)
app.add_typer(engineer_app, name="engineer")


@engineer_app.command("guidance")
def engineer_guidance(
    seat: str = typer.Argument(
        ..., help="The engineer seat, e.g. engineer@Demo or engineer@Demo#1"
    ),
) -> None:
    """The lines SEAT's prompt carries from its recent reviews. Reads only: no model call."""
    from minions.learning.reviews import (
        WINDOW,
        guidance_for,
        measured,
        reviewed_prs,
        seat_reviews,
    )
    from minions.learning.store_factory import make_agent_learning_store

    reviews = seat_reviews(seat, make_agent_learning_store(AGENT_LEARNING_PATH))
    prs = len(reviewed_prs(reviews))
    lines = guidance_for(reviews)
    typer.echo(f"{seat}: {prs} reviewed PR(s); guidance looks at the last {WINDOW}.")
    if not lines:
        typer.echo("No theme was raised on two or more of them, so the prompt adds nothing.")
    for g in lines:
        typer.echo(f"- {g.text()}")
    effects = measured(reviews)
    if effects:
        typer.echo("\nBefore and since each line first appeared:")
    for e in effects:
        typer.echo(
            f"- {e.theme}: raised on {e.before} of {e.before_prs} PR(s) before; "
            f"{e.since} of {e.since_prs} since"
        )


@direction_app.command("next-goal")
def direction_next_goal(
    project: str,
    tenant: str | None = typer.Option(None, "--tenant", help="Tenant id (tenant projects)."),
    dry_run: bool = typer.Option(True, "--dry-run/--no-dry-run"),
) -> None:
    """Draft the next sprint's goal and ask the owner (ten-sprint-plan D5).
    Dry run by default: no model call, no question."""
    from datetime import UTC, datetime

    from minions.goals.settle import ensure_next_goal

    tid = tenant or (os.environ.get("MINIONS_FOUNDER_TENANT_ID") or "").strip()
    if not tid:
        typer.echo("No tenant: pass --tenant, or set MINIONS_FOUNDER_TENANT_ID.")
        raise typer.Exit(1)
    if tenant:
        from minions.config.portfolio_per_tenant import load_tenant_manifests

        m = load_tenant_manifests().get(f"{tenant}:{project}")
    else:
        m = load_active_manifests(PROJECTS_DIR).get(project)
    if m is None:
        typer.echo(f"No project {project!r} in that workspace.")
        raise typer.Exit(1)
    out = ensure_next_goal(
        m.name, _goal_deps(m, tid, live=not dry_run), now=datetime.now(tz=UTC), dry_run=dry_run
    )
    typer.echo(f"{m.name}: {out}")


def _alert_operator(subject: str, body: str) -> None:
    """Machinery failures go to the platform operator, never a project owner
    (run-records D4). The operator is the portfolio owner the notifier mails."""
    _notifier().notify_text(subject=subject, body=body)


def _notifier() -> Notifier:
    """Pick the notifier from env. Default ConsoleNotifier; opt in to Gmail.

    Set ``MINIONS_NOTIFIER=gmail`` to send real emails. Requires
    ``MINIONS_SECRET_GMAIL_APP_PASSWORD`` (or AWS SM ``minions/gmail-app-password``).
    Owner address comes from ``portfolio.yaml.owner``.
    """
    chosen = os.environ.get("MINIONS_NOTIFIER", "console").lower()
    if chosen == "gmail":
        try:
            password = secrets_module.get_secret("gmail-app-password")
        except SecretNotFound as e:
            rprint(f"[red]MINIONS_NOTIFIER=gmail but no gmail-app-password secret:[/red] {e}")
            rprint("[dim]Falling back to ConsoleNotifier for this run.[/dim]")
            return ConsoleNotifier()
        from minions.notify.operator import OWNER_ENV, operator_email

        address = operator_email(CONFIG_PATH)
        if address is None:
            rprint(
                f"[red]MINIONS_NOTIFIER=gmail but the portfolio owner is a placeholder "
                f"and {OWNER_ENV} is not set.[/red]"
            )
            rprint("[dim]Falling back to ConsoleNotifier for this run.[/dim]")
            return ConsoleNotifier()
        return GmailNotifier(smtp_user=address, smtp_password=password)
    return ConsoleNotifier()


def _merge_ask_reason(detail: str | None) -> str | None:
    """A gate's detail as the reason the crew can't merge, in plain words."""
    if not detail:
        return None
    text = detail.strip().rstrip(".")
    if text.lower().startswith("merges: "):
        text = text[len("merges: ") :]
    return text[:1].lower() + text[1:]


def _send_to_tenant(tenant_id: object, subject: str, body: str) -> None:
    """Email a tenant's owner (Site Sentry, #262 D5).

    Same notifier as the sprint-proposal email, addressed to the tenant's own
    email from Clerk. Unlike the proposal email there is no fallback to the
    operator: a tenant's site details only go to that tenant, so a missing
    address raises and the caller records ``notification_failed``.
    """
    from minions.notify.clerk_users import get_tenant_email

    email = get_tenant_email(str(tenant_id))
    if not email:
        raise RuntimeError("no email address on file for this workspace's owner")
    notifier = _notifier()
    if isinstance(notifier, ConsoleNotifier):
        # Beta design rule 4: printing to a job log is not telling the owner.
        # Raising lets the caller retry and record notification_failed instead
        # of marking the owner told.
        raise RuntimeError("email is not configured (console notifier); nothing was delivered")
    if isinstance(notifier, GmailNotifier):
        notifier = GmailNotifier(
            smtp_user=notifier.smtp_user, smtp_password=notifier.smtp_password, recipient=email
        )
    notifier.notify_text(subject=subject, body=body)


def _resolve_project(name: str, manifests: dict[str, Manifest]) -> Manifest:
    if name in manifests:
        return manifests[name]
    # Case-insensitive fallback so `demo` matches `Demo`.
    for k, v in manifests.items():
        if k.lower() == name.lower():
            return v
    rprint(f"[red]unknown project '{name}'[/red] — known: {list(manifests)}")
    raise typer.Exit(1)


# =============================================================================
# Top-level commands
# =============================================================================


@app.command()
def check() -> None:
    """Validate config/portfolio.yaml and all active project manifests."""
    rprint(f"[bold]Loading portfolio config from[/bold] {CONFIG_PATH.relative_to(REPO_ROOT)}")
    portfolio = load_portfolio_config(CONFIG_PATH)
    rprint(
        f"  ✓ portfolio config valid (owner: {portfolio.owner}, "
        f"locked_in_at: {portfolio.locked_in_at})"
    )
    rprint(
        f"  ✓ delivery cadence: option {portfolio.delivery_cadence.option} "
        f"({portfolio.delivery_cadence.scope})"
    )
    rprint(
        f"  ✓ procurement: budget ${portfolio.procurement.monthly_budget_usd}/mo, "
        f"secret_storage={portfolio.procurement.secret_storage}, "
        f"delegated_card={portfolio.procurement.delegated_card.enabled}"
    )
    rprint(
        f"  ✓ audit team enabled: {portfolio.audit.enabled} "
        f"(write_access={portfolio.audit.write_access})"
    )

    rprint(f"\n[bold]Loading active manifests from[/bold] {PROJECTS_DIR.relative_to(REPO_ROOT)}")
    manifests = load_active_manifests(PROJECTS_DIR)
    if not manifests:
        rprint("  [yellow]no active manifests found[/yellow]")
        return

    total_monthly = 0.0
    for name, m in manifests.items():
        total_monthly += m.monthly_budget_usd
        rprint(
            f"  ✓ [bold]{name}[/bold] — "
            f"weekly ${m.weekly_budget_usd}, monthly ${m.monthly_budget_usd}, "
            f"cadence {m.cadence_profile}, share_weight {m.delivery_targets.share_weight}"
        )
        publish_label = "in-repo" if m.dossier.publish else "local-only"
        rprint(
            f"      [dim]dossier: publish={publish_label}, "
            f"max_new_issues/cycle={m.dossier.max_new_issues_per_cycle}[/dim]"
        )

    floor = portfolio.budget_envelope.monthly_total_floor_usd
    ceiling = portfolio.budget_envelope.monthly_total_ceiling_usd
    color = "green" if floor <= total_monthly <= ceiling else "yellow"
    rprint(
        f"\n[bold]Total monthly budget:[/bold] [{color}]${total_monthly:.2f}[/{color}] "
        f"(envelope: ${floor}–${ceiling})"
    )


@app.command()
def org() -> None:
    """Print the resolved org topology with model tiers (v0 frugal cadence)."""
    portfolio = load_portfolio_config(CONFIG_PATH)
    manifests = load_active_manifests(PROJECTS_DIR)

    table = Table(title="Minions Org Topology (v0 frugal)", show_lines=False)
    table.add_column("Layer", style="bold")
    table.add_column("Role", no_wrap=True)
    table.add_column("Name", style="green")
    table.add_column("Project")
    table.add_column("Tier", style="cyan")

    for agent in build_shared_agents(portfolio, SHARED_EXECUTIVE, "v0_frugal"):
        table.add_row(
            "Executive", agent.role.value, agent.display_name or "—", "—", agent.tier.value
        )
    for agent in build_shared_agents(portfolio, SHARED_SPECIALIST, "v0_frugal"):
        table.add_row(
            "Specialist", agent.role.value, agent.display_name or "—", "—", agent.tier.value
        )
    for agent in build_shared_agents(portfolio, AUDIT, "v0_frugal"):
        table.add_row("Audit", agent.role.value, agent.display_name or "—", "—", agent.tier.value)
    for project_name, manifest in manifests.items():
        # One row per (role, tier) so a 5-engineer project isn't five near-identical lines.
        grouped: dict[tuple[str, str], list[str]] = {}
        for agent in build_project_agents(manifest, manifest.cadence_profile):
            grouped.setdefault((agent.role.value, agent.tier.value), []).append(
                agent.display_name or "—"
            )
        for (role, tier), names in grouped.items():
            table.add_row("Project", role, ", ".join(names), project_name, tier)
    console.print(table)


@projects_app.command("add")
def projects_add(
    repo: str = typer.Argument(..., help="GitHub repo as owner/name."),
    name: str | None = typer.Option(None, "--name", help="Project name (default: repo name)."),
    owner: str = typer.Option("you@example.com", "--owner", help="Owner email for approvals."),
    path: str | None = typer.Option(None, "--path", help="Local checkout path (optional)."),
    branch: str = typer.Option("main", "--branch", help="Default branch."),
    budget: float = typer.Option(4.0, "--budget", help="Monthly budget in USD."),
) -> None:
    """Scaffold projects/<name>.yaml for one of your repos."""
    from minions.onboarding.scaffold import build_manifest_dict, write_manifest

    try:
        data = build_manifest_dict(
            repo,
            name=name,
            owner=owner,
            path=path,
            default_branch=branch,
            monthly_budget_usd=budget,
        )
        target = write_manifest(PROJECTS_DIR, data)
    except ValueError as e:
        rprint(f"[red]{e}[/red]")
        raise typer.Exit(1) from e
    except FileExistsError as e:
        rprint(f"[red]{e} already exists — edit it directly or pick another --name.[/red]")
        raise typer.Exit(1) from e
    rprint(f"[green]Created[/green] {target}")
    rprint(
        f"Next: [bold]minions check[/bold], then [bold]minions plan {data['name']}[/bold] "
        "(dry-run) or add [bold]--no-dry-run[/bold] for real planning."
    )


@app.command()
def roster(
    project: str | None = typer.Argument(None, help="Project name; omit for all."),
) -> None:
    """Print the per-project agent roster (after manifest overrides + display names)."""
    manifests = load_active_manifests(PROJECTS_DIR)
    if project:
        manifests = {project: _resolve_project(project, manifests)}
    for name, manifest in manifests.items():
        unnamed = sum(
            1
            for a in build_project_agents(manifest, manifest.cadence_profile)
            if not a.display_name
        )
        rprint(
            f"\n[bold]{name}[/bold] (${manifest.monthly_budget_usd}/mo) "
            + (
                f"[dim]({unnamed} unnamed seats — edit projects/{name.lower()}.yaml `agents:` to personalize)[/dim]"
                if unnamed
                else "[green](all named)[/green]"
            )
        )
        for agent in build_project_agents(manifest, manifest.cadence_profile):
            seat_suffix = f"#{agent.seat_index}" if agent.seat_index > 0 else ""
            display = agent.display_name or "[dim]<unnamed>[/dim]"
            rprint(
                f"  - {agent.role.value:24s}{seat_suffix:3s}  {display:28s} → {agent.tier.value}"
            )


@app.command()
def implement(
    decision_id: str = typer.Argument(..., help="Approved Decision id (prefix OK)."),
    dry_run: bool = typer.Option(
        True,
        "--dry-run/--no-dry-run",
        help="Dry run skips LLM calls and does NOT mutate the repo. Use --no-dry-run to actually open a PR.",
    ),
) -> None:
    """Run the engineer crew against an approved Decision — opens a draft PR."""
    decision = _find_by_prefix(decision_id)
    if decision is None:
        raise typer.Exit(1)
    if decision.status is not DecisionStatus.APPROVED:
        rprint(
            f"[red]Decision is {decision.status.value}; engineer crew only runs on APPROVED decisions.[/red]"
        )
        raise typer.Exit(1)

    manifests = load_active_manifests(PROJECTS_DIR)
    manifest = _resolve_project(decision.project, manifests)
    if manifest.source.kind != "github":
        rprint(
            f"[red]Project {decision.project} is not GitHub-hosted "
            f"(source.kind={manifest.source.kind}); engineer crew supports GitHub only in v0.[/red]"
        )
        raise typer.Exit(1)
    if not manifest.source.repo:
        rprint(f"[red]Project {decision.project} has no source.repo set.[/red]")
        raise typer.Exit(1)

    api_key: str | None = None
    if not dry_run:
        try:
            api_key = get_anthropic_api_key()
        except SecretNotFound as e:
            rprint(f"[red]Missing Anthropic API key:[/red] {e}")
            raise typer.Exit(1) from e
        ok, message = anthropic_check.auth_check(api_key)
        if not ok:
            rprint(f"[red]Anthropic preflight failed:[/red] {message}")
            rprint("[dim]Run `minions anthropic` to retry the auth check on its own.[/dim]")
            raise typer.Exit(1)
    try:
        token = get_github_token()
    except SecretNotFound as e:
        rprint(f"[red]Missing GitHub token:[/red] {e}")
        raise typer.Exit(1) from e

    rprint(f"\n[bold]Engineer crew working on[/bold] [cyan]{decision.summary}[/cyan]")
    rprint(f"  Decision: {decision.id}")
    rprint(f"  Project:  {manifest.name} → {manifest.source.repo}")
    rprint(
        f"  Mode:     {'[yellow]DRY RUN[/yellow]' if dry_run else '[red bold]LIVE[/red bold] (will open a real PR)'}\n"
    )

    from minions.budget import BudgetBreachError

    try:
        with GitHubClient(token=token, repo=manifest.source.repo) as github_client:
            result = run_engineer_crew(
                decision,
                manifest,
                github=github_client,
                dry_run=dry_run,
                api_key=api_key,
                cost_log_path=COST_LOG_PATH,
            )
    except BudgetBreachError as e:
        rprint(f"\n[red bold]Budget breach — refusing engineer run.[/red bold]\n{e}")
        rprint(
            "[dim]Raise the cap in projects/<name>.yaml monthly_budget_usd, or wait "
            "for next month, or run --dry-run to inspect what would happen.[/dim]"
        )
        raise typer.Exit(2) from e

    # Persist the run so the dashboard's sprint board can show real PR state.
    if not dry_run:
        try:
            from minions.crews.engineer_runs_store_factory import make_engineer_runs_store

            make_engineer_runs_store(ENGINEER_RUNS_PATH).save(
                result,
                project=manifest.name,
                tenant_id=manifest.tenant_id,
                repo=manifest.source.repo,
            )
        except Exception as e:  # noqa: BLE001 — persistence failure must not crash CLI
            rprint(f"[yellow]warning: failed to persist engineer run: {e}[/yellow]")

    if result.skipped:
        rprint(f"[yellow]Skipped:[/yellow] {result.skip_reason}")
        if result.files_rejected:
            rprint(f"  rejected paths: {result.files_rejected}")
        return

    if result.dry_run:
        rprint(f"[dim]{result.pr_url}[/dim]")
        rprint(f"  branch: [bold]{result.branch_name}[/bold]")
        rprint(f"  files (would commit): {len(result.files_changed)}")
        for f in result.files_changed:
            rprint(f"    + {f}")
        if result.files_rejected:
            rprint(f"  files (rejected by safety filter): {result.files_rejected}")
        return

    rprint(f"[green]✓ PR opened:[/green] {result.pr_url}")
    rprint(f"  branch: {result.branch_name}")
    rprint(f"  files changed: {len(result.files_changed)}")
    for f in result.files_changed:
        rprint(f"    + {f}")
    if result.files_rejected:
        rprint(f"  [yellow]rejected by safety filter:[/yellow] {result.files_rejected}")
    if result.review_comment:
        rprint(f"\n[bold]TTL review (posted on PR):[/bold]\n{result.review_comment[:600]}")

    # Mark Decision as executed and persist the PR URL.
    store = _store()
    persisted = store.get(decision.id)
    if persisted is not None:
        persisted.pr_url = result.pr_url
        persisted.status = DecisionStatus.EXECUTED
        store.save(persisted)


@app.command()
def profile(
    project: str = typer.Argument(..., help="Project name (case-insensitive)."),
    json_out: bool = typer.Option(
        False,
        "--json",
        help="Emit the profile as JSON instead of the planning-context Markdown.",
    ),
    fetch_issues: bool = typer.Option(
        False,
        "--issues/--no-issues",
        help="Fetch open issues via the GitHub client (kind=github only).",
    ),
) -> None:
    """Profile a managed project — read-only signals fed to the planning crew."""
    from minions.onboarding import build_profile

    manifests = load_active_manifests(PROJECTS_DIR)
    manifest = _resolve_project(project, manifests)

    gh: GitHubClient | None = None
    if fetch_issues and manifest.source.kind == "github":
        gh = _open_github_client(manifest)

    prof = build_profile(manifest, github_client=gh)

    if json_out:
        rprint(prof.model_dump_json(indent=2))
    else:
        rprint(prof.to_planning_context())


@app.command()
def plan(
    project: str = typer.Argument(..., help="Project name (case-insensitive)."),
    dry_run: bool = typer.Option(
        True,
        "--dry-run/--no-dry-run",
        help="Dry run skips LLM calls (default). Use --no-dry-run to invoke real Claude.",
    ),
    grounded: bool = typer.Option(
        True,
        "--grounded/--ungrounded",
        help="Build a ProjectProfile and pass it to the planning crew so proposals "
        "are grounded in real repo signals (default on).",
    ),
) -> None:
    """Run the weekly planning crew for a project. Produces a Decision Record awaiting approval."""
    from minions.onboarding import build_profile

    manifests = load_active_manifests(PROJECTS_DIR)
    manifest = _resolve_project(project, manifests)

    rprint(
        f"\n[bold]Planning sprint for[/bold] [cyan]{manifest.name}[/cyan] "
        f"(cadence={manifest.cadence_profile}, ${manifest.monthly_budget_usd}/mo)"
    )

    api_key: str | None = None
    if not dry_run:
        try:
            api_key = get_anthropic_api_key()
        except SecretNotFound as e:
            rprint(f"[red]Missing API key:[/red] {e}")
            raise typer.Exit(1) from e
        ok, message = anthropic_check.auth_check(api_key)
        if not ok:
            rprint(f"[red]Anthropic preflight failed:[/red] {message}")
            rprint("[dim]Run `minions anthropic` to retry the auth check on its own.[/dim]")
            raise typer.Exit(1)

    profile = None
    if grounded:
        from minions.dossiers.store_factory import make_dossier_store

        gh = (
            _open_github_client(manifest, required=False)
            if manifest.source.kind == "github"
            else None
        )
        try:
            profile = build_profile(
                manifest,
                github_client=gh,
                dossier_store=make_dossier_store(DOSSIER_DRAFTS_PATH),
            )
            rprint(
                f"[dim]Grounded with profile: {len(profile.languages)} langs, "
                f"{len(profile.package_files)} pkg files, "
                f"{profile.todo_count} TODOs, "
                f"{len(profile.open_issues)} open issues, "
                f"tasks.md remaining={profile.tasks_md.remaining if profile.tasks_md else 'n/a'}, "
                f"dossier={profile.dossier_freshness}[/dim]"
            )
        except Exception as e:  # noqa: BLE001
            rprint(f"[yellow]Profile build failed, continuing ungrounded:[/yellow] {e}")
            profile = None

    from minions.crews.planning import PlanningRefusedStaleError

    try:
        from minions.scheduled.weekly_planning import direction_in_use
        from minions.war_room.priority import live_room_for

        decision = run_planning_crew(
            manifest,
            dry_run=dry_run,
            api_key=api_key,
            profile=profile,
            war_room=live_room_for(manifest.name, manifest.tenant_id),
            direction=direction_in_use(make_direction_store(), manifest),
        )
    except PlanningRefusedStaleError as refused:
        rprint(
            f"\n[yellow]Planning refused — dossier is very_stale.[/yellow]\n"
            f"Filed auto-approved discovery decision [bold]{refused.queued.id}[/bold].\n"
            f"Run `minions discover {manifest.name} --no-dry-run --force` or wait for "
            "the weekly discovery sweep."
        )
        submit_for_approval(refused.queued, store=_store(), notifier=_notifier())
        raise typer.Exit(0) from refused

    # §9.3 — risk≥medium decisions get a Devil's Advocate counter-argument
    # before they hit the operator's inbox. Skipped silently for dry-run / low-risk.
    from minions.config.portfolio import load_portfolio_config
    from minions.crews.devils_advocate import attach_critique, should_critique

    if should_critique(decision) and api_key is not None:
        portfolio = load_portfolio_config(CONFIG_PATH)
        try:
            attach_critique(decision, api_key=api_key, portfolio=portfolio)
            if decision.critique is not None:
                rprint(
                    f"[dim]Devil's Advocate attached "
                    f"({len(decision.critique.failure_modes)} failure modes flagged)[/dim]"
                )
        except Exception as e:  # noqa: BLE001 — never block approval flow on critique failure
            rprint(f"[yellow]Devil's Advocate failed (non-blocking): {e}[/yellow]")

    submit_for_approval(decision, store=_store(), notifier=_notifier())
    rprint(
        f"\n[green]Decision created and submitted for approval.[/green] "
        f"ID: [bold]{decision.id}[/bold]"
    )


@app.command()
def discover(
    project: str = typer.Argument(..., help="Project name (case-insensitive)."),
    dry_run: bool = typer.Option(
        True,
        "--dry-run/--no-dry-run",
        help="Dry run collects RepoReadings + freshness but skips LLM calls and "
        "writes nothing. Use --no-dry-run to invoke the discoverer crew.",
    ),
    force: bool = typer.Option(
        False,
        "--force",
        help="Ignore the freshness gate and re-run discovery even if the latest "
        "merged dossier is still 'ok'.",
    ),
) -> None:
    """Run the discoverer crew for a project. Produces a DossierDraft (drafted)."""
    from minions.dossiers.store_factory import make_dossier_store
    from minions.scheduled import run_discovery_sweep

    manifests = load_active_manifests(PROJECTS_DIR)
    manifest = _resolve_project(project, manifests)

    rprint(
        f"\n[bold]Discovering dossier for[/bold] [cyan]{manifest.name}[/cyan] "
        f"(monthly cap ${manifest.monthly_budget_usd}/mo, "
        f"force={force}, dry_run={dry_run})"
    )

    api_key: str | None = None
    if not dry_run:
        try:
            api_key = get_anthropic_api_key()
        except SecretNotFound as e:
            rprint(f"[red]Missing API key:[/red] {e}")
            raise typer.Exit(1) from e
        ok, message = anthropic_check.auth_check(api_key)
        if not ok:
            rprint(f"[red]Anthropic preflight failed:[/red] {message}")
            raise typer.Exit(1)

    store = make_dossier_store(DOSSIER_DRAFTS_PATH)
    report = run_discovery_sweep(
        projects_dir=PROJECTS_DIR,
        dossier_store=store,
        api_key=api_key,
        dry_run=dry_run,
        force=force,
        cost_log_path=COST_LOG_PATH,
        projects=[manifest.name],
        decision_store=_store(),
        notifier=_notifier(),
    )
    for o in report.outcomes:
        if o.status == "submitted":
            rprint(
                f"  [green]✓[/green] {o.project} — draft {(o.draft_id or '')[:8]} "
                f"at {(o.commit_sha or '')[:8]} (freshness was {o.freshness})"
            )
        elif (
            o.status == "skipped_fresh"
            or o.status == "skipped_target_missing"
            or o.status == "throttled"
        ):
            rprint(f"  [yellow]⊘[/yellow] {o.project} — {o.reason}")
        elif o.status == "verifier_failed":
            rprint(f"  [red]✗[/red] {o.project} — verifier rejected: {o.reason}")
        else:
            rprint(f"  [red]✗[/red] {o.project} — {o.reason}")


@dossier_app.command("show")
def dossier_show(
    project: str = typer.Argument(..., help="Project name (case-insensitive)."),
    full: bool = typer.Option(False, "--full", help="Print the full dossier markdown body."),
) -> None:
    """Print the dossier the crew works from, with freshness label."""
    from minions.dossiers.accepted import accepted_dossier
    from minions.dossiers.freshness import compute_freshness
    from minions.dossiers.store_factory import make_dossier_store

    manifests = load_active_manifests(PROJECTS_DIR)
    manifest = _resolve_project(project, manifests)
    store = make_dossier_store(DOSSIER_DRAFTS_PATH)

    latest = accepted_dossier(store, manifest.name)
    if latest is None:
        # Fall back to the most recent draft of any status so the operator sees
        # *something* during the period between first discovery and first merge.
        rows = store.list_for_project(manifest.name, limit=1)
        latest = rows[0] if rows else None

    if latest is None:
        rprint(
            f"[yellow]No dossier on file for {manifest.name}.[/yellow] "
            f"Run `minions discover {manifest.name} --no-dry-run` to create one."
        )
        return

    freshness = compute_freshness(
        latest if latest.status.value == "merged" else None,
        overrides=manifest.dossier.freshness_overrides,
    )
    rprint(
        f"\n[bold]{manifest.name}[/bold] dossier "
        f"({latest.status.value}, commit {latest.commit_sha[:8]}, "
        f"crew {latest.crew_version})"
    )
    rprint(
        f"  freshness: [cyan]{freshness.label}[/cyan] "
        f"(age {freshness.age_days}d) — {freshness.reason}"
    )
    if latest.verifier_log:
        rprint(f"  verifier: {latest.verifier_log.splitlines()[0]}")
    if latest.pr_url:
        rprint(f"  pr: {latest.pr_url}")
    if full:
        rprint("\n---\n")
        rprint(latest.markdown)


@dossier_app.command("sync")
def dossier_sync() -> None:
    """Reconcile dossier draft status against Decision + EngineerRun state."""
    from minions.crews.engineer_runs_store_factory import make_engineer_runs_store
    from minions.dossiers.store_factory import make_dossier_store
    from minions.dossiers.sync import sync_dossier_drafts
    from minions.learning.store_factory import make_agent_learning_store

    drafts = make_dossier_store(DOSSIER_DRAFTS_PATH)
    runs = make_engineer_runs_store(ENGINEER_RUNS_PATH)
    learning = make_agent_learning_store(AGENT_LEARNING_PATH)
    report = sync_dossier_drafts(
        dossier_store=drafts,
        decision_store=_store(),
        engineer_runs_store=runs,
        learning_store=learning,
    )
    # PR 5 task 1: reconcile dossier PRs against GitHub itself (external
    # close/reopen/404), the half PR 2 reserved. Best effort — a GitHub
    # outage leaves the local projection standing.
    try:
        from minions.dossiers.sync import SyncReport, sync_dossier_prs_with_github
        from minions.models.manifest import load_active_manifests

        founder_manifests = {
            m.name: m for m in load_active_manifests(PROJECTS_DIR).values() if m.tenant_id is None
        }
        gh_report = sync_dossier_prs_with_github(
            dossier_store=drafts,
            manifests=founder_manifests,
            open_github_client=lambda m: _open_github_client(m, required=False),
        )
        report = SyncReport(transitions=[*report.transitions, *gh_report.transitions])
    except Exception as e:  # noqa: BLE001 — GitHub reconciliation never sinks the sync
        rprint(f"[yellow]dossier GitHub reconciliation skipped: {e}[/yellow]")
    rprint(
        f"\n[bold]Dossier sync[/bold] — "
        f"merged {report.merged}, rejected {report.rejected}, "
        f"superseded {report.superseded}, total transitions {len(report.transitions)}"
    )
    for t in report.transitions:
        rprint(
            f"  [cyan]{t.project}[/cyan] {t.draft_id[:8]}: "
            f"{t.from_status.value} → {t.to_status.value} ({t.reason})"
        )


@dossier_app.command("freshness")
def dossier_freshness() -> None:
    """Table: per-project dossier age + commit drift + freshness label."""
    from minions.dossiers.freshness import compute_freshness
    from minions.dossiers.store_factory import make_dossier_store

    store = make_dossier_store(DOSSIER_DRAFTS_PATH)
    manifests = load_active_manifests(PROJECTS_DIR)

    table = Table(title="Dossier freshness", show_lines=False)
    table.add_column("Project", style="bold")
    table.add_column("Status")
    table.add_column("Commit")
    table.add_column("Age (d)")
    table.add_column("Freshness")
    table.add_column("Reason")

    for name, manifest in manifests.items():
        latest = store.latest_merged(name)
        report = compute_freshness(latest, overrides=manifest.dossier.freshness_overrides)
        if latest is None:
            table.add_row(name, "—", "—", "—", report.label, report.reason)
        else:
            table.add_row(
                name,
                latest.status.value,
                latest.commit_sha[:8],
                str(report.age_days),
                report.label,
                report.reason,
            )
    console.print(table)


def _analysis_deps(
    *,
    api_key: str | None,
    cache_dir: Path,
    token: str | None = None,
    jobs: Any = None,
    open_pr: bool = False,
) -> Any:
    """Real dependencies for a dossier analysis (dossier-at-onboarding D1, D3)."""
    from minions.budget import evaluate as evaluate_budget
    from minions.crews.discoverer import RepoReadings, collect_repo_readings, run_discoverer
    from minions.dossiers.analysis import AnalysisDeps, owner_answers_for, with_agreements
    from minions.dossiers.store_factory import make_dossier_store
    from minions.working_tree import resolve_working_tree

    store = make_dossier_store(DOSSIER_DRAFTS_PATH)

    def collect(m: Manifest, root: Path) -> RepoReadings:
        return with_agreements(
            collect_repo_readings(m, root),
            m,
            gh=_open_github_client(m, required=False),
            owner_answers=owner_answers_for(store.list_for_project(m.name)),
        )

    def over_budget(m: Manifest) -> str | None:
        b = evaluate_budget(m, cost_log_path=COST_LOG_PATH)
        if b.state != "breach":
            return None
        return (
            f"over the monthly budget ({b.fraction:.0%} of ${b.monthly_cap_usd:.2f}); "
            "the analysis was not run"
        )

    def open_and_ask_pr(m: Manifest, draft: Any) -> Any:
        from minions.dossiers.pr import open_and_ask

        gh = _open_github_client(m, required=True)
        assert gh is not None
        with gh:
            updated, _ = open_and_ask(draft, m, gh=gh, store=_store(), notifier=_notifier())
        return updated

    return AnalysisDeps(
        open_pr=open_and_ask_pr if open_pr else None,
        resolve_tree=lambda m: resolve_working_tree(m, cache_dir=cache_dir, token=token),
        collect_readings=collect,
        discover=lambda m, r: run_discoverer(m, api_key=api_key, dry_run=False, readings=r),
        save_draft=store.save,
        over_budget=over_budget,
        jobs=jobs,
    )


@dossier_app.command("analyze")
def dossier_analyze(
    project: str = typer.Argument(..., help="Project name from projects/."),
    dry_run: bool = typer.Option(
        True, "--dry-run/--no-dry-run", help="Dry run (default) reads the repo; no model call."
    ),
) -> None:
    """Analyse one project's repo and store its dossier draft (dossier-at-onboarding D1).

    The worker runs this as the ``dossier_analysis`` job for tenant projects;
    here it runs once, for a project in ``projects/``, and queues nothing.
    """
    from uuid import UUID

    from minions.dossiers.analysis import run_dossier_analysis

    manifests = load_active_manifests(PROJECTS_DIR)
    m = manifests.get(project)
    if m is None:
        rprint(f"[red]No active project named {project!r}.[/red]")
        raise typer.Exit(1)
    api_key = None if dry_run else get_anthropic_api_key()
    outcome = run_dossier_analysis(
        m,
        tenant_id=UUID(int=0),
        project=project,
        deps=_analysis_deps(api_key=api_key, cache_dir=REPO_ROOT / "data" / "repos"),
        final_attempt=True,
        dry_run=dry_run,
    )
    console.print(outcome.line())
    if outcome.status not in ("drafted", "dry_run"):
        raise typer.Exit(1)


@backlog_app.command("propose")
def backlog_propose(
    project: str = typer.Argument(..., help="Project name (case-insensitive)."),
    dry_run: bool = typer.Option(
        True,
        "--dry-run/--no-dry-run",
        help="Dry run skips LLM calls and never files a Decision Record.",
    ),
) -> None:
    """Run the backlog proposer crew against a project's latest merged dossier.

    Files a `backlog_proposal` Decision Record for the operator to approve;
    creation lands via `minions backlog create <decision-id>` after approval.
    """
    from minions.crews.backlog_proposer import run_backlog_proposer
    from minions.dossiers.backlog import file_backlog_after_merge
    from minions.dossiers.store_factory import make_dossier_store

    manifests = load_active_manifests(PROJECTS_DIR)
    manifest = _resolve_project(project, manifests)

    drafts = make_dossier_store(DOSSIER_DRAFTS_PATH)
    latest = drafts.latest_merged(manifest.name)
    if latest is None:
        rprint(
            f"[red]No merged dossier for {manifest.name}.[/red] "
            f"Run `minions discover {manifest.name} --no-dry-run` first."
        )
        raise typer.Exit(1)

    api_key: str | None = None
    if not dry_run:
        try:
            api_key = get_anthropic_api_key()
        except SecretNotFound as e:
            rprint(f"[red]Missing API key:[/red] {e}")
            raise typer.Exit(1) from e

    raw = run_backlog_proposer(manifest, latest, api_key=api_key, dry_run=dry_run)
    if raw is None:
        rprint(
            f"[yellow]Dry-run: skipped LLM. Re-run with --no-dry-run to "
            f"actually propose backlog issues for {manifest.name}.[/yellow]"
        )
        return

    rprint(
        f"[dim]Proposer returned {len(raw.candidates)} raw candidates; "
        f"applying dedupe + cap...[/dim]"
    )

    github = _open_github_client(manifest)
    decision = file_backlog_after_merge(
        raw=raw,
        manifest=manifest,
        dossier=latest,
        decision_store=_store(),
        notifier=_notifier(),
        github=github,
    )
    if decision is None:
        rprint(
            f"[yellow]Nothing left after dedupe + cap "
            f"({manifest.dossier.max_new_issues_per_cycle}/cycle) — no Decision filed.[/yellow]"
        )
        return
    rprint(
        f"[green]Backlog Decision filed:[/green] [bold]{decision.id}[/bold] "
        f"(approve via `minions decisions approve {str(decision.id)[:8]}`, "
        f"then `minions backlog create {str(decision.id)[:8]}`)."
    )


@backlog_app.command("create")
def backlog_create(
    decision_id: str = typer.Argument(..., help="Approved backlog-proposal Decision id."),
    dry_run: bool = typer.Option(
        True,
        "--dry-run/--no-dry-run",
        help="Dry run skips GitHub mutations; prints what would be opened.",
    ),
) -> None:
    """Create one GitHub issue per surviving backlog candidate."""
    from minions.dossiers.backlog import (
        create_issues_for_decision,
        is_backlog_proposal_decision,
        proposal_from_decision,
    )
    from minions.models.decision import DecisionStatus

    decision = _find_by_prefix(decision_id)
    if decision is None:
        raise typer.Exit(1)
    if not is_backlog_proposal_decision(decision):
        rprint("[red]Decision is not a backlog proposal[/red] — wrong type or missing payload.")
        raise typer.Exit(1)
    if decision.status is not DecisionStatus.APPROVED:
        rprint(
            f"[red]Decision is {decision.status.value}; backlog worker only "
            f"runs on APPROVED decisions.[/red]"
        )
        raise typer.Exit(1)

    manifests = load_active_manifests(PROJECTS_DIR)
    manifest = _resolve_project(decision.project, manifests)

    if dry_run:
        proposal = proposal_from_decision(decision)
        if proposal is None:
            rprint("[red]Proposal payload could not be parsed.[/red]")
            raise typer.Exit(1)
        rprint(
            f"\n[bold]Dry run[/bold] — would file {len(proposal.candidates)} "
            f"issue(s) on [cyan]{manifest.source.repo}[/cyan]:"
        )
        for cand in proposal.candidates:
            rprint(f"  [{cand.label()}] {cand.title}")
        return

    github = _open_github_client(manifest)
    if github is None:
        rprint("[red]Failed to open GitHub client.[/red]")
        raise typer.Exit(1)
    with github:
        outcome = create_issues_for_decision(decision=decision, manifest=manifest, github=github)
    rprint(
        f"\n[bold]Backlog create[/bold] — "
        f"created {len(outcome.created)}, "
        f"dropped {len(outcome.dropped)}, capped {outcome.capped}"
    )
    for issued in outcome.created:
        rprint(f"  [green]✓[/green] #{issued.number} {issued.title} — {issued.html_url}")
    for cand, reason in outcome.dropped:
        rprint(f"  [yellow]⊘[/yellow] {cand.title} — {reason}")

    # Emit one CTO learning event so the executive layer's memory captures
    # the backlog-proposal round-trip. Best-effort — never blocks the worker.
    from contextlib import suppress

    from minions.dossiers.exec_events import record_backlog_proposed
    from minions.learning.store_factory import make_agent_learning_store

    proposal_payload = proposal_from_decision(decision)
    if proposal_payload is not None:
        with suppress(Exception):
            learning_store = make_agent_learning_store(AGENT_LEARNING_PATH)
            event = record_backlog_proposed(
                decision=decision,
                proposal=proposal_payload,
                learning_store=learning_store,
                created_count=len(outcome.created),
            )
            if event is not None:
                rprint(f"  [dim]cto/learning: {event.id}[/dim]")


@transcripts_app.command("show")
def transcripts_show(
    run_id: str = typer.Argument(..., help="run_id from activity feed / engineer run."),
) -> None:
    """Print the per-agent conversation for one crew run."""
    from minions.transcripts.store_factory import make_transcript_store

    store = make_transcript_store(CREW_TRANSCRIPTS_PATH)
    rows = store.list_by_run(run_id)
    if not rows:
        rprint(f"[yellow]No transcript rows for run_id={run_id!r}.[/yellow]")
        raise typer.Exit(0)

    head = rows[0]
    rprint(
        f"\n[bold]{head.crew} crew · {head.project}[/bold] "
        f"[dim]({len(rows)} message(s), run {run_id[:12]})[/dim]\n"
    )
    phase_color = {
        "pitch": "cyan",
        "rebuttal": "yellow",
        "synthesis": "green",
        "review": "magenta",
        "task_output": "white",
        "other": "dim",
    }
    for m in rows:
        color = phase_color.get(m.role_in_conversation, "white")
        name = m.agent_display_name or m.agent_role
        rprint(
            f"[{color}]#{m.sequence:>2} [{m.role_in_conversation}][/{color}] "
            f"[bold]{name}[/bold] [dim]({m.agent_role})[/dim]"
        )
        rprint(m.content)
        rprint("[dim]" + "─" * 60 + "[/dim]")


@transcripts_app.command("list")
def transcripts_list(
    project: str = typer.Argument(..., help="Project name (case-insensitive)."),
    limit: int = typer.Option(20, "--limit", "-n", help="Max recent runs to list."),
) -> None:
    """List recent crew runs for a project with their message counts."""
    from minions.transcripts.store_factory import make_transcript_store

    manifests = load_active_manifests(PROJECTS_DIR)
    manifest = _resolve_project(project, manifests)
    store = make_transcript_store(CREW_TRANSCRIPTS_PATH)
    rows = store.list_for_project(manifest.name, limit=200)
    if not rows:
        rprint(f"[yellow]No transcripts recorded yet for {manifest.name}.[/yellow]")
        return

    # Group by run_id (ordered by recency from the store).
    by_run: dict[str, list] = {}
    for m in rows:
        by_run.setdefault(m.run_id, []).append(m)

    table = Table(
        title=f"Recent crew runs · {manifest.name}",
        show_lines=False,
    )
    table.add_column("run", style="dim")
    table.add_column("crew")
    table.add_column("msgs")
    table.add_column("agents")
    table.add_column("started")
    table.add_column("first message")

    for run_id, msgs in list(by_run.items())[:limit]:
        msgs.sort(key=lambda m: m.sequence)
        first = msgs[0]
        agents = sorted({m.agent_display_name or m.agent_role for m in msgs})
        preview = first.content.replace("\n", " ")[:60]
        table.add_row(
            run_id[:10],
            first.crew,
            str(len(msgs)),
            ", ".join(agents)[:40],
            first.created_at.strftime("%m-%d %H:%M"),
            preview + ("…" if len(first.content) > 60 else ""),
        )
    console.print(table)


# =============================================================================
# decisions subcommands
# =============================================================================


@decisions_app.command("list")
def list_decisions(
    status: str = typer.Option("pending", help="pending|approved|rejected|all"),
) -> None:
    """List Decision Records by status."""
    store = _store()
    if status == "all":
        records = store.list_all()
    else:
        from minions.models.decision import DecisionStatus

        try:
            records = store.list_by_status(DecisionStatus(status))
        except ValueError as e:
            rprint(f"[red]invalid status '{status}'[/red]")
            raise typer.Exit(1) from e

    if not records:
        rprint(f"[dim]no decisions matching status={status}[/dim]")
        return

    table = Table(title=f"Decisions (status={status})")
    table.add_column("ID", style="cyan", no_wrap=True)
    table.add_column("Project")
    table.add_column("Type")
    table.add_column("Risk")
    table.add_column("Pri", no_wrap=True)
    table.add_column("Status", style="bold")
    table.add_column("Summary")
    for d in records:
        pri = d.priority + ("!" if d.expedited else "")
        table.add_row(
            str(d.id)[:8] + "…",
            d.project,
            d.type.value,
            d.risk,
            pri,
            d.status.value,
            d.summary[:60],
        )
    console.print(table)


@decisions_app.command("show")
def show_decision(decision_id: str = typer.Argument(...)) -> None:
    """Show full details of a Decision Record (id prefix is OK)."""
    decision = _find_by_prefix(decision_id)
    if decision is None:
        raise typer.Exit(1)
    rprint(f"[bold]ID:[/bold]        {decision.id}")
    rprint(f"[bold]Project:[/bold]   {decision.project}")
    rprint(f"[bold]Type:[/bold]      {decision.type.value}")
    rprint(f"[bold]Status:[/bold]    {decision.status.value}")
    rprint(f"[bold]Risk:[/bold]      {decision.risk}")
    pri_line = decision.priority + ("  [yellow]expedited[/yellow]" if decision.expedited else "")
    if decision.requested_by_role:
        pri_line += f"  requested_by={decision.requested_by_role}"
    rprint(f"[bold]Priority:[/bold]  {pri_line}")
    rprint(f"[bold]Proposer:[/bold]  {decision.proposer_agent_id} ({decision.proposer_role})")
    rprint(f"[bold]Created:[/bold]   {decision.created_at}")
    if decision.resolved_at is not None:
        rprint(
            f"[bold]Resolved:[/bold]  {decision.resolved_at} ({decision.resolved_reason or '—'})"
        )
    rprint(f"\n[bold]Rationale:[/bold]\n{decision.rationale}")
    rprint(f"\n[bold]Plan:[/bold]\n{decision.diff_or_plan or '(none)'}")


@decisions_app.command("approve")
def approve_decision(
    decision_id: str = typer.Argument(...),
    reason: str | None = typer.Option(None, "--reason", "-r"),
) -> None:
    """Approve a pending Decision Record (id prefix is OK)."""
    decision = _find_by_prefix(decision_id)
    if decision is None:
        raise typer.Exit(1)
    resolved = resolve(
        decision.id, store=_store(), notifier=_notifier(), action="approve", reason=reason
    )
    rprint(f"[green]✓ approved[/green] {resolved.id}")


@decisions_app.command("approve-all")
def approve_all_decisions(
    project: str | None = typer.Option(None, "--project", "-p", help="Limit to one project."),
    risk: str | None = typer.Option(
        None, "--risk", help="Limit to one risk level (low|medium|high)."
    ),
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip the confirmation prompt."),
    reason: str | None = typer.Option("operator: bulk approve", "--reason", "-r"),
) -> None:
    """Approve every PENDING Decision (filtered by --project / --risk)."""
    store = _store()
    pending = store.list_by_status(DecisionStatus.PENDING)
    if project is not None:
        pending = [d for d in pending if d.project == project]
    if risk is not None:
        pending = [d for d in pending if d.risk == risk]

    if not pending:
        rprint("[dim]No matching pending decisions.[/dim]")
        return

    rprint(f"[bold]{len(pending)} pending decision(s):[/bold]")
    for d in pending:
        rprint(f"  · {str(d.id)[:8]} — {d.project} — [{d.risk}] {d.title[:60]}")

    if not yes:
        confirm = typer.confirm(f"\nApprove all {len(pending)}?", default=False)
        if not confirm:
            rprint("[yellow]Aborted.[/yellow]")
            raise typer.Exit(1)

    notifier = _notifier()
    approved = 0
    for d in pending:
        try:
            resolve(d.id, store=store, notifier=notifier, action="approve", reason=reason)
            approved += 1
        except Exception as e:  # noqa: BLE001
            rprint(f"  [red]✗[/red] {str(d.id)[:8]} — {e}")
    rprint(f"\n[green]✓ approved {approved}/{len(pending)}[/green]")


@decisions_app.command("sweep")
def sweep_decisions(
    timeout_hours: float = typer.Option(72.0, "--ttl-hours"),
) -> None:
    """Auto-reject pending decisions older than --ttl-hours (default 72)."""
    from minions.approval.service import sweep_timeouts as _sweep

    timed_out = _sweep(store=_store(), notifier=_notifier(), ttl_hours=timeout_hours)
    if not timed_out:
        rprint(f"[green]No pending decisions older than {timeout_hours:g}h.[/green]")
        return
    rprint(f"[yellow]Auto-rejected {len(timed_out)} stale decision(s):[/yellow]")
    for d in timed_out:
        rprint(f"  [red]✗[/red] {str(d.id)[:8]} — {d.project} — {d.summary[:60]}")


@decisions_app.command("reject")
def reject_decision(
    decision_id: str = typer.Argument(...),
    reason: str | None = typer.Option(None, "--reason", "-r"),
) -> None:
    """Reject a pending Decision Record (id prefix is OK)."""
    from minions.tasks.store_factory import make_task_store

    decision = _find_by_prefix(decision_id)
    if decision is None:
        raise typer.Exit(1)
    resolved = resolve(
        decision.id,
        store=_store(),
        notifier=_notifier(),
        action="reject",
        reason=reason,
        task_store=make_task_store(TASKS_PATH),
    )
    rprint(f"[red]✗ rejected[/red] {resolved.id}")


@decisions_app.command("reject-dry-runs")
def reject_dry_runs(
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip the confirmation prompt."),
    reason: str | None = typer.Option(
        "operator: dry-run noise — no real plan to execute",
        "--reason",
        "-r",
    ),
) -> None:
    """Reject every APPROVED Decision whose summary contains ``[DRY RUN]``.

    These rows are seeded by ``minions plan --dry-run`` and are permanently
    filtered out by ``execute-approved`` (see ``_is_dry_run_decision``). Left
    APPROVED, they clog the operator's sprint board forever.
    """
    store = _store()
    approved = store.list_by_status(DecisionStatus.APPROVED)
    targets = [d for d in approved if "[DRY RUN]" in (d.summary or "")]

    if not targets:
        rprint("[green]No dry-run noise in APPROVED.[/green]")
        return

    rprint(f"[bold]{len(targets)} dry-run Decision(s) to reject:[/bold]")
    for d in targets:
        rprint(f"  · {str(d.id)[:8]} — {d.project} — {d.summary[:70]}")

    if not yes:
        confirm = typer.confirm(f"\nReject all {len(targets)}?", default=False)
        if not confirm:
            rprint("[yellow]Aborted.[/yellow]")
            raise typer.Exit(1)

    notifier = _notifier()
    rejected = 0
    for d in targets:
        try:
            resolve(d.id, store=store, notifier=notifier, action="reject", reason=reason)
            rejected += 1
        except Exception as e:  # noqa: BLE001
            rprint(f"  [red]✗[/red] {str(d.id)[:8]} — {e}")
    rprint(f"\n[red]✗ rejected {rejected}/{len(targets)}[/red]")


@decisions_app.command("priority")
def set_decision_priority(
    decision_id: str = typer.Argument(..., help="Decision id or prefix."),
    level: str = typer.Argument("p1", help="p1 | p2 | p3"),
    expedited: bool = typer.Option(
        True,
        "--expedited/--no-expedited",
        help="Mark as expedited to jump ahead of non-expedited work at the same priority.",
    ),
    by: str | None = typer.Option(
        None,
        "--by",
        help="Role requesting the bump (e.g. cto, ceo, operator).",
    ),
) -> None:
    """Stamp priority/expedited/requested-by on a Decision.

    Operator escape hatch for the case where the originating UI/agent path
    did not stamp the fields. ``execute-approved`` orders by these fields,
    so a p1-expedited Decision jumps ahead of older backlog on the next
    sweep (or immediately on a ``--only-expedited`` run).
    """
    if level not in {"p1", "p2", "p3"}:
        rprint(f"[red]invalid priority '{level}' — expected p1|p2|p3[/red]")
        raise typer.Exit(1)
    store = _store()
    decision = _find_by_prefix(decision_id)
    if decision is None:
        raise typer.Exit(1)
    decision.priority = level  # type: ignore[assignment]
    decision.expedited = expedited
    if by is not None:
        decision.requested_by_role = by
    store.save(decision)
    rprint(
        f"[green]✓[/green] {str(decision.id)[:8]} → priority={level} "
        f"expedited={expedited} requested_by={decision.requested_by_role or '—'}"
    )


@app.command("anthropic")
def anthropic_diag() -> None:
    """Verify Anthropic API key — cheap auth check, no token cost.

    Also detects shell-vs-.env conflicts (a common gotcha: edit .env, but a
    stale shell-exported var keeps winning).
    """
    try:
        api_key = get_anthropic_api_key()
    except SecretNotFound as e:
        rprint(f"[red]✗ no API key found:[/red] {e}")
        raise typer.Exit(1) from e

    # Detect shell vs .env mismatch — most common cause of "I just rotated
    # the key but it's still failing".
    dotenv_value = _parse_dotenv().get("ANTHROPIC_API_KEY")
    if dotenv_value and dotenv_value != api_key:
        rprint(
            "[yellow]⚠ shell and .env disagree on ANTHROPIC_API_KEY.[/yellow]\n"
            f"  shell : ...{api_key[-4:]} (length {len(api_key)})  ← currently used\n"
            f"  .env  : ...{dotenv_value[-4:]} (length {len(dotenv_value)})\n"
            "  Fix: [bold]unset ANTHROPIC_API_KEY[/bold] in this shell, "
            "or run with [bold]MINIONS_DOTENV_OVERRIDE=1[/bold] to flip precedence."
        )

    rprint(f"[bold]Resolved key:[/bold] {api_key[:10]}…{api_key[-4:]} (length {len(api_key)})")
    ok, message = anthropic_check.auth_check(api_key)
    if ok:
        rprint(f"[green]✓ {message}[/green]")
    else:
        rprint(f"[red]✗ {message}[/red]")
        raise typer.Exit(1)


@app.command("langfuse")
def langfuse_check() -> None:
    """Verify Langfuse observability — credentials, auth, host."""
    if not langfuse_has_credentials():
        rprint("[yellow]Langfuse disabled[/yellow]")
        rprint(
            "  [dim]Set LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY (in .env or shell). "
            "See README → 'Langfuse'.[/dim]"
        )
        return
    rprint(f"[bold]Host:[/bold] {langfuse_host_url()}")
    ok, message = auth_check()
    if ok:
        rprint(f"[green]✓ {message}[/green]")
        rprint(
            f"[dim]LiteLLM callbacks active — every CrewAI LLM call will trace to "
            f"{langfuse_host_url()}/traces[/dim]"
        )
    else:
        rprint(f"[red]✗ auth check failed:[/red] {message}")
        raise typer.Exit(1)


def _notify_test_tenant(tenant: str) -> None:
    """The tenant-owner path, with the address kept out of the output (Actions
    logs of a public repo are public)."""
    from uuid import UUID

    from minions.notify.clerk_users import get_tenant_email

    try:
        tenant_id = str(UUID(tenant))
    except ValueError:
        rprint("[red]--tenant must be a workspace id (a UUID).[/red]")
        raise typer.Exit(2) from None
    if not os.environ.get("CLERK_SECRET_KEY"):
        rprint(
            "[red]CLERK_SECRET_KEY is not set, so the owner's address cannot be looked up.[/red]"
        )
        raise typer.Exit(1)
    if not get_tenant_email(tenant_id):
        rprint("[red]No email address could be resolved for that workspace's owner.[/red]")
        raise typer.Exit(1)
    rprint("[bold]Owner address:[/bold] resolved")
    try:
        _send_to_tenant(
            tenant_id,
            "[minions] Test notification: please ignore",
            "This checks that the crew can reach you. If you can read it, notices about "
            "your project will arrive.",
        )
    except Exception as e:
        rprint(f"[red]Send failed:[/red] {type(e).__name__}: {e}")
        raise typer.Exit(1) from e
    rprint("[green]✓ Test notification sent to the workspace owner.[/green]")


@app.command("notify-test")
def notify_test(
    tenant: Annotated[
        str | None,
        typer.Option(
            "--tenant",
            help="Send through the tenant path instead: look the workspace owner's address "
            "up in Clerk and email it, as every owner notice does.",
        ),
    ] = None,
    founder: Annotated[
        bool,
        typer.Option(
            "--founder",
            help="Like --tenant, for the founder workspace named by MINIONS_FOUNDER_TENANT_ID, "
            "so no workspace id has to be typed or logged.",
        ),
    ] = False,
) -> None:
    """Send a test approval notification — verifies notifier setup end-to-end.

    Picks the notifier per ``MINIONS_NOTIFIER``. With Gmail, you should see a
    real email arrive at the operator address within seconds. With ``--tenant``
    it goes to that workspace's owner instead, which is the path Site Sentry,
    autonomy notices and the notifier proof use.
    """
    if founder:
        if tenant is not None:
            rprint("[red]Use --tenant or --founder, not both.[/red]")
            raise typer.Exit(2)
        tenant = os.environ.get("MINIONS_FOUNDER_TENANT_ID", "").strip()
        if not tenant:
            rprint("[red]MINIONS_FOUNDER_TENANT_ID is not set.[/red]")
            raise typer.Exit(1)
    if tenant is not None:
        _notify_test_tenant(tenant)
        return
    notifier = _notifier()
    test_decision = Decision(
        project="test",
        type=DecisionType.OTHER,
        summary="Notifier test — please ignore",
        rationale="Verifying that the configured notifier can deliver an approval request.",
        diff_or_plan="(no plan; this is a synthetic test message)",
        proposer_role="manager",
        proposer_agent_id="manager@test",
        proposer_display_name="Test Bot",
    )
    rprint(f"[bold]Notifier:[/bold] {notifier.__class__.__name__}")
    try:
        notifier.notify_approval_request(test_decision)
    except Exception as e:
        rprint(f"[red]Notifier failed:[/red] {type(e).__name__}: {e}")
        raise typer.Exit(1) from e
    rprint("[green]✓ Test notification dispatched.[/green]")


# =============================================================================
# secrets subcommands
# =============================================================================


@secrets_app.command("backends")
def secrets_backends() -> None:
    """List the active secret backends in resolution order."""
    labels = secrets_module.list_backends()
    rprint("[bold]Active backends (in order):[/bold]")
    for i, label in enumerate(labels, 1):
        rprint(f"  {i}. {label}")


@secrets_app.command("check")
def secrets_check(
    name: str = typer.Argument(..., help="Secret name (e.g. 'anthropic-api-key')"),
) -> None:
    """Try to retrieve a secret. Reports success without printing the value."""
    try:
        value = secrets_module.get_secret(name)
    except SecretNotFound as e:
        rprint(f"[red]✗ {name} not found[/red]\n   {e}")
        raise typer.Exit(1) from e
    masked = value[:4] + "…" + value[-2:] if len(value) > 8 else "***"
    rprint(f"[green]✓ {name} resolved[/green] (masked: {masked}, length: {len(value)})")


# =============================================================================
# github subcommands (read-only diagnostics)
# =============================================================================


def _open_github_client(manifest: Manifest, *, required: bool = True) -> GitHubClient | None:
    """Open a GitHub client for the manifest's repo.

    With ``required=False`` a missing/unusable token degrades to ``None`` (one
    yellow line) instead of exiting, so grounding-only callers can carry on
    ungrounded.
    """
    if manifest.source.kind != "github":
        rprint(
            f"[yellow]Project {manifest.name} is local-only "
            f"(source.kind={manifest.source.kind}); no GitHub repo to check.[/yellow]"
        )
        return None
    repo = (manifest.source.repo or "").strip()
    if not repo or repo.upper() == "TBD" or "/" not in repo:
        rprint(
            f"[yellow]Project {manifest.name} has source.kind=github but repo is not "
            f"yet configured (repo={manifest.source.repo!r}). Skipping GitHub enrichment; "
            f"local-only signals will be used.[/yellow]"
        )
        return None
    if manifest.tenant_id is not None:
        from minions.github.app_auth import get_installation_token

        try:
            token = get_installation_token(manifest.tenant_id)
        except Exception as e:  # noqa: BLE001 — surfaced to the operator, not a crash
            if not required:
                rprint(
                    f"[yellow]No GitHub access for {manifest.name} ({e}) — running ungrounded.[/yellow]"
                )
                return None
            rprint(
                f"[red]Could not mint GitHub App installation token for tenant "
                f"{manifest.tenant_id}:[/red] {e}"
            )
            raise typer.Exit(1) from e
        return GitHubClient(token=token, repo=repo)

    try:
        token = get_github_token()
    except SecretNotFound as e:
        if not required:
            rprint(
                "[yellow]No GitHub token found (set GITHUB_TOKEN or run "
                "`export GITHUB_TOKEN=$(gh auth token)`) — running ungrounded.[/yellow]"
            )
            return None
        rprint(f"[red]Missing GitHub token:[/red] {e}")
        rprint("[dim]Set GITHUB_TOKEN env or create AWS secret minions/github-token.[/dim]")
        raise typer.Exit(1) from e
    return GitHubClient(token=token, repo=repo)


def _pr_api_diff(gh: Any, pr_number: int) -> Any | None:
    """The PR's public-API diff (work-orders task 6b): base vs head surface
    of its changed source files, or None when there are too many changed
    source files to read in one pass.

    Mirrors how the engineer verify loop builds the same diff
    (``engineer/loop.py``): base contents are read at the PR's merge base
    (falling back to the base branch), head contents and the tree at the
    PR's head SHA. A deleted file's new content is "" so its exports
    count as removed; a changed file whose head cannot be read is
    skipped, never guessed.
    """
    from minions.autonomy.risk import changed_paths
    from minions.crews.api_surface import diff_public_api, is_source_path

    pr = gh.get_pull_request(pr_number)
    head_ref = pr.head_sha or pr.head
    if not head_ref:
        return None
    try:
        base_ref = gh.get_merge_base(base=pr.base, head=head_ref) or pr.base
    except Exception:  # noqa: BLE001 — no merge base: read at the base branch
        base_ref = pr.base
    files = gh.list_pull_request_files(pr_number, per_page=100)
    # An entry counts when EITHER path is a source path: a source file
    # renamed to a non-source path (docs/, tests/, a .txt extension) is
    # still a source change — every export it held leaves the surface.
    source = [f for f in files if any(is_source_path(p) for p in changed_paths(f))]
    if len(source) > 50:
        return None
    changed: list[tuple[str, str | None, str]] = []
    for f in source:
        path = str(f.get("filename") or "")
        status = str(f.get("status") or "modified")
        if status == "removed":
            changed.append((path, gh.get_text_file(path=path, branch=base_ref), ""))
            continue
        if status == "renamed":
            prev = str(f.get("previous_filename") or "")
            if prev and is_source_path(prev) and not is_source_path(path):
                # Renamed OUT of the source surface: the file's content
                # now lives at a non-source destination, so in the
                # source surface the file is gone — label the entry
                # with the source path (so base and head are parsed as
                # the same surface) and give it an empty head, exactly
                # as for a removed file, so its exports count as removed.
                changed.append((prev, gh.get_text_file(path=prev, branch=base_ref), ""))
                continue
        head = gh.get_text_file(path=path, branch=head_ref)
        if head is None:
            continue
        # A rename's base content lives at the source path; reading it at
        # the destination would hide every symbol the rename removed.
        base_path = str(f.get("previous_filename") or path) if status == "renamed" else path
        base = None if status == "added" else gh.get_text_file(path=base_path, branch=base_ref)
        changed.append((path, base, head))
    return diff_public_api(
        changed=changed,
        tree_paths=set(gh.list_files(branch=head_ref)),
        read_tree_file=lambda p: gh.get_text_file(path=p, branch=head_ref),
    )


def _make_api_diff(open_github: Callable[[str], Any]) -> Callable[[Any], Any | None]:
    """Build the ``api_diff`` callable the autonomy passes take
    (work-orders task 6b): the production wiring for the work order's
    ``not_symbols`` half, sibling to ``_planned_work_order`` in the PR
    review sweep.

    ``open_github`` maps a project name to its client, exactly as the
    passes' own ``open_github`` does. Any failure — no PR number, no
    client, an unreadable repo — returns None: the symbol half is
    skipped, never guessed, and never raises into the pass.
    """

    def _api_diff(rec: Any) -> Any | None:
        if getattr(rec, "pr_number", None) is None:
            return None
        try:
            gh = open_github(rec.project)
            if gh is None:
                return None
            with gh:
                return _pr_api_diff(gh, rec.pr_number)
        except Exception:  # noqa: BLE001 — an unreadable diff skips the symbol half
            return None

    return _api_diff


@github_app.command("check")
def github_check(project: str = typer.Argument(..., help="Project name (e.g., demo)")) -> None:
    """Verify GitHub connectivity for a project — fetches repo metadata + a few open issues."""
    manifests = load_active_manifests(PROJECTS_DIR)
    manifest = _resolve_project(project, manifests)
    client = _open_github_client(manifest)
    if client is None:
        return
    with client:
        try:
            repo = client.get_repo()
        except GitHubError as e:
            rprint(f"[red]GitHub API error:[/red] {e}")
            raise typer.Exit(1) from e
        rprint(
            f"[green]✓[/green] [bold]{repo.full_name}[/bold] "
            f"(default: {repo.default_branch}, private: {repo.private})"
        )
        try:
            issues = client.list_open_issues(per_page=10)
        except GitHubError as e:
            rprint(f"[yellow]could not list issues:[/yellow] {e}")
            return
        rprint(f"  open issues: {len(issues)}")
        for issue in issues[:5]:
            labels = f" [dim]({', '.join(issue.labels)})[/dim]" if issue.labels else ""
            rprint(f"    #{issue.number} — {issue.title[:70]}{labels}")


@github_app.command("issues")
def github_issues(
    project: str = typer.Argument(...),
    label: str | None = typer.Option(None, "--label", "-l", help="Filter by label"),
    limit: int = typer.Option(20, "--limit", "-n"),
) -> None:
    """List open issues for a project (read-only)."""
    manifests = load_active_manifests(PROJECTS_DIR)
    manifest = _resolve_project(project, manifests)
    client = _open_github_client(manifest)
    if client is None:
        return
    with client:
        try:
            issues = client.list_open_issues(label=label, per_page=limit)
        except GitHubError as e:
            rprint(f"[red]GitHub API error:[/red] {e}")
            raise typer.Exit(1) from e
        if not issues:
            rprint(f"[dim]no open issues{f' with label {label!r}' if label else ''}[/dim]")
            return
        for issue in issues:
            labels = f" [dim]({', '.join(issue.labels)})[/dim]" if issue.labels else ""
            rprint(f"  #{issue.number} — {issue.title[:80]}{labels}")
            rprint(f"      [dim]{issue.html_url}[/dim]")


def _find_by_prefix(decision_id: str) -> Decision | None:  # noqa: F821
    store = _store()
    # Allow exact uuid or prefix match (>= 4 chars to avoid collisions).
    if len(decision_id) >= 32:
        d = store.get(decision_id)
        if d is None:
            rprint(f"[red]no decision with id {decision_id}[/red]")
        return d
    matches = [d for d in store.list_all() if str(d.id).startswith(decision_id)]
    if not matches:
        rprint(f"[red]no decision with id prefix '{decision_id}'[/red]")
        return None
    if len(matches) > 1:
        rprint(f"[red]ambiguous prefix '{decision_id}' — matches:[/red]")
        for d in matches:
            rprint(f"  {d.id}")
        return None
    return matches[0]


@cron_app.command("weekly")
def cron_weekly(
    dry_run: bool = typer.Option(True, "--dry-run/--no-dry-run", help="Dry run skips LLM calls."),
    project: str | None = typer.Option(
        None,
        "--project",
        "-p",
        help="Limit planning scan to one project.",
    ),
    rotate: bool = typer.Option(
        False,
        "--rotate",
        help="Budget mode: plan one project per run, cycling the portfolio by "
        "ISO week (ignored when --project is set).",
    ),
) -> None:
    """Manually trigger the Monday weekly planning sweep."""
    from minions.agents.memory_store_factory import make_agent_memory_store
    from minions.agile.store_factory import make_agile_store
    from minions.dossiers.store_factory import make_dossier_store
    from minions.scheduled import run_weekly_planning
    from minions.sprints.store_lifecycle_factory import make_sprint_lifecycle_store

    api_key: str | None = None
    if not dry_run:
        try:
            api_key = get_anthropic_api_key()
        except SecretNotFound as e:
            rprint(f"[red]Missing API key:[/red] {e}")
            raise typer.Exit(1) from e

    from minions.config.portfolio import load_portfolio_config
    from minions.crews.engineer_runs_store_factory import make_engineer_runs_store
    from minions.repo_health.store_factory import make_clone_health_store

    report = run_weekly_planning(
        projects_dir=PROJECTS_DIR,
        store=_store(),
        notifier=_notifier(),
        api_key=api_key,
        dry_run=dry_run,
        baseline_store=make_baseline_store(),
        direction_store=make_direction_store(),
        run_store=make_run_store(),
        settings_store=make_settings_store(),
        sprint_audit_store=_sprint_audit_store(),
        open_github_client=lambda m: _open_github_client(m, required=False),
        cost_log_path=COST_LOG_PATH,
        budget_notifications_path=BUDGET_NOTIFICATIONS_PATH,
        portfolio=load_portfolio_config(CONFIG_PATH),
        projects=[project] if project else None,
        rotate=rotate,
        agile_store=make_agile_store(AGILE_PATH),
        sprints_path=SPRINTS_PATH,
        sprint_lifecycle_store=make_sprint_lifecycle_store(),
        memory_store=make_agent_memory_store(AGENT_MEMORY_PATH),
        dossier_store=make_dossier_store(DOSSIER_DRAFTS_PATH),
        engineer_runs_store=make_engineer_runs_store(ENGINEER_RUNS_PATH),
        question_outcomes=_question_outcomes,
        settle_goal=_goal_settler(live=not dry_run),
        clone_health_store=make_clone_health_store(CLONE_HEALTH_PATH),
    )
    rprint(
        f"\n[bold]Weekly planning sweep[/bold] — "
        f"submitted {report.submitted}, throttled {report.throttled}, errored {report.errored}"
    )
    for o in report.outcomes:
        if o.status == "submitted":
            extra = f" [dim]({o.profile_summary})[/dim]" if o.profile_summary else ""
            rprint(f"  [green]✓[/green] {o.project} — decision {str(o.decision_id)[:8]}{extra}")
        elif o.status == "throttled":
            rprint(f"  [yellow]⊘[/yellow] {o.project} — {o.error}")
    errors: dict[str, list[str]] = {}
    for o in report.outcomes:
        if o.status not in ("submitted", "throttled"):
            errors.setdefault(str(o.error), []).append(o.project)
    for err, projects in errors.items():
        rprint(f"  [red]✗[/red] {', '.join(projects)} — {err}")
    if report.errored:
        raise typer.Exit(1)


def _apply_pending_migrations() -> None:
    """Apply any unapplied DB migrations before tenant work begins.

    Migrations were previously applied only by the manual
    ``minions db migrate`` command, which nothing in the Actions or web
    path ever runs — so fixes that shipped as migrations (0012
    engineer-runs composite key, 0026 sandbox budget backfill) merged
    green and silently never took effect against the production
    database. The runner is forward-only and idempotent, so calling it
    at the start of every tenant entry point is safe.
    """
    from minions.db.migrate import apply_migrations

    applied = apply_migrations()
    if applied:
        rprint(f"[dim]Applied DB migrations: {', '.join(applied)}[/dim]")


@app.command("mcp")
def mcp_serve(
    tenant: str | None = typer.Option(
        None, "--tenant", help="Workspace id; defaults to MINIONS_MCP_TENANT_ID."
    ),
) -> None:
    """Serve a read-only MCP server (stdio): project count, status, sprint goals, changes."""
    from minions.mcp_server.server import build_server

    try:
        server = build_server(tenant)
    except RuntimeError as e:
        rprint(f"[red]{e}[/red]")
        raise typer.Exit(1) from e
    server.run()


@app.command("bootstrap-tenant")
def bootstrap_tenant(
    tenant_id: str = typer.Option(..., "--tenant", help="Tenant UUID to kick off."),
) -> None:
    """One-off first-sprint kickoff for a newly onboarded tenant.

    Dispatched by the web app (POST .../actions/workflows/tenant_bootstrap.yml/
    dispatches) right when onboarding completes. Writes an immediate
    ``crew_started`` activity row per project — so /hq/live shows the run
    without waiting on the crew — then runs real (non-dry-run) planning for
    each of the tenant's projects via the same run_weekly_planning path the
    Monday cron uses, followed by a scrum ritual so a first-time sandbox
    visitor sees more than one ritual type the same day instead of waiting a
    week for the next scheduled scrum. A brand-new project has no dossier
    yet, which run_planning_crew already treats as freshness="none" (not
    "very_stale"), so it plans without one — the first real dossier arrives
    on the normal weekly discovery cadence.
    """
    from datetime import UTC, datetime

    from minions.activity import ActivityEntry
    from minions.activity import append as append_activity
    from minions.agents.memory_store_factory import make_agent_memory_store
    from minions.agile.store_factory import make_agile_store
    from minions.config.portfolio import load_portfolio_config
    from minions.crews.engineer_runs_store_factory import make_engineer_runs_store
    from minions.db.connection import connect, tenant_scope
    from minions.dossiers.store_factory import make_dossier_store
    from minions.questions.store_factory import make_question_store
    from minions.repo_health.store_factory import make_clone_health_store
    from minions.scheduled import run_scrum, run_weekly_planning
    from minions.sprints.store_lifecycle_factory import make_sprint_lifecycle_store

    _apply_pending_migrations()

    with tenant_scope(tenant_id):
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT project, manifest_json->>'name' FROM tenant_projects WHERE tenant_id = %s",
                (tenant_id,),
            )
            rows = cur.fetchall()
        projects = [row[0] for row in rows]
        # activity_log.project is the manifest's display name everywhere else
        # (Decisions, EngineerRuns, scrum) — not the URL slug tenant_projects
        # keys on. Fall back to the slug only if the manifest has no name yet.
        names_by_slug = {row[0]: (row[1] or row[0]) for row in rows}

        if not projects:
            rprint(
                f"[yellow]Tenant {tenant_id} has no tenant_projects rows — nothing to bootstrap.[/yellow]"
            )
            raise typer.Exit(1)

        for project in projects:
            append_activity(
                ActivityEntry(
                    timestamp=datetime.now(tz=UTC),
                    event="crew_started",
                    run_id=f"bootstrap-{tenant_id}-{project}",
                    crew="weekly_planning",
                    project=names_by_slug[project],
                    decision_id="",
                    agents=("product_owner", "principal_engineer", "manager"),
                    tenant_id=tenant_id,
                )
            )

        try:
            api_key = get_anthropic_api_key()
        except SecretNotFound as e:
            rprint(f"[red]Missing API key:[/red] {e}")
            raise typer.Exit(1) from e

        report = run_weekly_planning(
            projects_dir=PROJECTS_DIR,
            store=_store(),
            notifier=_notifier(),
            api_key=api_key,
            dry_run=False,
            baseline_store=make_baseline_store(),
            direction_store=make_direction_store(),
            run_store=make_run_store(),
            settings_store=make_settings_store(),
            sprint_audit_store=_sprint_audit_store(),
            open_github_client=_open_github_client,
            cost_log_path=COST_LOG_PATH,
            budget_notifications_path=BUDGET_NOTIFICATIONS_PATH,
            portfolio=load_portfolio_config(CONFIG_PATH),
            projects=[f"{tenant_id}:{p}" for p in projects],
            agile_store=make_agile_store(AGILE_PATH),
            sprints_path=SPRINTS_PATH,
            sprint_lifecycle_store=make_sprint_lifecycle_store(),
            memory_store=make_agent_memory_store(AGENT_MEMORY_PATH),
            dossier_store=make_dossier_store(DOSSIER_DRAFTS_PATH),
            engineer_runs_store=make_engineer_runs_store(ENGINEER_RUNS_PATH),
            question_outcomes=_question_outcomes,
            settle_goal=_goal_settler(live=True),
            clone_health_store=make_clone_health_store(CLONE_HEALTH_PATH),
        )
        rprint(
            f"\n[bold]Tenant bootstrap[/bold] {tenant_id} — "
            f"submitted {report.submitted}, throttled {report.throttled}, errored {report.errored}"
        )
        for o in report.outcomes:
            status_icon = "✓" if o.status == "submitted" else "✗"
            detail = f" — {o.error}" if o.error else ""
            rprint(
                f"  [{'green' if o.status == 'submitted' else 'red'}]{status_icon}[/] "
                f"{o.project} — {o.status}{detail}"
            )

        # Close the synthetic bootstrap crew_started events written above:
        # HQ's live detection keys on run_id, and without a terminal event
        # the bootstrap agents render as "running" for the full liveness
        # window even when planning failed instantly (issue #172).
        outcomes_by_name = {o.project: o for o in report.outcomes}
        for project in projects:
            outcome = outcomes_by_name.get(f"{tenant_id}:{project}")
            failed = outcome is not None and bool(outcome.error)
            append_activity(
                ActivityEntry(
                    timestamp=datetime.now(tz=UTC),
                    event="crew_failed" if failed else "crew_finished",
                    run_id=f"bootstrap-{tenant_id}-{project}",
                    crew="weekly_planning",
                    project=names_by_slug[project],
                    decision_id="",
                    agents=("product_owner", "principal_engineer", "manager"),
                    error=outcome.error[:200] if failed and outcome and outcome.error else None,
                    tenant_id=tenant_id,
                )
            )

        scrum_report = run_scrum(
            projects_dir=PROJECTS_DIR,
            store=_store(),
            engineer_runs_store=make_engineer_runs_store(ENGINEER_RUNS_PATH),
            agile_store=make_agile_store(AGILE_PATH),
            questions_store=make_question_store(QUESTIONS_PATH),
            dry_run=False,
            projects=[f"{tenant_id}:{p}" for p in projects],
        )
        rprint(
            f"\n[bold]Tenant bootstrap scrum[/bold] {tenant_id} — "
            f"recorded {scrum_report.recorded}, unchanged {scrum_report.unchanged}, "
            f"errored {scrum_report.errored}"
        )
        for outcome in scrum_report.outcomes:
            if outcome.error:
                rprint(f"  [red]✗[/red] {outcome.project} — {outcome.error}")
        if report.errored or scrum_report.errored:
            raise typer.Exit(1)


@app.command("worker")
def worker(
    once: bool = typer.Option(
        False, "--once", help="Drain the jobs due now and exit (the dispatcher.yml runner)."
    ),
    worker_id: str | None = typer.Option(
        None, "--worker-id", help="Name recorded on claimed jobs (default: run id or host-pid)."
    ),
    max_seconds: int = typer.Option(
        1200, "--max-seconds", help="Stop claiming new jobs after this many seconds."
    ),
    poll_seconds: int = typer.Option(
        30, "--poll-seconds", help="Without --once: pause between passes."
    ),
    allow_forced_errors: bool = typer.Option(
        False,
        "--allow-forced-errors",
        help="Acceptance testing only: honour payload.force_error. Same as "
        "MINIONS_ALLOW_FORCED_JOB_ERRORS=1.",
        hidden=True,
    ),
    incident_repo: str | None = typer.Option(
        None,
        "--incident-repo",
        help="owner/repo to file a redacted public issue per incident in "
        "(self-healing-ops D4). Off when omitted.",
    ),
    diagnose_incidents: bool = typer.Option(
        False,
        "--diagnose-incidents",
        help="After each sweep, have the Principal-tier model diagnose one open "
        "incident against --incident-repo's recent merges (D5). Spends money: "
        "capped at $2 per incident and $10 a day.",
    ),
    fix_incidents: bool = typer.Option(
        False,
        "--fix-incidents",
        help="Propose a fix Decision for each diagnosed incident; once you approve "
        "one, write the fix and a test, and open a draft PR in --incident-repo only "
        "if the test fails on main and passes with the fix (D6). You merge it. "
        "Spends money: capped at $3 per fix and $10 a day.",
    ),
    question_sweep: bool = typer.Option(
        False,
        "--question-sweep",
        help="After each pass, run the question deadlines sweep (question-deadlines "
        "D2): withdraw moot questions, ask the owner, remind at 24 h and 72 h, drop "
        "unanswered high-risk ones. One email per workspace per sweep; no LLM.",
    ),
) -> None:
    """Run tenant jobs from the queue (tenant control plane, epic #212).

    Each pass applies pending migrations, materializes the next occurrence
    of every recurring job, reaps jobs from dead workers, and then runs due
    jobs one at a time. Job failures are recorded on the job (retry, or
    dead and surfaced in HQ). The exit code is non-zero only when the
    worker itself cannot run.
    """
    import os
    import socket
    import time as _time
    from datetime import datetime
    from uuid import UUID

    from minions.activity import append as append_activity
    from minions.agents.memory_store_factory import make_agent_memory_store
    from minions.agile.store_factory import make_agile_store
    from minions.crews.engineer_runs_store_factory import make_engineer_runs_store
    from minions.dossiers.store_factory import make_dossier_store
    from minions.jobs.models import Job, JobKind
    from minions.jobs.store_factory import is_durable, make_job_store
    from minions.models.manifest import load_active_manifests
    from minions.questions.store_factory import make_question_store
    from minions.repo_health.store_factory import make_clone_health_store
    from minions.scheduled import run_execute_approved, run_scrum, run_weekly_planning
    from minions.scheduled.scheduler import load_scheduler_inputs, materialize_jobs
    from minions.scheduled.site_sentry import SiteSentryOutcome
    from minions.scheduled.tenant_execute import list_tenant_projects
    from minions.scheduled.worker import (
        JobFailedError,
        WorkerDeps,
        in_flight_sprint,
        initial_analysis_pending,
        make_dossier_analysis_handler,
        make_execute_handler,
        make_initiative_handler,
        make_planning_handler,
        make_po_judgment_handler,
        make_pr_review_handler,
        make_pr_sync_handler,
        make_progress_summary_handler,
        make_proposal_check_handler,
        make_scrum_handler,
        make_site_sentry_handler,
        make_sprint_close_handler,
        pending_sprint_proposal,
        planned_by_job,
        run_worker_once,
        tenant_execute_lock,
        tenant_planning_lock,
    )
    from minions.sprints.store_lifecycle_factory import make_sprint_lifecycle_store
    from minions.sync import sync_pr_status
    from minions.tasks.store_factory import make_task_store

    store = make_job_store()
    if not is_durable(store):
        rprint("[red]No database configured: the worker needs Postgres for the job queue.[/red]")
        raise typer.Exit(1)
    _apply_pending_migrations()
    try:
        api_key = get_anthropic_api_key()
    except SecretNotFound as e:
        rprint(f"[red]Missing API key:[/red] {e}")
        raise typer.Exit(1) from e

    name = worker_id or (
        f"gha-{os.environ['GITHUB_RUN_ID']}"
        if os.environ.get("GITHUB_RUN_ID")
        else f"{socket.gethostname()}-{os.getpid()}"
    )

    def _plan(projects: list[str], source_job_id: str) -> object:
        return run_weekly_planning(
            projects_dir=PROJECTS_DIR,
            store=_store(),  # type: ignore[arg-type]
            notifier=_notifier(),
            api_key=api_key,
            dry_run=False,
            baseline_store=make_baseline_store(),
            direction_store=make_direction_store(),
            run_store=make_run_store(),
            settings_store=make_settings_store(),
            sprint_audit_store=_sprint_audit_store(),
            open_github_client=_open_github_client,
            cost_log_path=COST_LOG_PATH,
            budget_notifications_path=BUDGET_NOTIFICATIONS_PATH,
            portfolio=load_portfolio_config(CONFIG_PATH),
            projects=projects,
            agile_store=make_agile_store(AGILE_PATH),
            sprints_path=SPRINTS_PATH,
            sprint_lifecycle_store=make_sprint_lifecycle_store(),
            memory_store=make_agent_memory_store(AGENT_MEMORY_PATH),
            dossier_store=make_dossier_store(DOSSIER_DRAFTS_PATH),
            engineer_runs_store=make_engineer_runs_store(ENGINEER_RUNS_PATH),
            question_outcomes=_question_outcomes,
            source_job_id=source_job_id,
            settle_goal=_goal_settler(live=True),
            clone_health_store=make_clone_health_store(CLONE_HEALTH_PATH),
        )

    def _scrum(projects: list[str]) -> object:
        report = run_scrum(
            projects_dir=PROJECTS_DIR,
            store=_store(),
            engineer_runs_store=make_engineer_runs_store(ENGINEER_RUNS_PATH),
            agile_store=make_agile_store(AGILE_PATH),
            questions_store=make_question_store(QUESTIONS_PATH),
            dry_run=False,
            projects=projects,
        )
        # ten-sprint-plan D5: once a sprint is approved, the PO drafts the next
        # sprint's goal and asks the owner. Best-effort; never fails the scrum.
        _ensure_next_goals(projects)
        return report

    def _execute(projects: list[str]) -> ExecuteApprovedReport:
        return run_execute_approved(
            projects_dir=PROJECTS_DIR,
            store=_store(),  # type: ignore[arg-type]
            engineer_runs_store=make_engineer_runs_store(ENGINEER_RUNS_PATH),  # type: ignore[arg-type]
            open_github_client=_open_github_client,
            api_key=api_key,
            dry_run=False,
            cost_log_path=COST_LOG_PATH,
            task_store=make_task_store(TASKS_PATH),
            memory_store=make_agent_memory_store(AGENT_MEMORY_PATH),
            dossier_store=make_dossier_store(DOSSIER_DRAFTS_PATH),
            projects=projects,
            questions_store=make_question_store(QUESTIONS_PATH),
            alert_operator=_alert_operator,
            assign_backlog=True,
        )

    def _tenant_projects(tenant_id: object) -> list[str]:
        return list_tenant_projects(str(tenant_id)).get(str(tenant_id), [])

    def _site_sentry(tenant_id: UUID, project: str) -> str:
        from minions.sentry.tenant import (
            find_deployment_via_app,
            load_tenant_manifest,
            record_deployment_url,
            run_tenant_site_sentry,
        )

        return run_tenant_site_sentry(
            tenant_id,
            project,
            load_manifest=load_tenant_manifest,
            find_deployment=find_deployment_via_app,
            record_url=record_deployment_url,
            on_probe=_site_alert,
            on_incident=_site_incident,
        )

    def _initiative(tenant_id: UUID, project: str) -> str:
        from minions.sentry.tenant import load_tenant_manifest

        m = load_tenant_manifest(tenant_id, project)
        if m is None:
            raise JobFailedError(f"no manifest for {project}")
        report = _initiative_run([m], ask=True, dry_run=False)
        (run,) = report.projects
        if not run.ran:
            return f"initiative skipped: {run.why_not}"
        filed = sum(1 for _, r in run.filed if r.outcome in ("started", "proposed"))
        return (
            f"initiative: {run.signals} signal(s), {len(run.filed)} proposal(s), "
            f"{filed} filed, ${run.spent_usd:.3f} reserved"
        )

    def _dossier_analysis(job: Job) -> object:
        """dossier-at-onboarding D1: analyse one tenant project's repo."""
        from minions.dossiers.analysis import run_dossier_analysis
        from minions.github.app_auth import get_installation_token
        from minions.sentry.tenant import load_tenant_manifest

        assert job.project is not None  # the handler checks
        m = load_tenant_manifest(job.tenant_id, job.project)
        if m is None:
            raise JobFailedError(f"no manifest for {job.project}")
        try:
            token: str | None = get_installation_token(str(job.tenant_id))
        except Exception:  # noqa: BLE001 - a public repo still clones
            token = None
        return run_dossier_analysis(
            m,
            tenant_id=job.tenant_id,
            project=job.project,
            deps=_analysis_deps(
                api_key=api_key,
                cache_dir=REPO_ROOT / "data" / "repos" / str(job.tenant_id),
                token=token,
                jobs=store,
                open_pr=True,
            ),
            final_attempt=job.attempts >= job.max_attempts,
        )

    def _site_deploy_check(tenant_id: UUID, project: str, sha: str) -> str:
        from minions.activity import append as append_activity
        from minions.sentry.alerts import (
            load_alert_state,
            mark_open_after_deploy,
            save_alert_state,
        )
        from minions.sentry.tenant import (
            find_merged_pr_via_app,
            load_tenant_manifest,
            open_revert_via_app,
            run_deploy_check,
        )

        return run_deploy_check(
            tenant_id,
            project,
            sha,
            load_manifest=load_tenant_manifest,
            find_merged_pr=find_merged_pr_via_app,
            open_revert=open_revert_via_app,
            send=lambda subject, body: _send_to_tenant(tenant_id, subject, body),
            record=append_activity,
            mark_open=lambda t, p, at, emailed: mark_open_after_deploy(
                t, p, at, emailed=emailed, load=load_alert_state, save=save_alert_state
            ),
        )

    def _site_alert(
        tenant_id: UUID, project: str, url: str, outcome: SiteSentryOutcome, now: datetime
    ) -> str | None:
        from minions.activity import append as append_activity
        from minions.sentry.alerts import load_alert_state, save_alert_state, update_alert

        return update_alert(
            tenant_id,
            project,
            url,
            outcome,
            now,
            load=load_alert_state,
            save=save_alert_state,
            send=lambda subject, body: _send_to_tenant(tenant_id, subject, body),
            record=append_activity,
        )

    def _site_incident(
        tenant_id: UUID,
        project: str,
        url: str,
        outcome: SiteSentryOutcome,
        now: datetime,
        declared_paths: list[str] | None = None,
    ) -> str | None:
        from minions.sentry.incidents import sync_site_incident

        return sync_site_incident(
            str(tenant_id),
            project,
            url,
            outcome,
            now,
            declared_paths=declared_paths,
            deps=_site_incident_deps(
                decision_tenant_id=str(tenant_id),
                send=lambda subject, body: _send_to_tenant(tenant_id, subject, body),
            ),
        )

    def _sync(tenant_id: object) -> object:
        manifests = {
            key: m
            for key, m in load_active_manifests(PROJECTS_DIR).items()
            if m.tenant_id == str(tenant_id)
        }
        return sync_pr_status(
            store=make_engineer_runs_store(ENGINEER_RUNS_PATH),  # type: ignore[arg-type]
            open_github_client=lambda m: _open_github_client(m, required=False),
            manifests=manifests,
            decision_store=_store(),  # type: ignore[arg-type]
        )

    def _progress_summary(tenant_id: UUID, project: str) -> str:
        """project-direction A2: rewrite the project's "what changed" points."""
        from datetime import UTC, datetime

        from minions.budget import evaluate as evaluate_budget
        from minions.crews.engineer_runs_store_factory import make_engineer_runs_store
        from minions.progress.llm import summary_call
        from minions.progress.run import run_progress_summary
        from minions.progress.store_factory import make_summary_store
        from minions.sentry.tenant import load_tenant_manifest

        m = load_tenant_manifest(tenant_id, project)
        if m is None:
            raise JobFailedError(f"no manifest for {project}")
        call = None
        if not evaluate_budget(m).is_throttled:
            try:
                call = summary_call(tenant_id=str(tenant_id), project=m.name)
            except Exception:  # noqa: BLE001 - no model: the fallback writes it
                call = None
        return run_progress_summary(
            run_store=make_run_store(),
            tenant_id=str(tenant_id),
            project=m.name,
            runs=make_engineer_runs_store(ENGINEER_RUNS_PATH).list_by_project(m.name),
            store=make_summary_store(),
            gh=_open_github_client(m, required=False),
            call=call,
            now=datetime.now(tz=UTC),
            dry_run=False,
        )

    def _sprint_close(job: Any) -> str:
        """One dedicated close-pass visit (clean-sprint-unblock D-D)."""
        from minions.models.manifest import load_active_manifests
        from minions.scheduled.sprint_close import run_sprint_close_visit

        tenant = str(job.tenant_id)
        manifests = load_active_manifests(PROJECTS_DIR)
        manifests_by_key = {(m.tenant_id, m.name): m for m in manifests.values()}
        return run_sprint_close_visit(
            store=_store(),
            task_store=make_task_store(TASKS_PATH),
            engineer_runs_store=make_engineer_runs_store(ENGINEER_RUNS_PATH),
            manifests_by_key=manifests_by_key,
            open_github_client=lambda m: _open_github_client(m, required=False),
            tenant_id=tenant,
            project=job.project or "",
            decision_id=str(job.payload.get("decision_id") or ""),
            visit=str(job.payload.get("visit") or "end"),
        )

    def _has_pending_proposal(tenant_id: UUID) -> bool:
        """Whether the tenant has a pending sprint proposal now (#389)."""
        from minions.scheduled.proposal_lifecycle import is_sprint_proposal

        tenant = str(tenant_id)
        return any(
            d.tenant_id == tenant and is_sprint_proposal(d)
            for d in _store().list_by_status(DecisionStatus.PENDING)
        )

    def _knowledge_catch_up(tenant_id: UUID) -> str:
        """company-knowledge K-2 task 2: the refresh-only catch-up visit."""
        from minions.intelligence.live import catch_up_tenant

        return catch_up_tenant(str(tenant_id))

    def _proposal_check(tenant_id: UUID) -> str:
        """#389: re-check, withdraw or nudge the tenant's pending sprint proposals."""
        from datetime import UTC, datetime

        from minions.activity import ActivityEntry
        from minions.activity import append as append_activity
        from minions.crews.plan_grounding import PlanFacts
        from minions.onboarding import build_profile
        from minions.scheduled.proposal_lifecycle import (
            ProposalContext,
            is_sprint_proposal,
            new_run_id,
            run_proposal_lifecycle,
        )
        from minions.scheduled.weekly_planning import _file_lookup, _ref_lookup, sprint_facts

        tenant = str(tenant_id)
        store = _store()
        runs = make_engineer_runs_store(ENGINEER_RUNS_PATH)
        mine = {
            (m.tenant_id, m.name): m
            for m in load_active_manifests(PROJECTS_DIR).values()
            if m.tenant_id == tenant
        }
        pending = [
            d
            for d in store.list_by_status(DecisionStatus.PENDING)
            if d.tenant_id == tenant and is_sprint_proposal(d)
        ]

        def context_for(d: Decision) -> ProposalContext | None:
            m = mine.get((tenant, d.project))
            if m is None:
                return None
            # #808 (Dot r1): supersession reads the project's canonical
            # identity and the cohort, never the repo, so it is decided
            # before (and independently of) the repo read below.
            knowledge_on = _knowledge_on(m)
            gh = _open_github_client(m, required=False)
            try:
                profile = build_profile(m, github_client=gh)
            except Exception:  # noqa: BLE001 - unreadable is unknown, never a withdrawal
                return ProposalContext(profile=None, knowledge_on=knowledge_on)
            return ProposalContext(
                profile=profile,
                ref_lookup=_ref_lookup(gh),
                facts=PlanFacts(
                    sprints=sprint_facts(store, m, runs),  # type: ignore[arg-type]
                    read_file=_file_lookup(gh, m.source.default_branch),
                ),
                knowledge_on=knowledge_on,
            )

        def _knowledge_on(m: Any) -> bool:
            """#808: knowledge is on for this project now; unknown is off."""
            from minions.intelligence.cohort import enabled as cohort_enabled
            from minions.intelligence.live import resolve_ref

            try:
                ref, _why = resolve_ref(m)
                if ref is None:
                    return False
                return cohort_enabled(str(ref.tenant_id), str(ref.project_id))[0]
            except Exception:  # noqa: BLE001 - unknown is never a withdrawal
                return False

        def record(event: str, d: Decision, extra: dict[str, object]) -> None:
            append_activity(
                ActivityEntry(
                    timestamp=datetime.now(tz=UTC),
                    event=event,  # type: ignore[arg-type]
                    run_id=new_run_id(d.project),
                    crew="proposal_lifecycle",
                    project=d.project,
                    decision_id=str(d.id),
                    agents=(),
                    tenant_id=tenant,
                    extra=extra,
                )
            )

        result = run_proposal_lifecycle(
            pending,
            context_for=context_for,
            store=store,
            notify=lambda subject, body: _send_to_tenant(tenant, subject, body),
            record=record,
        )
        return result.line()

    def _budget_ok(manifest: Any) -> bool:
        # Gate 9: the project's budget is ok and the operator's cap is not reached.
        from minions.budget import evaluate as evaluate_budget
        from minions.launch.operator_cap import pause_reason

        return evaluate_budget(manifest).state == "ok" and pause_reason() is None

    def _pr_review(tenant_id: UUID) -> str:
        from datetime import UTC, datetime

        from minions import activity
        from minions.activity import append as append_activity
        from minions.autonomy.act import merge_and_tell
        from minions.autonomy.conflicts import (
            conflict_resolution_executed,
            conflict_resolution_pending,
            handle_conflicts,
        )
        from minions.autonomy.consent import notifier_proven
        from minions.autonomy.gates import autonomy_mode
        from minions.autonomy.notifier_check import pending as test_pending
        from minions.autonomy.notifier_check import run_test, save_keys
        from minions.autonomy.postmerge import watch_merges
        from minions.autonomy.review import shadow_pass
        from minions.crews.engineer import branch_has_operator_commits
        from minions.learning.store_factory import make_agent_learning_store
        from minions.scheduled import run_pr_review_loop
        from minions.tasks.store_factory import make_task_store

        runs = make_engineer_runs_store(ENGINEER_RUNS_PATH)
        tenant = str(tenant_id)
        from minions.settings.derive import (
            ConsentRead,
            consent_read_of,
            load_settings,
            settings_consent,
        )
        from minions.settings.permit import ActionContext, Permit, may
        from minions.settings.store_factory import make_settings_store

        settings_store = make_settings_store()

        def _consent(project: str) -> ConsentRead:
            # Task 5 (D1): a ConsentRead, not a bare state string — the
            # autonomy pass and handle_conflicts both consume it, and only
            # a *saved* active record can read as live consent.
            return settings_consent(settings_store, tenant, by_name[project])

        def _merge_permit(rec: Any, risk: str) -> Permit:
            # Task 5 (D1): live merge requires a *saved* record. Derived-only
            # or unreadable settings refuse here, naming the read state;
            # may() alone would act on the derived fallback.
            loaded = load_settings(settings_store, tenant, by_name[rec.project])
            rec.consent_read_state = consent_read_of(loaded).record_state
            if loaded.source != "saved":
                return Permit(
                    False,
                    "Merges come to you: consent must be saved in the project's "
                    f"settings (settings read as {loaded.source})",
                    "permissions.consent",
                    "owner",
                )
            return may(loaded.settings, "merge_pr", ActionContext(effective_risk=risk))

        def _operator_commits(gh: Any, branch: str) -> bool | None:
            try:
                return bool(branch_has_operator_commits(gh, branch))
            except Exception:  # noqa: BLE001 - unreadable counts as the owner's
                return None

        def _mine() -> dict[str, Manifest]:
            # By project name: a tenant's manifests are keyed "<tenant>:<name>"
            # and its engineer runs carry the plain name.
            return {
                m.name: m
                for m in load_active_manifests(PROJECTS_DIR).values()
                if m.tenant_id == tenant
            }

        # The owner's test notification, if they asked for one (autonomy needs it).
        for manifest in _mine().values():
            if test_pending(manifest):
                run_test(
                    manifest,
                    send=lambda subject, body: _send_to_tenant(tenant_id, subject, body),
                )
        by_name = _mine()
        # Review only: allow_merge=False. Merging happens in the autonomy pass
        # below, behind its gates, never in the review loop.
        loop = run_pr_review_loop(
            projects_dir=PROJECTS_DIR,
            store=_store(),  # type: ignore[arg-type]
            engineer_runs_store=runs,  # type: ignore[arg-type]
            open_github_client=_open_github_client,
            api_key=api_key,
            questions_store=make_question_store(QUESTIONS_PATH),
            allow_merge=False,
            tenant_id=tenant,
            learning_store=make_agent_learning_store(AGENT_LEARNING_PATH),
            in_place_dispatch="fix_decision",
            # Dot #747 point 5: bounded post-merge work-order checks run
            # inside this tenant review sweep, not a week later.
            task_store=make_task_store(TASKS_PATH),
        )

        # First-user test B3: the hosted repair loop. A PR whose owner or
        # crew asked for changes gets an in-place fix decision, which the
        # tenant's execute job runs. Before, nothing in the hosted path
        # dispatched a repair at all.
        from minions.crews.repair_lease import RepairLeaseStore

        # Beta R6: the owner's answer to a merge ask is carried out first, so
        # written feedback becomes a repair in this same pass.
        from minions.questions.merge_answers import apply_merge_answers
        from minions.questions.rulings import apply_pr_rulings
        from minions.scheduled.fix_decision import queue_tenant_repairs

        merge_answers = apply_merge_answers(
            tenant_id=tenant,
            records=runs.list_all(),
            questions_store=make_question_store(QUESTIONS_PATH),
            engineer_runs_store=runs,
            open_github=lambda p: (
                _open_github_client(by_name[p], required=False) if p in by_name else None
            ),
        )
        for o in merge_answers:
            if o.status != "skipped":
                typer.echo(f"merge answer {o.project} #{o.pr_number}: {o.status} ({o.reason})")

        # Beta R6: an answered escalation is carried out before the repair
        # queue runs, so "another round" is picked up in the same pass.
        def _ruling_settings(rec: Any, _q: Any) -> Any:
            # D-A2: a merge ruling reads the project's *saved* settings
            # only (never derived); a load failure propagates into
            # apply_pr_rulings, which denies the ruling fail-closed.
            stored = settings_store.get(tenant, rec.project)
            return stored.settings if stored is not None else None

        rulings = apply_pr_rulings(
            tenant_id=tenant,
            records=runs.list_all(),
            manifests_by_name=by_name,
            questions_store=make_question_store(QUESTIONS_PATH),
            engineer_runs_store=runs,
            open_github=lambda m: _open_github_client(m, required=False),
            settings_for=_ruling_settings,
            notifier=_notifier(),
        )
        # Repair B round 4 (Dot): every ruling outcome is shown with its
        # reason, so a handoff to the owner (for example a close left to
        # them) is visible in the job, not only counted.
        for ro in rulings:
            typer.echo(f"ruling {ro.project} #{ro.pr_number}: {ro.status} ({ro.reason})")
        repairs = queue_tenant_repairs(
            tenant_id=tenant,
            records=runs.list_all(),
            manifests_by_name=by_name,
            store=_store(),  # type: ignore[arg-type]
            engineer_runs_store=runs,  # type: ignore[arg-type]
            lease_store=RepairLeaseStore(ENGINEER_RUNS_PATH.parent / "repair_leases.json"),
            open_github=lambda m: _open_github_client(m, required=False),
            questions_store=make_question_store(QUESTIONS_PATH),
            notifier=_notifier(),
        )
        for rp in repairs:
            if rp.status == "parked":
                typer.echo(f"repair {rp.project} #{rp.pr_number}: parked ({rp.reason})")
        repair_counts = {
            k: sum(1 for o in repairs if o.status == k)
            for k in ("dispatched", "leased", "escalated", "parked")
        }

        def _risk(decision_id: str) -> str:
            d = _store().get(decision_id)
            return str(d.risk) if d is not None else "high"

        def _planned(rec: Any) -> list[str] | None:
            if not rec.task_id:
                return None
            from minions.tasks.store_factory import make_task_store

            t = make_task_store(TASKS_PATH).get(rec.task_id)
            files = (t.payload.get("files") if t is not None else None) or None
            return [str(f) for f in files] if isinstance(files, list) else None

        def _planned_work_order(rec: Any) -> dict[str, Any] | None:
            # work-orders D6: sibling to _planned — the task's work order
            # (payload["work_order"], stamped by refinement), whose NOT
            # fields the scope gate enforces in review/conflicts.
            if not rec.task_id:
                return None
            from minions.tasks.store_factory import make_task_store

            t = make_task_store(TASKS_PATH).get(rec.task_id)
            order = t.payload.get("work_order") if t is not None else None
            return order if isinstance(order, dict) else None

        def _counts_evidence(rec: Any) -> list[str]:
            # pr-claims-verification task 6 (D6): the record's reachable
            # task/order text — the evidence may_change_tests reads for
            # the engineer-side holds (the decision's own text, the
            # task's work order, the owner's recorded feedback). Anything
            # unreadable contributes no text, so an increase with no
            # reachable justification reads as unjustified.
            texts: list[str] = []
            try:
                d = _store().get(rec.decision_id)
            except Exception:  # noqa: BLE001 - unreadable is no evidence
                d = None
            if d is not None:
                texts.extend(
                    str(x)
                    for x in (
                        getattr(d, "summary", None),
                        getattr(d, "rationale", None),
                        getattr(d, "diff_or_plan", None),
                    )
                    if x
                )
            if rec.task_id:
                try:
                    from minions.tasks.store_factory import make_task_store

                    t = make_task_store(TASKS_PATH).get(rec.task_id)
                except Exception:  # noqa: BLE001 - unreadable is no evidence
                    t = None
                if t is not None:
                    texts.extend(
                        str(x)
                        for x in (
                            getattr(t, "title", None),
                            getattr(t, "description", None),
                            getattr(t, "acceptance_criteria", None),
                        )
                        if x
                    )
                    texts.append(str(t.payload))
            try:
                order = _planned_work_order(rec)
            except Exception:  # noqa: BLE001 - unreadable is no evidence
                order = None
            if order:
                texts.append(str(order))
            if getattr(rec, "owner_feedback", None):
                texts.append(str(rec.owner_feedback))
            return texts

        # work-orders task 6b: the production api_diff for the NOT gate —
        # the passes' not_symbols half reads the PR's real API diff,
        # computed through the same per-project client they open.
        _api_diff = _make_api_diff(lambda p: _open_github_client(by_name[p], required=False))

        from minions.autonomy.merge_slot import MergeSlotStore

        merge_slots = MergeSlotStore(ENGINEER_RUNS_PATH.parent / "merge_slots.json")

        def _merges_today(project: str) -> int:
            # Task 6 (D2/B2): the reservation records decide the cap, not
            # the after-the-fact count of past merge events. This reports
            # the slots the reservation store has charged for today, so
            # the gates see the same number the protocol enforces.
            return merge_slots.charged_count(project, MergeSlotStore.day_of(datetime.now(tz=UTC)))

        def _stop_check(rec: Any, verdict: Any) -> Any:
            # D1: pause, freeze, kill switch and consent are re-read
            # immediately before each GitHub write, not only at run start.
            def check(_write: str) -> str | None:
                if autonomy_mode() != "on":
                    return "the fleet kill switch (MINIONS_AUTONOMY) is no longer on"
                m = by_name[rec.project]
                # The freeze record is the manifest's, refreshed by save_keys.
                fresh = _mine().get(rec.project, m)
                if fresh.autonomy_frozen_at is not None:
                    return f"autonomy for {rec.project} was frozen before the merge write"
                read = _consent(rec.project)
                rec.consent_read_state = read.record_state
                if not read.live:
                    return (
                        f"consent is no longer live for {rec.project} (read as {read.record_state})"
                    )
                permit = _merge_permit(rec, verdict.effective_risk)
                if not permit.allowed:
                    return str(permit.reason)
                return None

            return check

        def _recheck(gh: Any, rec: Any, sha: str | None) -> Any:
            def check() -> tuple[bool, str | None]:
                try:
                    fresh = gh.get_pull_request(rec.pr_number or 0)
                except Exception:  # noqa: BLE001 - unreadable fails closed
                    return False, "the PR could not be re-read at the recheck after marking ready"
                if fresh.head_sha != sha:
                    return False, (
                        f"PR head moved after marking ready: reviewed {sha}, current {fresh.head_sha}"
                    )
                try:
                    conclusion, _ = gh.get_pr_check_status(rec.pr_number or 0)
                except Exception:  # noqa: BLE001
                    return False, "required CI could not be read at the recheck"
                if conclusion != "success":
                    return (
                        False,
                        f"required CI at the head SHA is {conclusion or 'unknown'} at the recheck",
                    )
                if rec.reviewers and not all(r.status == "approved" for r in rec.reviewers):
                    return False, "not every assigned reviewer still approves at the recheck"
                # pr-claims-verification task 6 (D6): the skipped-count
                # delta, after the existing steps. Both counts on the
                # record and an unjustified increase fail the recheck
                # naming both counts, and merge_and_tell hands the PR
                # to the owner. Missing counts — or counts measured on
                # a different head than the SHA being merged — are a
                # no-op: the merge proceeds exactly as before.
                from minions.crews.assertion_guard import may_change_tests
                from minions.crews.suite_counts import skipped_count_failure

                base_counts = getattr(rec, "suite_counts_base", None)
                head_counts = getattr(rec, "suite_counts_head", None)
                # The evidence read touches the stores, so it only runs
                # when a SHA-matched increase is actually at stake.
                justified = bool(
                    base_counts is not None
                    and head_counts is not None
                    and head_counts.skipped > base_counts.skipped
                    and getattr(rec, "tested_sha", None)
                    and getattr(rec, "tested_sha", None) == sha
                    and may_change_tests(*_counts_evidence(rec))
                )
                counts_failure = skipped_count_failure(
                    base_counts,
                    head_counts,
                    tested_sha=getattr(rec, "tested_sha", None),
                    merging_sha=sha,
                    justified=justified,
                )
                if counts_failure is not None:
                    return False, counts_failure
                return True, None

            return check

        def _act(rec: Any, pr: Any, verdict: Any, _files: Any) -> str:
            m = by_name[rec.project]
            gh = _open_github_client(m, required=False)
            if gh is None:
                raise RuntimeError("no GitHub client")
            with gh:
                return merge_and_tell(
                    tenant_id=tenant,
                    rec=rec,
                    pr=pr,
                    verdict=verdict,
                    github=gh,
                    record_activity=append_activity,
                    notify=lambda subject, body: _send_to_tenant(tenant_id, subject, body),
                    set_notify_failed=lambda failed: save_keys(
                        tenant,
                        m.name,
                        {
                            "autonomy_notify_failed_at": datetime.now(tz=UTC).isoformat()
                            if failed
                            else None
                        },
                    ),
                    reservation_store=merge_slots,
                    daily_cap=m.autonomy_daily_cap,
                    stop_check=_stop_check(rec, verdict),
                    recheck=_recheck(gh, rec, pr.head_sha),
                )

        def _ask_owner(rec: Any, pr: Any, verdict: Any) -> None:
            # Beta design rule 4: a merge-ready PR left for the owner is a
            # question the sweep emails, reminds and shows in HQ. PR-A3:
            # the readiness/changes-requested prerequisites live in
            # ``surface_merge_ask`` — when one fails, no ready ask is
            # filed and the precise failed prerequisite is recorded on
            # the run record instead of a generic or silently absent ask.
            from minions.questions.merge_ask import surface_merge_ask
            from minions.questions.store_factory import make_question_store

            failed = [g for g in verdict.failed if g.name not in ("ci", "reviewers_on_sha")]
            why = failed[0].detail if failed else None

            def _comment(number: int, body: str) -> None:
                gh = _open_github_client(by_name[rec.project], required=False)
                if gh is None:
                    raise RuntimeError("no GitHub client")
                with gh:
                    gh.comment_on_pull_request(number=number, body=body)

            surface_merge_ask(
                rec,
                pr,
                verdict,
                store=make_question_store(QUESTIONS_PATH),
                comment=_comment,
                why_not_crew=_merge_ask_reason(why),
            )

        from minions.questions.store_factory import make_question_store as _mqs
        from minions.scheduled.pr_review_loop import held_pr, held_scopes

        # Read once per pass: a live question about a PR holds its merge (D2).
        # A question about its whole sprint doesn't (see held_pr).
        held_now = held_scopes(_mqs(QUESTIONS_PATH))
        shadow = shadow_pass(
            tenant_id=tenant,
            records=[r for r in runs.list_all() if r.tenant_id == tenant and r.project in by_name],
            open_github=lambda p: _open_github_client(by_name[p], required=False),
            planner_risk=_risk,
            save=runs.update,
            record_activity=append_activity,
            mode=autonomy_mode(),
            budget_ok=lambda p: _budget_ok(by_name[p]),
            consent=_consent,
            notifier_verified=lambda p: notifier_proven(by_name[p]),
            frozen=lambda p: by_name[p].autonomy_frozen_at is not None,
            notify_failed=lambda p: by_name[p].autonomy_notify_failed_at is not None,
            merges_today=_merges_today,
            daily_cap=lambda p: by_name[p].autonomy_daily_cap,
            planned_files=_planned,
            planned_work_order=_planned_work_order,
            api_diff=_api_diff,
            act=_act,
            merge_permit=_merge_permit,
            ask_owner=_ask_owner,
            held=lambda rec: held_pr(held_now, rec),
        )
        notify = lambda subject, body: _send_to_tenant(tenant_id, subject, body)  # noqa: E731

        def _set_failed(project: str) -> Any:
            return lambda failed: save_keys(
                tenant,
                project,
                {"autonomy_notify_failed_at": datetime.now(tz=UTC).isoformat() if failed else None},
            )

        def _freeze(project: str, reason: str) -> None:
            save_keys(
                tenant,
                project,
                {
                    "autonomy_frozen_at": datetime.now(tz=UTC).isoformat(),
                    "autonomy_frozen_reason": reason,
                },
            )

        def _queue_resolution(rec: Any, risk: str) -> None:
            from minions.models.decision import Decision, DecisionStatus, DecisionType

            _store().save(
                Decision(
                    project=rec.project,
                    tenant_id=tenant,
                    type=DecisionType.BUG,
                    summary=f"Resolve the merge conflict on PR #{rec.pr_number}",
                    rationale=(
                        f"{rec.pr_url} conflicts with its base. Low risk, so the crew "
                        "resolves it in place on the PR's own branch."
                    ),
                    diff_or_plan=(
                        "Merge the base branch into the PR branch, resolve the conflict "
                        "markers and keep the PR's intent. Push to the same branch."
                    ),
                    risk="low",
                    proposer_role="conflict_resolution",
                    proposer_agent_id=f"conflict_resolution@{rec.project}",
                    proposer_display_name="Conflict resolver",
                    status=DecisionStatus.APPROVED,
                    priority="p2",
                    expedited=True,
                    requested_by_role="autonomy",
                    resolved_reason="autonomous: low-risk conflict, owner consented",
                    resolved_at=datetime.now(tz=UTC),
                    **{
                        "existing_pr_number": rec.pr_number,
                        "existing_pr_branch": rec.branch_name,
                        "conflict_resolution": True,
                    },
                )
            )

        open_prs = [
            r
            for r in runs.list_all()
            if r.tenant_id == tenant and r.project in by_name and r.pr_state in (None, "open")
        ]
        conflicts = {"resolve": 0, "would_resolve": 0, "left_for_owner": 0, "errors": 0}
        for name in sorted({r.project for r in open_prs}):
            got_c = handle_conflicts(
                tenant_id=tenant,
                records=[r for r in open_prs if r.project == name],
                open_github=lambda p: _open_github_client(by_name[p], required=False),
                mode=autonomy_mode(),
                planner_risk=_risk,
                consent=_consent,
                frozen=lambda p: by_name[p].autonomy_frozen_at is not None,
                planned_files=_planned,
                planned_work_order=_planned_work_order,
                api_diff=_api_diff,
                operator_commits=lambda gh, branch: _operator_commits(gh, branch),
                queue_resolution=_queue_resolution,
                resolution_pending=lambda rec: conflict_resolution_pending(
                    _store().list_all(), project=rec.project, pr_number=rec.pr_number
                ),
                resolution_executed=lambda rec: conflict_resolution_executed(
                    _store().list_all(), project=rec.project, pr_number=rec.pr_number
                ),
                prior_entries=activity.read_events(
                    ["autonomous_action"], project=name, tenant_id=tenant
                ),
                save=runs.update,
                record_activity=append_activity,
                notify=notify,
                set_notify_failed=_set_failed(name),
            )
            for k, v in got_c.items():
                conflicts[k] = conflicts.get(k, 0) + v

        watched = {"green": 0, "red": 0, "waiting": 0, "unknown": 0}
        for name, m in by_name.items():
            got = watch_merges(
                events=activity.read_events(["autonomous_action"], project=name, tenant_id=tenant),
                open_github=lambda p: _open_github_client(by_name[p], required=False),
                record_activity=append_activity,
                freeze=_freeze,
                notify=notify,
                set_notify_failed=_set_failed(m.name),
            )
            for k, v in got.items():
                watched[k] += v

        # dossier-at-onboarding D5: the owner's dossier decisions. Merges only
        # an approved PR on its asked-about head that changes only the dossier.
        from collections import Counter

        from minions.dossiers.store_factory import make_dossier_store
        from minions.scheduled.pr_review_loop import sweep_dossier_prs

        dossier_outcomes = sweep_dossier_prs(
            [d for d in _store().list_all() if d.tenant_id == tenant and d.project in by_name],
            open_github=lambda p: _open_github_client(by_name[p], required=False),
            decision_store=_store(),
            dossier_store=make_dossier_store(DOSSIER_DRAFTS_PATH),
            notifier=_notifier(),
            frozen=lambda p: by_name[p].autonomy_frozen_at is not None,
        )
        dossiers = dict(Counter(o.action for o in dossier_outcomes))
        return (
            f"reviewed {len(loop.outcomes)} PR(s), assigned {loop.assigned}, "
            f"reviewed {loop.reviewed}; repairs queued {repair_counts['dispatched']}, "
            f"waiting {repair_counts['leased']}, escalated {repair_counts['escalated']}, "
            f"parked {repair_counts['parked']}; "
            f"rulings applied {sum(1 for r in rulings if r.status == 'applied')}; "
            f"autonomy ({autonomy_mode()}): {shadow.line()}; "
            f"conflicts {conflicts}; post-merge {watched}; dossiers {dossiers}"
        )

    from minions.startup.gate import filter_projects, gate_handler

    def _execute_projects(tenant_id: UUID) -> list[str]:
        # beta-startup-lifecycle S-2: the execute sweep skips a project the
        # startup gate holds, by name; its siblings are untouched.
        return filter_projects(tenant_id, _tenant_projects(tenant_id), "execute_approved")

    raw_handlers = {
        JobKind.PR_REVIEW: make_pr_review_handler(review=_pr_review),
        JobKind.WEEKLY_PLANNING: make_planning_handler(
            run_planning=_plan,
            pending_proposal=pending_sprint_proposal,
            already_planned=planned_by_job,
            in_flight=in_flight_sprint,
            initial_analysis_pending=lambda tenant_id, project: initial_analysis_pending(
                store, tenant_id, project
            ),
            lock=tenant_planning_lock,
        ),
        JobKind.SCRUM: make_scrum_handler(run_scrum=_scrum),
        JobKind.EXECUTE_APPROVED: make_execute_handler(
            tenant_projects=_execute_projects, execute=_execute, lock=tenant_execute_lock
        ),
        JobKind.PR_SYNC: make_pr_sync_handler(sync=_sync),
        JobKind.PROPOSAL_CHECK: make_proposal_check_handler(
            check=_proposal_check,
            has_pending=_has_pending_proposal,
            catch_up=_knowledge_catch_up,
        ),
        JobKind.SPRINT_CLOSE: make_sprint_close_handler(run=_sprint_close),
        JobKind.PROGRESS_SUMMARY: make_progress_summary_handler(run=_progress_summary),
        JobKind.SITE_SENTRY: make_site_sentry_handler(
            run=_site_sentry, run_deploy=_site_deploy_check
        ),
        JobKind.PO_JUDGMENT: make_po_judgment_handler(run=_po_judgment),
        JobKind.INITIATIVE: make_initiative_handler(run=_initiative),
        JobKind.DOSSIER_ANALYSIS: make_dossier_analysis_handler(run=_dossier_analysis),
        # #178 D4: a war room re-plans while its sprint is still in flight
        # (the planner is told what's in flight), but never over a pending
        # proposal.
        JobKind.WAR_ROOM_REPLAN: make_planning_handler(
            run_planning=_plan,
            pending_proposal=pending_sprint_proposal,
            already_planned=planned_by_job,
            in_flight=None,
            lock=tenant_planning_lock,
        ),
    }
    deps = WorkerDeps(
        store=store,
        # beta-startup-lifecycle S-2: a project-scoped job is checked again
        # where it executes; a held job finishes without running.
        handlers={kind: gate_handler(kind, h) for kind, h in raw_handlers.items()},
        materialize=lambda now: materialize_jobs(store, load_scheduler_inputs(), now),
        record_activity=append_activity,
        notifier=_notifier(),
        allow_forced_errors=allow_forced_errors
        or os.environ.get("MINIONS_ALLOW_FORCED_JOB_ERRORS") == "1",
        run_store=make_run_store(),
    )

    while True:
        report = run_worker_once(deps, worker_id=name, max_seconds=max_seconds)
        if report.materialize_error:
            rprint(f"[yellow]Scheduler error:[/yellow] {report.materialize_error}")
        for r in report.results:
            colour = {"succeeded": "green", "retrying": "yellow", "dead": "red"}.get(
                r.status, "dim"
            )
            rprint(
                f"  [{colour}]{r.status}[/{colour}] {r.kind.value} "
                f"{r.project or r.tenant_id}" + (f" — {r.detail}" if r.detail else "")
            )
        rprint(
            f"[bold]Worker {name}[/bold]: {len(report.results)} job(s), "
            f"{report.reaped} reaped"
            + (" (time budget reached)" if report.stopped_for_time else "")
        )
        _run_incident_sweep(incident_repo)
        if diagnose_incidents:
            _run_incident_diagnosis(incident_repo)
        if fix_incidents:
            _run_incident_fixes(incident_repo)
        if question_sweep:
            _run_question_sweep()
        _run_war_room_sweep()
        if once:
            return
        _time.sleep(poll_seconds)


def _run_incident_sweep(incident_repo: str | None = None) -> None:
    """Notice repeating failures after each worker pass (self-healing-ops D1),
    and with ``incident_repo`` keep each incident's public issue current (D4).

    Never raises: a broken sweep must not stop jobs from draining. Its own
    health is watched separately (D1b).
    """
    from datetime import UTC, datetime

    from minions.activity import append as append_activity
    from minions.incidents.sweep import sweep_incidents

    def _email(subject: str, body: str) -> None:
        _notifier().notify_text(subject=subject, body=body)

    now = datetime.now(tz=UTC)
    try:
        report = sweep_incidents(
            now,
            notify=_email,
            record=append_activity,
            tracker=_incident_tracker(incident_repo),
        )
    except Exception as e:  # noqa: BLE001 - logged; the worker keeps draining
        rprint(f"[yellow]Incident sweep failed:[/yellow] {type(e).__name__}: {e}")
        _sweep_heartbeat(now, f"{type(e).__name__}: {e}")
        return
    if report is not None:  # None: another run holds the lock and writes its own
        _sweep_heartbeat(now, None)
    if report is None:
        rprint("[dim]Incident sweep: another run holds the lock[/dim]")
    elif report.changed:
        rprint(
            f"[bold]Incidents[/bold]: {len(report.opened)} opened, "
            f"{len(report.updated)} updated, {len(report.regressed)} regressed, "
            f"{len(report.resolved)} resolved"
        )
    if report is not None and report.lessons:
        rprint(f"[bold]Incident lessons[/bold]: {len(report.lessons)} recorded")
    if report is not None and report.issues is not None:
        issues = report.issues
        if issues.filed or issues.commented or issues.failed:
            rprint(
                f"[bold]Incident issues[/bold]: {len(issues.filed)} filed, "
                f"{len(issues.commented)} updated, {len(issues.failed)} failed"
            )


def _question_send(tenant_id: str, subject: str, body: str) -> None:
    """Question email: the founder's go to the operator; a tenant's only ever
    to that tenant's own owner."""
    if tenant_id == (os.environ.get("MINIONS_FOUNDER_TENANT_ID") or ""):
        _notifier().notify_text(subject=subject, body=body)
    else:
        _send_to_tenant(tenant_id, subject, body)


def _queue_judgment(tenant_id: str, question: Any) -> None:
    """Queue the PO's judged meeting for one question (question-deadlines D4)."""
    from datetime import UTC, datetime
    from uuid import UUID

    from minions.jobs.models import Job, JobKind, po_judgment_key
    from minions.jobs.store_factory import make_job_store

    make_job_store().enqueue(
        Job(
            tenant_id=UUID(tenant_id),
            project=question.project,
            kind=JobKind.PO_JUDGMENT,
            run_at=datetime.now(tz=UTC),
            dedupe_key=po_judgment_key(tenant_id, question.id, question.authority or "po"),
            payload={"question_id": str(question.id)},
        )
    )


def _question_outcomes(manifest: Manifest) -> list[Any]:
    """Settled questions for one project, read with its own tenant id
    (question-deadlines D5b). The founder's projects carry none, so they use
    MINIONS_FOUNDER_TENANT_ID; without it there is nothing safe to read."""
    from minions.db.connection import has_database_url
    from minions.questions.outcomes import read_outcomes

    tenant = manifest.tenant_id or os.environ.get("MINIONS_FOUNDER_TENANT_ID")
    if not tenant or not has_database_url():
        return []
    outcomes = read_outcomes(str(tenant), manifest.name)
    # PR 5 task 4 execution guard: a settled question whose approval-time
    # facts changed (e.g. its PR merged after the crew decided) is
    # re-asked, never planned on. Guard failures are loud, never silent.
    try:
        from minions.crews.engineer_runs_store_factory import make_engineer_runs_store
        from minions.questions import make_question_store
        from minions.questions.service import guard_settled_questions

        outcomes = guard_settled_questions(
            outcomes,
            store=make_question_store(QUESTIONS_PATH),
            runs=make_engineer_runs_store(ENGINEER_RUNS_PATH),
            decisions=_store(),
        )
    except Exception as e:  # noqa: BLE001 — planning continues, but never silently
        rprint(
            f"[yellow]question approval guard failed for {manifest.name}: {e!r} "
            "— settled questions were NOT re-checked this pass[/yellow]"
        )
    return outcomes


_CORRECTION_SOURCE = "question_override"
_PATTERN_SOURCE = "question_decision"


def _question_learning(tenant_id: str, question: Any, kind: str) -> None:
    """The PO's learning note from one meeting outcome (question-deadlines
    D5b), written under the question's own tenant."""
    from minions.db.connection import tenant_scope
    from minions.learning.store_factory import make_agent_learning_store
    from minions.models.learning import AgentLearningRecord
    from minions.questions.judgment import correction_fact, pattern_fact

    correction = kind == "correction"
    record = AgentLearningRecord(
        agent_id=f"product_owner@{question.project}",
        role="product_owner",
        project=question.project,
        kind="preference" if correction else "product",
        fact=correction_fact(question) if correction else pattern_fact(question),
        source_type=_CORRECTION_SOURCE if correction else _PATTERN_SOURCE,
        source_id=str(question.id),
        confidence="high" if correction else "medium",
    )
    with tenant_scope(tenant_id):
        make_agent_learning_store(AGENT_LEARNING_PATH).save(record)


def _question_corrections(question: Any) -> list[str]:
    """The owner's past overrides in this project, newest first. Runs inside
    the job's tenant scope."""
    from minions.learning.store_factory import make_agent_learning_store

    try:
        records = make_agent_learning_store(AGENT_LEARNING_PATH).list_relevant(
            role="product_owner", project=question.project, kind="preference", limit=200,
            include_global=False,
        )  # fmt: skip
    except Exception:  # noqa: BLE001 - learning is best-effort
        return []
    mine = [r for r in records if r.source_type == _CORRECTION_SOURCE]
    mine.sort(key=lambda r: r.created_at, reverse=True)
    return [r.fact for r in mine[:10]]


def _po_judgment(tenant_id: Any, question_id: str) -> str:
    """Run one judged meeting inside the job's tenant scope (D4)."""
    from datetime import UTC, datetime

    from minions.crews.engineer_runs_store_factory import make_engineer_runs_store
    from minions.questions import make_question_store
    from minions.questions.judgment import (
        JudgmentDeps,
        free_tier_allowed,
        project_state,
        run_judgment,
        seat_call,
        spent_today_sql,
        transcript_recorder,
        worst_case_usd,
    )

    tid = str(tenant_id)
    founder = tid == (os.environ.get("MINIONS_FOUNDER_TENANT_ID") or "")
    store = make_question_store(QUESTIONS_PATH)
    q = store.get(question_id)
    project = q.project if q is not None else ""

    def _settings_for(question: Any) -> Any:
        """The question project's *saved* settings, or None. Best-effort:
        any load failure reads as no settings, so the PO meeting's gate
        stop stands exactly as before (fail-closed, never derived)."""
        try:
            from minions.settings.store_factory import make_settings_store

            stored = make_settings_store().get(tid, question.project)
            return stored.settings if stored is not None else None
        except Exception:  # noqa: BLE001 - settings are best-effort here
            return None

    def _owner_deadline() -> Any:
        """The escalation deadline scaled to this project's sprint
        cadence (settings -> manifest -> 168h, via the window resolver),
        or None when the cadence cannot be resolved at all — the caller
        then leaves JudgmentDeps' 96h default standing."""
        try:
            from datetime import timedelta

            from minions.config.portfolio_per_tenant import load_tenant_manifests
            from minions.questions.judgment import escalation_deadline
            from minions.sprints.window import effective_cadence_hours

            manifest = load_tenant_manifests().get(f"{tid}:{project}") if project else None
            settings = _settings_for(q) if q is not None else None
            hours = effective_cadence_hours(manifest, settings=settings)
            return escalation_deadline(timedelta(hours=hours))
        except Exception:  # noqa: BLE001 - resolution failure keeps the default
            return None

    def _state(question: Any) -> str:
        try:
            runs = make_engineer_runs_store(ENGINEER_RUNS_PATH).list_by_project(question.project)
        except Exception:  # noqa: BLE001 - state is best-effort
            runs = []
        try:
            decisions = _store().list_all()
        except Exception:  # noqa: BLE001
            decisions = []
        return project_state(
            question, tenant_id=tid, questions=store.list_all(), decisions=decisions, runs=runs
        )

    _deadline = _owner_deadline()
    deps = JudgmentDeps(
        get=store.get,
        save=store.save,
        state_for=_state,
        call=seat_call(
            tenant_id=tid,
            project=project,
            question_id=question_id,
            allow_free=free_tier_allowed(founder),
        ),  # fmt: skip
        worst_case_usd=worst_case_usd,
        spent_today=spent_today_sql,
        send=lambda subject, body: _question_send(tid, subject, body),
        record_turns=transcript_recorder(tid),
        corrections_for=_question_corrections,
        runs_for=lambda q: make_engineer_runs_store(ENGINEER_RUNS_PATH),
        record_lead_decision=_lead_decision_recorder(tid, question_id),
        settings_for=_settings_for,
        **({"owner_deadline": _deadline} if _deadline is not None else {}),
    )
    return run_judgment(question_id, deps=deps, now=datetime.now(tz=UTC))


def _lead_decision_recorder(tenant_id: str, question_id: str) -> Any:
    """Emit a PO ruling onto its sprint's lead record (crew-lead-loop
    task 1, D18). Best-effort: a question with no sprint Decision
    records nothing, and the lead sweep derives the ruling from the
    question record either way."""

    def record(decision_event: Any) -> Any:
        from minions import activity
        from minions.questions import make_question_store
        from minions.sprint_audit.lead import append_decision_entry

        q = make_question_store(QUESTIONS_PATH).get(question_id)
        if q is None or q.related_decision_id is None:
            return None
        sprint = _store().get(q.related_decision_id)
        history = [
            e
            for e in activity.read_events(["sprint_lead"])
            if e.decision_id == str(q.related_decision_id)
        ]
        return append_decision_entry(
            record=activity.append,
            history=history,
            tenant_id=tenant_id,
            project=q.project,
            decision_id=q.related_decision_id,
            sprint_number=sprint.sprint_number if sprint is not None else None,
            decision_event=decision_event,
        )

    return record


def _run_question_sweep() -> None:
    """Question deadlines after each worker pass (question-deadlines D2).

    Never raises: a broken sweep must not stop jobs from draining.
    """
    from datetime import UTC, datetime
    from uuid import UUID

    from minions.activity import append as append_activity
    from minions.questions.sweep import github_pr_state, sweep_questions

    decisions = _store()

    def _decision_state(decision_id: UUID) -> str | None:
        d = decisions.get(decision_id)
        return d.status.value if d is not None else None

    try:
        token: str | None = get_github_token(validate=False)
    except Exception:  # noqa: BLE001 - without a token PR states are unknown, never moot
        token = None
    try:
        report = sweep_questions(
            datetime.now(tz=UTC),
            pr_state=github_pr_state(token),
            decision_state=_decision_state,
            send=_question_send,
            record=append_activity,
            queue_judgment=_queue_judgment,
            learn=_question_learning,
        )
    except Exception as e:  # noqa: BLE001 - logged; the worker keeps draining
        rprint(f"[yellow]Question sweep failed:[/yellow] {type(e).__name__}: {e}")
        return
    if report is None or not (report.changed or report.errors or report.judgment_due):
        return
    rprint(
        f"[bold]Questions[/bold]: {len(report.withdrawn)} withdrawn, {len(report.asked)} asked, "
        f"{len(report.nudged)} reminded, {len(report.dropped)} dropped, "
        f"{len(report.judgment_due)} due for the PO, {report.emails} email(s)"
    )
    for err in report.errors:
        rprint(f"  [yellow]{err}[/yellow]")


def _enqueue_war_room_replan(room: Any, job_project: str, reason: str) -> None:
    """Queue a war-room re-plan (#178 D4); the hourly dedupe key makes a
    second trigger in the same hour a no-op."""
    from datetime import UTC, datetime
    from uuid import UUID

    from minions.jobs.models import Job, JobKind, war_room_replan_key
    from minions.jobs.store_factory import make_job_store

    now = datetime.now(tz=UTC)
    make_job_store().enqueue(
        Job(
            tenant_id=UUID(str(room.tenant_id)),
            project=job_project,
            kind=JobKind.WAR_ROOM_REPLAN,
            run_at=now,
            dedupe_key=war_room_replan_key(room.tenant_id, job_project, now),
            payload={"source": "war_room", "war_room_id": str(room.id), "reason": reason},
            created_at=now,
        )
    )


def _run_war_room_sweep() -> None:
    """War room cadence after each worker pass (#178 D4). Never raises."""
    from datetime import UTC, datetime

    from minions.war_room.sweep import sweep_war_rooms

    try:
        report = sweep_war_rooms(
            datetime.now(tz=UTC),
            send=_question_send,
            enqueue_replan=_enqueue_war_room_replan,
            founder_tenant_id=os.environ.get("MINIONS_FOUNDER_TENANT_ID") or None,
        )
    except Exception as e:  # noqa: BLE001 - logged; the worker keeps draining
        rprint(f"[yellow]War room sweep failed:[/yellow] {type(e).__name__}: {e}")
        return
    if report is None or not (report.changed or report.errors):
        return
    rprint(
        f"[bold]War rooms[/bold]: {len(report.ended)} ended, {len(report.escalated)} blocker(s) "
        f"escalated, {len(report.replans)} re-plan(s), {len(report.digests)} digest(s)"
    )
    for err in report.errors:
        rprint(f"  [yellow]{err}[/yellow]")


def _run_incident_diagnosis(repo: str | None) -> None:
    """Diagnose at most one open incident (self-healing-ops D5). Never raises."""
    from datetime import UTC, datetime, timedelta

    from minions.incidents.diagnosis import (
        Deps,
        code_root,
        diagnose_next,
        github_candidates,
        principal_call,
    )
    from minions.incidents.store_factory import make_diagnosis_store, make_incident_store

    if not repo:
        rprint("[yellow]--diagnose-incidents needs --incident-repo; skipped[/yellow]")
        return

    def _email(subject: str, body: str) -> None:
        _notifier().notify_text(subject=subject, body=body)

    try:
        now = datetime.now(tz=UTC)
        call, model = principal_call()
        rec = diagnose_next(
            incidents=make_incident_store().list_recent(now - timedelta(days=30)),
            store=make_diagnosis_store(),
            deps=Deps(
                call=call,
                model=model,
                candidates=github_candidates(repo, get_github_token()),
                code_root=code_root(),
                known=_known_identifiers(),
            ),
            now=now,
            notify=_email,
        )
    except Exception as e:  # noqa: BLE001 - diagnosis is best-effort; jobs keep draining
        rprint(f"[yellow]Incident diagnosis failed:[/yellow] {type(e).__name__}: {e}")
        return
    if rec is not None:
        rprint(
            f"[bold]Incident diagnosis[/bold]: {rec.incident_id} -> {rec.state} "
            f"(attempt {rec.attempts}, ${rec.cost_usd:.2f} reserved)"
        )


def _run_incident_fixes(repo: str | None) -> None:
    """Propose fixes for diagnosed incidents and run at most one approved fix
    (self-healing-ops D6). Never raises."""
    from datetime import UTC, datetime, timedelta

    from minions.approval.service import submit_for_approval
    from minions.approval.store import DecisionStore
    from minions.incidents.fix import (
        FixDeps,
        engineer_call,
        engineer_open_pr,
        fix_next,
        propose_fixes,
        sandbox_tests,
    )
    from minions.incidents.store_factory import (
        make_diagnosis_store,
        make_fix_store,
        make_incident_store,
    )

    if not repo:
        rprint("[yellow]--fix-incidents needs --incident-repo; skipped[/yellow]")
        return

    def _email(subject: str, body: str) -> None:
        _notifier().notify_text(subject=subject, body=body)

    try:
        now = datetime.now(tz=UTC)
        incidents = make_incident_store().list_recent(now - timedelta(days=30))
        diagnoses, fixes = make_diagnosis_store(), make_fix_store()
        decisions = _store()
        notifier = _notifier()
        proposed = propose_fixes(
            incidents=incidents,
            diagnoses=diagnoses,
            fixes=fixes,
            submit=lambda d: submit_for_approval(
                d, store=cast(DecisionStore, decisions), notifier=notifier
            ),
            now=now,
            notify=_email,
        )
        if proposed:
            rprint(f"[bold]Incident fixes[/bold]: {len(proposed)} proposed for approval")
        if not fixes.pending():
            return
        call, model = engineer_call()
        token = get_github_token()
        rec = fix_next(
            incidents=incidents,
            diagnoses=diagnoses,
            fixes=fixes,
            get_decision=decisions.get,
            deps=FixDeps(
                call=call,
                model=model,
                repo_root=Path.cwd(),
                run_tests=sandbox_tests(Path.cwd()),
                open_pr=engineer_open_pr(repo, token, decisions.save),
                known=_known_identifiers(),
            ),
            now=now,
            notify=_email,
        )
    except Exception as e:  # noqa: BLE001 - fixes are best-effort; jobs keep draining
        rprint(f"[yellow]Incident fixes failed:[/yellow] {type(e).__name__}: {e}")
        return
    if rec is not None:
        rprint(
            f"[bold]Incident fix[/bold]: {rec.incident_id} -> {rec.state}"
            + (f" (PR #{rec.pr_number})" if rec.pr_number else "")
        )


def _known_identifiers() -> list[str]:
    """Every tenant's identifiers, replaced before evidence reaches a model."""
    from minions.incidents.sweep import read_tenant_projects

    try:
        _, known = read_tenant_projects()
    except Exception as e:  # noqa: BLE001 - the per-impact tenant and project still go
        rprint(f"[yellow]Tenant identifiers unavailable:[/yellow] {type(e).__name__}: {e}")
        return []
    return sorted({k for ids in known.values() for k in ids})


def _incident_tracker(repo: str | None) -> IssueTracker | None:
    """The public issue tracker, or None when off or without a token."""
    if not repo:
        return None
    from minions.incidents.issue import GitHubIssueTracker

    try:
        return GitHubIssueTracker(repo, get_github_token())
    except Exception as e:  # noqa: BLE001 - issues are best-effort; the sweep still runs
        rprint(f"[yellow]Incident issues off this run:[/yellow] {type(e).__name__}: {e}")
        return None


def _sweep_heartbeat(now: _dt.datetime, error: str | None) -> None:
    """Tell the watchdog the sweep ran (D1b). Never raises."""
    from minions.incidents.watchdog import SWEEP, record_heartbeat

    try:
        record_heartbeat(SWEEP, now, error)
    except Exception as e:  # noqa: BLE001 - the watchdog notices a missing heartbeat
        rprint(f"[yellow]Sweep heartbeat failed:[/yellow] {type(e).__name__}: {e}")


@cron_app.command("ops-watchdog")
def cron_ops_watchdog() -> None:
    """Email the operator when the incident sweep or the job queue has stalled.

    Read-only apart from its own heartbeat row; no LLM calls. The hourly
    founder cron runs ``python -m minions.incidents.watchdog`` (the same
    check) so it doesn't need the crews installed.
    """
    from minions.incidents.watchdog import main as watchdog_main

    raise typer.Exit(watchdog_main())


@app.command("execute-approved-tenant")
def execute_approved_tenant(
    tenant_id: str | None = typer.Option(None, "--tenant", help="Tenant UUID to sweep."),
    all_tenants: bool = typer.Option(
        False, "--all-tenants", help="Sweep every tenant (the hourly backstop)."
    ),
    max_runs: int = typer.Option(5, "--max-runs", help="Engineer-run cap per tenant."),
) -> None:
    """Tenant-scoped execute-approved sweep, plus a PR-state re-sync.

    ``--tenant``: dispatched by the web app right when a tenant approves a
    decision (see web/app/api/decisions/[id]/approve/route.ts), so their
    draft PR appears within a couple of minutes.

    ``--all-tenants``: the hourly backstop (issue #197). It picks up any
    approval whose dispatch failed or was lost, because the org repo's
    Mon/Wed/Fri execute sweeps are founder-only.
    """
    from minions.agents.memory_store_factory import make_agent_memory_store
    from minions.crews.engineer_runs_store_factory import make_engineer_runs_store
    from minions.dossiers.store_factory import make_dossier_store
    from minions.models.manifest import load_active_manifests
    from minions.questions.store_factory import make_question_store
    from minions.scheduled import run_execute_approved
    from minions.scheduled.tenant_execute import list_tenant_projects, run_tenant_execute_sweep
    from minions.sync import sync_pr_status
    from minions.tasks.store_factory import make_task_store

    if (tenant_id is None) == (not all_tenants):
        rprint("[red]Pass exactly one of --tenant <uuid> or --all-tenants.[/red]")
        raise typer.Exit(2)

    _apply_pending_migrations()

    tenant_projects = list_tenant_projects(tenant_id)
    if tenant_id is not None and not tenant_projects:
        rprint(
            f"[yellow]Tenant {tenant_id} has no tenant_projects rows — nothing to execute.[/yellow]"
        )
        raise typer.Exit(1)
    if not tenant_projects:
        rprint("[dim]No tenant projects — nothing to sweep.[/dim]")
        return

    try:
        api_key = get_anthropic_api_key()
    except SecretNotFound as e:
        rprint(f"[red]Missing API key:[/red] {e}")
        raise typer.Exit(1) from e

    def _execute(projects: list[str]) -> ExecuteApprovedReport:
        return run_execute_approved(
            projects_dir=PROJECTS_DIR,
            store=_store(),
            engineer_runs_store=make_engineer_runs_store(ENGINEER_RUNS_PATH),
            open_github_client=_open_github_client,
            api_key=api_key,
            dry_run=False,
            cost_log_path=COST_LOG_PATH,
            max_runs=max_runs,
            task_store=make_task_store(TASKS_PATH),
            memory_store=make_agent_memory_store(AGENT_MEMORY_PATH),
            dossier_store=make_dossier_store(DOSSIER_DRAFTS_PATH),
            projects=projects,
            questions_store=make_question_store(QUESTIONS_PATH),
            alert_operator=_alert_operator,
        )

    def _sync_prs(tid: str) -> None:
        manifests = {
            key: m for key, m in load_active_manifests(PROJECTS_DIR).items() if m.tenant_id == tid
        }
        sync_pr_status(
            store=make_engineer_runs_store(ENGINEER_RUNS_PATH),  # type: ignore[arg-type]
            open_github_client=lambda m: _open_github_client(m, required=False),
            manifests=manifests,
            decision_store=_store(),  # type: ignore[arg-type]
        )

    sweep = run_tenant_execute_sweep(tenant_projects, execute=_execute, sync_prs=_sync_prs)
    for outcome in sweep.outcomes:
        if outcome.error:
            rprint(f"[red]Tenant {outcome.tenant_id} failed:[/red] {outcome.error}")
            continue
        report = outcome.report
        if report is None:
            continue
        rprint(
            f"\n[bold]Tenant execute-approved[/bold] {outcome.tenant_id} — "
            f"executed {report.executed}, skipped {report.skipped}{report.skip_breakdown()}, "
            f"throttled {report.throttled}, errored {report.errored}"
        )
        for o in report.outcomes:
            tag = "[green]✓[/green]" if o.status == "executed" else "[dim]⊘[/dim]"
            detail = f" — {o.reason}" if o.reason else ""
            rprint(
                f"  {tag} {o.project} — {o.status}" + (f" {o.pr_url}" if o.pr_url else "") + detail
            )
        if outcome.pr_sync_error:
            rprint(f"  [yellow]PR sync failed:[/yellow] {outcome.pr_sync_error}")
    if sweep.failed:
        raise typer.Exit(1)


@cron_app.command("daily")
def cron_daily(
    sweep_timeouts: bool = typer.Option(
        True,
        "--sweep-timeouts/--no-sweep-timeouts",
        help="Auto-reject pending decisions older than 72h (default on).",
    ),
    timeout_hours: float = typer.Option(
        72.0, "--timeout-hours", help="TTL for pending decisions before auto-reject."
    ),
) -> None:
    """Manually trigger the daily monitoring sweep (read-only profile + timeout sweep + PR sync + audit)."""
    from minions.audit.store_factory import make_audit_findings_store
    from minions.config.portfolio import load_portfolio_config
    from minions.crews.engineer_runs_store_factory import make_engineer_runs_store
    from minions.scheduled import run_daily_monitor

    api_key: str | None = None
    portfolio = None
    try:
        api_key = get_anthropic_api_key()
        portfolio = load_portfolio_config(CONFIG_PATH)
    except SecretNotFound:
        api_key = None  # PR sync still runs; only the auditor needs the key

    report = run_daily_monitor(
        projects_dir=PROJECTS_DIR,
        open_github_client=_open_github_client,
        store=_store() if sweep_timeouts else None,
        notifier=_notifier() if sweep_timeouts else None,
        timeout_hours=timeout_hours,
        engineer_runs_store=make_engineer_runs_store(ENGINEER_RUNS_PATH),
        audit_findings_store=make_audit_findings_store(AUDIT_FINDINGS_PATH) if api_key else None,
        api_key=api_key,
        portfolio=portfolio,
    )
    rprint(report.to_markdown())


@cron_app.command("discovery")
def cron_discovery(
    dry_run: bool = typer.Option(
        True,
        "--dry-run/--no-dry-run",
        help="Dry run skips LLM calls. Use --no-dry-run for real discovery runs.",
    ),
    force: bool = typer.Option(
        False, "--force", help="Run discovery for every project regardless of freshness."
    ),
    project: str | None = typer.Option(
        None, "--project", "-p", help="Limit the sweep to a single project (case-insensitive)."
    ),
) -> None:
    """Weekly discovery sweep — runs the discoverer across active projects."""
    from minions.dossiers.store_factory import make_dossier_store
    from minions.scheduled import run_discovery_sweep

    api_key: str | None = None
    if not dry_run:
        try:
            api_key = get_anthropic_api_key()
        except SecretNotFound as e:
            rprint(f"[red]Missing API key:[/red] {e}")
            raise typer.Exit(1) from e

    store = make_dossier_store(DOSSIER_DRAFTS_PATH)
    report = run_discovery_sweep(
        projects_dir=PROJECTS_DIR,
        dossier_store=store,
        api_key=api_key,
        dry_run=dry_run,
        force=force,
        cost_log_path=COST_LOG_PATH,
        projects=[project] if project else None,
        decision_store=_store(),
        notifier=_notifier(),
    )
    rprint(
        f"\n[bold]Discovery sweep[/bold] — "
        f"submitted {report.submitted}, skipped {report.skipped}, errored {report.errored}"
    )
    for o in report.outcomes:
        if o.status == "submitted":
            rprint(
                f"  [green]✓[/green] {o.project} — draft {(o.draft_id or '')[:8]} "
                f"at {(o.commit_sha or '')[:8]}"
            )
        elif o.status in ("skipped_fresh", "skipped_target_missing", "throttled"):
            rprint(f"  [yellow]⊘[/yellow] {o.project} — {o.reason}")
        else:
            rprint(f"  [red]✗[/red] {o.project} — {o.reason}")


@cron_app.command("crew-heartbeat")
def cron_crew_heartbeat() -> None:
    """Record availability check-ins for every configured crew role."""
    from minions.scheduled import run_crew_heartbeat

    report = run_crew_heartbeat(projects_dir=PROJECTS_DIR)
    rprint(
        f"\n[bold]Crew heartbeat[/bold] — checked_in {report.checked_in}, "
        f"errored {report.errored}, missed {report.missed}"
    )
    for o in report.outcomes:
        tag = "[green]✓[/green]" if o.status == "checked_in" else "[red]✗[/red]"
        label = o.project or o.scope
        line = f"  {tag} {label} — {len(o.roles)} role(s)"
        if o.error:
            line += f" — {o.error[:80]}"
        rprint(line)
    for ritual in report.missed_rituals:
        rprint(
            f"  [red]![/red] {ritual.project} — missed {ritual.ritual} "
            f"scheduled for {ritual.expected_at}"
        )


@cron_app.command("scrum")
def cron_scrum(
    dry_run: bool = typer.Option(
        False,
        "--dry-run/--no-dry-run",
        help="Dry run prints what would be recorded without writing Agile artifacts.",
    ),
) -> None:
    """Run the two-day Agile scrum ritual for every active project."""
    from minions.agile.store_factory import make_agile_store
    from minions.crews.engineer_runs_store_factory import make_engineer_runs_store
    from minions.questions.store_factory import make_question_store
    from minions.scheduled import run_scrum

    report = run_scrum(
        projects_dir=PROJECTS_DIR,
        store=_store(),
        engineer_runs_store=make_engineer_runs_store(ENGINEER_RUNS_PATH),
        agile_store=make_agile_store(AGILE_PATH),
        questions_store=make_question_store(QUESTIONS_PATH),
        dry_run=dry_run,
    )
    rprint(f"\n[bold]Scrum ritual[/bold] — recorded {report.recorded}, errored {report.errored}")
    for o in report.outcomes:
        tag = "[green]✓[/green]" if o.status == "recorded" else "[red]✗[/red]"
        line = f"  {tag} {o.project}"
        if o.ritual_id:
            line += f" ritual={o.ritual_id[:8]}"
        if o.blockers:
            line += f" blockers={len(o.blockers)}"
        if o.error:
            line += f" — {o.error[:80]}"
        rprint(line)


def _initiative_scorecard_lines() -> list[str]:
    """One line per project the crew did (or was stopped from) work on (#337)."""
    from minions.cost import read_log
    from minions.initiative.outcomes import scorecard
    from minions.initiative.store_factory import make_initiative_store
    from minions.war_room.priority import tenant_for

    store = make_initiative_store()
    costs = read_log()
    lines: list[str] = []
    for m in sorted(load_active_manifests(PROJECTS_DIR).values(), key=lambda m: m.name):
        tid = tenant_for(m.tenant_id)
        # A tenant's work goes to the tenant, not into the operator's digest.
        if tid is None or m.tenant_id is not None:
            continue
        card = scorecard(m.name, tid, store, costs)
        if not card.empty:
            lines.append(card.line())
    return lines


@cron_app.command("friday")
def cron_friday(
    send: bool = typer.Option(
        True, "--send/--no-send", help="Push the digest through the notifier."
    ),
    days: int = typer.Option(7, "--days", help="Window in days for the digest summary."),
) -> None:
    """Manually trigger the Friday weekly digest."""
    from minions.scheduled import run_friday_digest

    report = run_friday_digest(
        projects_dir=PROJECTS_DIR,
        store=_store(),
        notifier=_notifier(),
        week_window_days=days,
        open_github_client=_open_github_client,
        send=send,
        initiative_lines=_initiative_scorecard_lines,
    )
    rprint(
        f"\n[dim]Pending {report.pending} · approved {report.approved} · "
        f"rejected {report.rejected} · executed {report.executed}[/dim]"
    )
    rprint(report.body)


@cron_app.command("monthly")
def cron_monthly(
    dry_run: bool = typer.Option(True, "--dry-run/--no-dry-run", help="Dry run skips LLM calls."),
) -> None:
    """Manually trigger the monthly executive portfolio review."""
    from minions.agile.store_factory import make_agile_store
    from minions.audit.store_factory import make_audit_findings_store
    from minions.config.portfolio import load_portfolio_config
    from minions.crews.engineer_runs_store_factory import make_engineer_runs_store
    from minions.questions.store_factory import make_question_store
    from minions.scheduled import run_monthly_portfolio_review

    api_key: str | None = None
    if not dry_run:
        try:
            api_key = get_anthropic_api_key()
        except SecretNotFound as e:
            rprint(f"[red]Missing API key:[/red] {e}")
            raise typer.Exit(1) from e

    portfolio = load_portfolio_config(CONFIG_PATH)
    report = run_monthly_portfolio_review(
        projects_dir=PROJECTS_DIR,
        store=_store(),
        engineer_runs_store=make_engineer_runs_store(ENGINEER_RUNS_PATH),
        notifier=_notifier(),
        audit_findings_store=make_audit_findings_store(AUDIT_FINDINGS_PATH),
        questions_store=make_question_store(QUESTIONS_PATH),
        api_key=api_key,
        dry_run=dry_run,
        cost_log_path=COST_LOG_PATH,
        portfolio=portfolio,
        agile_store=make_agile_store(AGILE_PATH),
    )
    if report.status == "submitted":
        rprint(
            f"\n[bold]Monthly portfolio review[/bold] — submitted decision "
            f"{str(report.decision_id)[:8]} for {report.period} "
            f"({report.projects_count} project(s))"
        )
    else:
        rprint(f"\n[red]Monthly portfolio review failed:[/red] {report.error}")
        raise typer.Exit(1)


@cron_app.command("post-deploy-verify")
def cron_post_deploy_verify(
    dry_run: bool = typer.Option(
        True,
        "--dry-run/--no-dry-run",
        help="Dry run inspects state but never probes URLs or files revert decisions.",
    ),
    project: str | None = typer.Option(
        None,
        "--project",
        "-p",
        help="Limit the sweep to a single project (case-insensitive).",
    ),
) -> None:
    """Probe each project's deployed URL after merge; revert-Decision on failure.

    Walks every active project with deploy.target != "none", looks up
    the merged sha, runs deterministic HTTP probes against
    deploy.production_url + each deploy.health_checks path + the first
    N <img src> URLs on the home page. On any failure files a
    risk=high revert Decision (deduped per sha).
    """
    from minions.crews.engineer_runs_store_factory import make_engineer_runs_store
    from minions.deployments.store_factory import make_deployment_store
    from minions.scheduled.post_deploy_verify import run_post_deploy_verify
    from minions.tasks.store_factory import make_task_store

    report = run_post_deploy_verify(
        projects_dir=PROJECTS_DIR,
        deployment_store=make_deployment_store(DEPLOYMENTS_PATH),
        decision_store=_store(),
        notifier=_notifier(),
        # required=False (Dot #747 point 3): a revoked installation for
        # one project must degrade to read-unverified for that project,
        # never abort the whole sweep with typer.Exit.
        open_github_client=lambda m: _open_github_client(m, required=False),
        dry_run=dry_run,
        projects=[project] if project else None,
        # work-orders-plan-gate task 7: re-run merged work orders' checks
        # on main (skipped by the sweep itself on dry runs).
        runs_store=make_engineer_runs_store(ENGINEER_RUNS_PATH),
        task_store=make_task_store(TASKS_PATH),
    )
    rprint(
        f"\n[bold]Post-deploy verify[/bold] — "
        f"healthy {report.healthy}, unhealthy {report.unhealthy}, "
        f"errored {sum(1 for o in report.outcomes if o.status == 'error')}"
    )
    for o in report.outcomes:
        icon = {
            "healthy": "[green]✓[/green]",
            "unhealthy": "[red]✗[/red]",
            "failed": "[red]✗[/red]",
            "abandoned": "[yellow]⊘[/yellow]",
            "skipped": "[dim]·[/dim]",
            "error": "[red]✗[/red]",
        }.get(o.status, "?")
        details = f"{o.failed_probes}/{o.total_probes} probes failed" if o.total_probes else ""
        revert = f"  revert={o.revert_decision_id[:8]}" if o.revert_decision_id else ""
        rprint(
            f"  {icon} {o.project} sha={(o.merge_sha or '?')[:8]} "
            f"{details}{revert}  ({o.reason or o.status})"
        )


def _initiative_run(
    manifests: list[Manifest], *, ask: bool, dry_run: bool, tree: bool = False
) -> InitiativeReport:
    """Build the real dependencies and run crew initiative (#337)."""
    from datetime import datetime

    from minions.crews.engineer_runs_store_factory import make_engineer_runs_store
    from minions.dossiers.store_factory import make_dossier_store
    from minions.initiative.capacity import gather
    from minions.initiative.collect import CollectContext
    from minions.initiative.collectors import DEFAULT_COLLECTORS
    from minions.initiative.outcomes import OutcomeDeps, track_project
    from minions.initiative.readers import (
        dossier_reader,
        health_samples_reader,
        learning_facts_reader,
    )
    from minions.initiative.run import run_initiative
    from minions.initiative.store_factory import make_initiative_store
    from minions.initiative.triage import model_for_role, role_call
    from minions.lanes.store_factory import make_lane_sweep_store
    from minions.learning.store_factory import make_agent_learning_store
    from minions.models.learning import AgentLearningRecord
    from minions.tasks.store_factory import make_task_store
    from minions.war_room.priority import tenant_for

    initiative_store = make_initiative_store()
    decisions = _store()
    tasks = make_task_store(TASKS_PATH)
    runs = make_engineer_runs_store(ENGINEER_RUNS_PATH)
    dossiers = make_dossier_store(DOSSIER_DRAFTS_PATH)
    api_key = get_anthropic_api_key() if ask else ""

    def context_for(m: Manifest, tid: str) -> CollectContext:
        repo_root = None
        if tree:
            from minions.working_tree import resolve_working_tree

            repo_root = resolve_working_tree(m, cache_dir=REPO_ROOT / "data" / "repos")
        return CollectContext(
            manifest=m,
            tenant_id=tid,
            gh=_open_github_client(m, required=False),
            repo_root=repo_root,
            health_samples=health_samples_reader(tid, m.name),
            learning_facts=learning_facts_reader(tid, m.name),
            dossier_markdown=dossier_reader(dossiers, m.name, tid),
        )

    learning = make_agent_learning_store(AGENT_LEARNING_PATH)
    all_runs: list[object] | None = None

    def learn(tid: str, record: AgentLearningRecord) -> None:
        from minions.db.connection import tenant_scope

        with tenant_scope(tid):
            learning.save(record)

    def track(m: Manifest, tid: str, now: datetime) -> list[str]:
        nonlocal all_runs
        if all_runs is None:
            all_runs = list(runs.list_all())

        def alert(subject: str, body: str) -> None:
            if m.tenant_id is not None:
                _send_to_tenant(m.tenant_id, subject, body)
            else:
                _notifier().notify_text(subject=subject, body=body)

        deps = OutcomeDeps(
            initiative_store=initiative_store,
            decision_store=decisions,
            runs=all_runs,
            learn=learn,
            alert=alert,
            gh=_open_github_client(m, required=False),
        )
        changes = track_project(m, tid, deps, now=now, dry_run=dry_run)
        prefix = "would record " if dry_run else ""
        return [prefix + c.line() for c in changes]

    return run_initiative(
        manifests,
        track=track,
        tenant_for=lambda m: tenant_for(m.tenant_id),
        capacity_for=lambda m: gather(
            m,
            initiative_store=initiative_store,
            task_store=tasks,
            decision_store=decisions,
            engineer_runs_store=runs,
        ),
        context_for=context_for,
        model_for=model_for_role,
        call_for=(lambda m, tid: role_call(m, tid, api_key=api_key)) if ask else None,
        collectors=DEFAULT_COLLECTORS,
        initiative_store=initiative_store,
        decision_store=decisions,
        notifier=_notifier(),
        dry_run=dry_run,
        # Looking at a lane is not spending or filing: the sweep record is
        # kept even on a dry run, so HQ can say what was swept and found.
        lane_store=make_lane_sweep_store(),
    )


@cron_app.command("progress-summary")
def cron_progress_summary(
    project: str | None = typer.Option(None, "--project", "-p"),
    dry_run: bool = typer.Option(True, "--dry-run/--no-dry-run"),
) -> None:
    """Rewrite each founder project's "what changed" points after new merges.
    Tenant projects get this from the job worker. Dry run: no model call, no write."""
    from datetime import UTC, datetime

    from minions.budget import evaluate as evaluate_budget
    from minions.crews.engineer_runs_store_factory import make_engineer_runs_store
    from minions.progress.llm import summary_call
    from minions.progress.run import run_progress_summary
    from minions.progress.store_factory import make_summary_store

    tenant = (os.environ.get("MINIONS_FOUNDER_TENANT_ID") or "").strip()
    if not tenant:
        typer.echo("MINIONS_FOUNDER_TENANT_ID is not set; nothing to do.")
        return
    runs_store = make_engineer_runs_store(ENGINEER_RUNS_PATH)
    for m in load_active_manifests(PROJECTS_DIR).values():
        if project and m.name != project:
            continue
        call = None
        if not dry_run and not evaluate_budget(m).is_throttled:
            call = summary_call(tenant_id=tenant, project=m.name)
        out = run_progress_summary(
            run_store=make_run_store(),
            tenant_id=tenant,
            project=m.name,
            runs=runs_store.list_by_project(m.name),
            store=make_summary_store(),
            gh=_open_github_client(m, required=False),
            call=call,
            now=datetime.now(tz=UTC),
            dry_run=dry_run,
        )
        typer.echo(f"{m.name}: {out}")


@cron_app.command("initiative")
def cron_initiative(
    project: str | None = typer.Option(None, "--project", help="One project (default: all)."),
    ask: bool = typer.Option(
        False,
        "--ask/--no-ask",
        help="Ask the Manager and Principal Engineer (spends up to "
        "initiative.max_usd_per_run per project). Files nothing unless --no-dry-run.",
    ),
    dry_run: bool = typer.Option(
        True, "--dry-run/--no-dry-run", help="--no-dry-run asks the models and files proposals."
    ),
    tree: bool = typer.Option(
        False, "--tree/--no-tree", help="Use the working tree too (enables the TODO scan)."
    ),
) -> None:
    """Crew initiative (#337): what the crew could take on by itself.

    Default: a preview. Signals, capacity and what each model call would cost
    at worst; no model call, nothing filed. ``--ask`` asks the models and shows
    the proposals with their tiers. ``--no-dry-run`` asks and files them.
    """
    manifests = list(load_active_manifests(PROJECTS_DIR).values())
    if project is not None:
        manifests = [m for m in manifests if m.name == project]
        if not manifests:
            rprint(f"[red]no active project named {project}[/red]")
            raise typer.Exit(1)
    ask = ask or not dry_run
    try:
        report = _initiative_run(
            sorted(manifests, key=lambda m: m.name), ask=ask, dry_run=dry_run, tree=tree
        )
    except SecretNotFound as e:
        rprint(f"[red]Missing API key:[/red] {e}")
        raise typer.Exit(1) from e
    rprint(report.to_markdown())


@cron_app.command("site-sentry")
def cron_site_sentry(
    dry_run: bool = typer.Option(
        True,
        "--dry-run/--no-dry-run",
        help="Dry run probes the sites but never writes samples to Postgres.",
    ),
    project: str | None = typer.Option(
        None,
        "--project",
        "-p",
        help="Limit the sweep to a single project (case-insensitive).",
    ),
    scope: str = typer.Option(
        "all",
        "--scope",
        help="'health' (uptime + cert probes), 'renewals' (license/rotation "
        "radar), or 'all'. Lets the two halves run on separate cadences.",
    ),
) -> None:
    """Probe each project's production URL and persist a health sample.

    Continuous synthetic monitoring: walks every active project with a
    deploy.production_url, runs the same deterministic HTTP probes as
    post-deploy verify, and appends one site_health_samples row per probe.
    The operator console's Sentry page reads the latest sample per
    (project, check_path) plus 24h uptime/latency rollups. No LLM, no
    GitHub writes. A sustained failure becomes a site incident (#532):
    the incident lifecycle files the crew's Decision + Task. Use
    --scope to split health probes (run often) from the renewal radar
    (run daily).
    """
    from datetime import datetime

    from minions.scheduled.site_sentry import run_site_sentry

    if scope not in ("all", "health", "renewals"):
        rprint(f"[red]Invalid --scope {scope!r}[/red] (expected all|health|renewals)")
        raise typer.Exit(2)

    def _founder_incident_sync(
        tenant_id: str,
        proj: str,
        url: str,
        outcome: Any,
        now: datetime,
        declared_paths: Any = None,
    ) -> str | None:
        from minions.sentry.incidents import sync_site_incident

        return sync_site_incident(
            tenant_id,
            proj,
            url,
            outcome,
            now,
            declared_paths=declared_paths,
            deps=_site_incident_deps(decision_tenant_id=None, send=_alert_operator),
        )

    report = run_site_sentry(
        projects_dir=PROJECTS_DIR,
        dry_run=dry_run,
        projects=[project] if project else None,
        scope=scope,
        incident_sync=_founder_incident_sync,
    )
    persisted = "persisted" if report.persisted else "[dim]not persisted (dry-run/no-db)[/dim]"
    rprint(
        f"\n[bold]Site Sentry[/bold] — probed {report.projects_probed} project(s), "
        f"{report.samples_written} sample(s), {report.renewals_due_soon} renewal(s) due soon, "
        f"{persisted} [dim](tenant {report.tenant_id})[/dim]"
    )
    for o in report.outcomes:
        icon = {
            "probed": "[green]✓[/green]" if o.unhealthy == 0 else "[red]✗[/red]",
            "skipped": "[dim]·[/dim]",
            "error": "[red]✗[/red]",
        }.get(o.status, "?")
        detail = (
            f"{o.healthy}/{len(o.samples)} checks healthy"
            if o.status == "probed"
            else (o.reason or o.status)
        )
        rprint(f"  {icon} {o.project} — {detail}")
    for note in report.incident_notes:
        rprint(f"  [red]▲[/red] {note}")
    for r in report.renewals:
        if r.severity == "ok":
            continue
        color = {"amber": "yellow", "red": "red", "overdue": "red"}.get(r.severity, "yellow")
        when = f"{r.days_until}d" if r.days_until >= 0 else f"{-r.days_until}d overdue"
        rprint(f"  [{color}]⧗[/{color}] {r.project} — {r.kind} '{r.name}' due {r.due} ({when})")


@cron_app.command("war-room")
def cron_war_room() -> None:
    """War room cadence (#178): end expired rooms, escalate blockers, send digests.

    The worker runs this after every pass; this command is for the founder's
    org-repo crons, which don't run the tenant worker. Founder re-plans come
    from the weekly planning cron, not the job queue.
    """
    _apply_pending_migrations()
    _run_war_room_sweep()


@cron_app.command("pr-owner-sweep")
def cron_pr_owner_sweep(
    dry_run: bool = typer.Option(
        True,
        "--dry-run/--no-dry-run",
        help="Dry run inspects state + reports what would happen but never "
        "dispatches the engineer crew, never writes Question Records.",
    ),
    max_dispatches: int = typer.Option(
        5,
        "--max-dispatches",
        help="Max number of engineer-crew dispatches per sweep tick.",
    ),
) -> None:
    """Re-dispatch the original owner agent against any actionable open PR.

    Replaces the old fix-Decision loop: no new Decisions are filed.
    After ``flow_control.max_retries_per_pr`` retries, files ONE Question
    Record per PR and stops dispatching that PR until the operator
    answers.
    """
    from minions.crews.engineer_runs_store_factory import make_engineer_runs_store
    from minions.crews.repair_lease import RepairLeaseStore
    from minions.questions.store_factory import make_question_store
    from minions.scheduled.pr_owner_sweep import run_pr_owner_sweep

    api_key: str | None = None
    if not dry_run:
        try:
            api_key = get_anthropic_api_key()
        except SecretNotFound as e:
            rprint(f"[red]Missing Anthropic API key:[/red] {e}")
            raise typer.Exit(1) from e

    report = run_pr_owner_sweep(
        projects_dir=PROJECTS_DIR,
        store=_store(),
        engineer_runs_store=make_engineer_runs_store(ENGINEER_RUNS_PATH),
        questions_store=make_question_store(QUESTIONS_PATH),
        open_github_client=_open_github_client,
        notifier=_notifier(),
        api_key=api_key,
        dry_run=dry_run,
        cost_log_path=COST_LOG_PATH,
        max_dispatches_per_sweep=max_dispatches,
        repair_lease_store=RepairLeaseStore(ENGINEER_RUNS_PATH.parent / "repair_leases.json"),
    )
    rprint(
        f"\n[bold]PR owner sweep[/bold] — retried {report.retried}, "
        f"escalated {report.escalated}, errored {report.errored}, "
        f"skipped {report.skipped}{report.skip_breakdown()}"
    )
    for o in report.outcomes:
        icon = {
            "retried": "[green]↻[/green]",
            "healthy": "[green]✓[/green]",
            "escalated": "[red]⚠[/red]",
            "skipped": "[yellow]⊘[/yellow]",
            "throttled": "[yellow]⊘[/yellow]",
            "error": "[red]✗[/red]",
        }.get(o.status, "·")
        owner = o.owner_agent_id or "?"
        rprint(
            f"  {icon} {o.project} pr={o.pr_url} owner={owner} "
            f"attempt={o.attempt} status={o.status} ({o.reason or ''})"
        )


@cron_app.command("execute-approved")
def cron_execute_approved(
    dry_run: bool = typer.Option(
        True,
        "--dry-run/--no-dry-run",
        help="Dry run skips LLM calls and does NOT open PRs.",
    ),
    max_runs: int = typer.Option(
        5, "--max-runs", help="Hard cap on engineer-crew runs per invocation."
    ),
    only_expedited: bool = typer.Option(
        False,
        "--only-expedited",
        help="Fast lane: process only expedited approved Decisions (skip backlog). "
        "Use for out-of-cadence triggers (workflow_dispatch / manual) when a "
        "CTO investigation or PR-fix can't wait for the 6-hour cron.",
    ),
) -> None:
    """Run the engineer crew on approved Decisions, priority-ordered, capped.

    Ordering: p1 → p2 → p3, expedited-first within each tier, then FIFO.
    """
    from minions.agents.memory_store_factory import make_agent_memory_store
    from minions.crews.engineer_runs_store_factory import make_engineer_runs_store
    from minions.scheduled import run_execute_approved
    from minions.tasks.store_factory import make_task_store

    api_key: str | None = None
    if not dry_run:
        try:
            api_key = get_anthropic_api_key()
        except SecretNotFound as e:
            rprint(f"[red]Missing Anthropic API key:[/red] {e}")
            raise typer.Exit(1) from e
        ok, message = anthropic_check.auth_check(api_key)
        if not ok:
            rprint(f"[red]Anthropic preflight failed:[/red] {message}")
            raise typer.Exit(1)

    from minions.dossiers.store_factory import make_dossier_store

    report = run_execute_approved(
        projects_dir=PROJECTS_DIR,
        store=_store(),
        engineer_runs_store=make_engineer_runs_store(ENGINEER_RUNS_PATH),
        open_github_client=_open_github_client,
        api_key=api_key,
        dry_run=dry_run,
        cost_log_path=COST_LOG_PATH,
        max_runs=max_runs,
        only_expedited=only_expedited,
        task_store=make_task_store(TASKS_PATH),
        memory_store=make_agent_memory_store(AGENT_MEMORY_PATH),
        dossier_store=make_dossier_store(DOSSIER_DRAFTS_PATH),
        alert_operator=_alert_operator,
    )

    rprint(
        f"\n[bold]Execute-approved sweep[/bold] — "
        f"executed {report.executed}, skipped {report.skipped}{report.skip_breakdown()}, "
        f"throttled {report.throttled}, errored {report.errored}"
        + ("  [yellow](capped)[/yellow]" if report.capped else "")
    )
    for o in report.outcomes:
        tag = {
            "executed": "[green]✓[/green]",
            "skipped": "[dim]⊘[/dim]",
            "throttled": "[yellow]⊘[/yellow]",
            "error": "[red]✗[/red]",
        }[o.status]
        line = f"  {tag} {o.project} ({o.decision_id[:8]})"
        if o.pr_url:
            line += f" → {o.pr_url}"
        elif o.reason:
            line += f" — {o.reason[:80]}"
        rprint(line)


@cron_app.command("agent-memory-demote")
def cron_agent_memory_demote() -> None:
    """Demote old hot agent memories to cold storage."""
    from minions.agents.memory_store_factory import make_agent_memory_store
    from minions.scheduled import run_agent_memory_demote
    from minions.sprints.store_factory import make_sprint_counter_store

    report = run_agent_memory_demote(
        memory_store=make_agent_memory_store(AGENT_MEMORY_PATH),
        sprint_counter_store=make_sprint_counter_store(SPRINTS_PATH),
    )
    rprint(
        f"\n[bold]Agent memory demotion[/bold] — demoted {report.demoted} "
        f"record(s) across {report.projects_seen} project(s)"
    )


@questions_app.command("list")
def list_questions(
    status: str = typer.Option(
        "open",
        "--status",
        help="open / asked / escalated / answered / decided / dropped / withdrawn / cancelled / all",
    ),
) -> None:
    """List Question Records by status."""
    from minions.models.question import QuestionStatus
    from minions.questions import make_question_store

    store = make_question_store(QUESTIONS_PATH)
    qs = (
        store.list_all()
        if status.lower() == "all"
        else store.list_by_status(QuestionStatus(status.lower()))
    )
    if not qs:
        rprint(f"[dim]no questions matching status={status}[/dim]")
        return

    table = Table(title=f"Questions ({status})")
    table.add_column("ID")
    table.add_column("Project")
    table.add_column("Asker")
    table.add_column("Target")
    table.add_column("Status")
    table.add_column("Question")
    for q in qs:
        table.add_row(
            str(q.id)[:8] + "…",
            q.project,
            q.asker_role,
            q.target_role,
            q.status.value,
            q.question[:60],
        )
    console.print(table)


@questions_app.command("show")
def show_question(question_id: str = typer.Argument(...)) -> None:
    """Show full details for a Question Record (id prefix is OK)."""
    from minions.questions import make_question_store

    store = make_question_store(QUESTIONS_PATH)
    matches = [q for q in store.list_all() if str(q.id).startswith(question_id)]
    if not matches:
        rprint(f"[red]no question matching prefix {question_id!r}[/red]")
        raise typer.Exit(1)
    q = matches[0]
    rprint(f"[bold]ID:[/bold]      {q.id}")
    rprint(f"[bold]Project:[/bold] {q.project}")
    rprint(f"[bold]Status:[/bold]  {q.status.value}")
    rprint(f"[bold]Asker:[/bold]   {q.asker_role} ({q.asker_agent_id})")
    rprint(f"[bold]Target:[/bold]  {q.target_role}")
    rprint(f"\n[bold]Question:[/bold]\n{q.question}")
    if q.context:
        rprint(f"\n[bold]Context:[/bold]\n{q.context}")
    if q.related_pr_url:
        rprint(f"\n[bold]Related PR:[/bold] {q.related_pr_url}")
    if q.answer:
        rprint(f"\n[bold]Answer ({q.answered_by}):[/bold]\n{q.answer}")
    if q.escalated_at:
        rprint(
            f"\n[yellow]Escalated[/yellow] at {q.escalated_at}: {q.escalation_reason or '(no reason given)'}"
        )
    if q.asked_at:
        rprint(
            f"\n[bold]Asked[/bold] {q.asked_at:%Y-%m-%d %H:%M} UTC · reminders sent: {q.nudges_sent}"
            f" · held by: {q.authority or 'po'}"
            + (f" · risk: {q.risk} ({q.risk_reason})" if q.risk else "")
        )
    if q.decide_at and q.live:
        then = "dropped" if q.authority == "owner" else "decided by the PO"
        rprint(f"[bold]Deadline[/bold] {q.decide_at:%Y-%m-%d %H:%M} UTC: {then} unless answered")
    if q.withdrawn_reason or q.dropped_reason:
        rprint(f"\n[dim]Closed: {q.withdrawn_reason or q.dropped_reason}[/dim]")


@questions_app.command("answer")
def answer_question_cmd(
    question_id: str = typer.Argument(..., help="Question id prefix"),
    answer: str = typer.Option(..., "--answer", "-a", help="The answer text"),
    by: str = typer.Option("operator", "--by", help="Who is answering (role or 'operator')"),
) -> None:
    """Answer an OPEN question."""
    from minions.questions import answer_question, make_question_store

    store = make_question_store(QUESTIONS_PATH)
    matches = [q for q in store.list_all() if str(q.id).startswith(question_id)]
    if not matches:
        rprint(f"[red]no question matching prefix {question_id!r}[/red]")
        raise typer.Exit(1)
    answered = answer_question(matches[0].id, store=store, answer=answer, answered_by=by)
    rprint(f"[green]✓ answered[/green] {answered.id} by {by}")


@questions_app.command("escalate")
def escalate_question_cmd(
    question_id: str = typer.Argument(..., help="Question id prefix"),
    reason: str = typer.Option(None, "--reason", help="Why this is bumping to the operator"),
) -> None:
    """Escalate a question to the operator (notifies via the configured notifier)."""
    from minions.questions import escalate_question, make_question_store

    store = make_question_store(QUESTIONS_PATH)
    matches = [q for q in store.list_all() if str(q.id).startswith(question_id)]
    if not matches:
        rprint(f"[red]no question matching prefix {question_id!r}[/red]")
        raise typer.Exit(1)
    escalated = escalate_question(matches[0].id, store=store, notifier=_notifier(), reason=reason)
    rprint(f"[yellow]↑ escalated[/yellow] {escalated.id} to operator")


@questions_app.command("sweep")
def sweep_questions_cmd(
    apply: bool = typer.Option(
        False, "--apply", help="Send the emails and save. Default: a dry run that changes nothing."
    ),
) -> None:
    """Run the question deadlines sweep once (question-deadlines D2, D8).

    The dry run reads every workspace's live questions and prints what the
    sweep would do: withdraw, ask, remind, drop, and the emails it would
    send (one per workspace). Nothing is saved or sent.
    """
    from datetime import UTC, datetime
    from uuid import UUID

    from minions.db.connection import connect
    from minions.questions.sweep import (
        Clocks,
        github_pr_state,
        read_live_questions,
        run_question_sweep,
    )

    if apply:
        _run_question_sweep()
        return
    decisions = _store()

    def _decision_state(decision_id: UUID) -> str | None:
        d = decisions.get(decision_id)
        return d.status.value if d is not None else None

    try:
        token: str | None = get_github_token(validate=False)
    except Exception:  # noqa: BLE001 - PR states unknown, never moot
        token = None
    emails: list[tuple[str, str, str]] = []
    with connect() as conn:
        items = read_live_questions(conn)
    report = run_question_sweep(
        items,
        now=datetime.now(tz=UTC),
        save=lambda _q: None,
        pr_state=github_pr_state(token),
        decision_state=_decision_state,
        send=lambda t, subj, body: emails.append((t, subj, body)),
        clocks=Clocks.from_env(),
    )
    rprint(
        f"[bold]Dry run[/bold] over {len(items)} live question(s): "
        f"{len(report.withdrawn)} withdrawn, {len(report.asked)} asked, "
        f"{len(report.nudged)} reminded, {len(report.dropped)} dropped, "
        f"{len(report.judgment_due)} due for the PO"
    )
    founder = os.environ.get("MINIONS_FOUNDER_TENANT_ID") or ""
    for tenant_id, subject, body in emails:
        who = "you (founder)" if tenant_id == founder else f"workspace {tenant_id[:8]}…"
        rprint(f"\n[bold]Email to {who}:[/bold] {subject}")
        if tenant_id == founder:
            console.print(body, markup=False, highlight=False)
    rprint("\n[dim]Nothing was saved or sent. Re-run with --apply to do it.[/dim]")


@app.command("ask-pm")
def ask_pm(
    project: str = typer.Argument(..., help="Project name"),
    question: str = typer.Argument(..., help="Question for the Product Manager"),
) -> None:
    """Ask the project's Product Manager spokesperson a grounded question."""
    from minions.agile import answer_pm_question
    from minions.agile.store_factory import make_agile_store
    from minions.crews.engineer_runs_store_factory import make_engineer_runs_store

    manifests = load_active_manifests(PROJECTS_DIR)
    manifest = _resolve_project(project, manifests)
    record = answer_pm_question(
        manifest=manifest,
        question=question,
        decision_store=_store(),
        engineer_runs_store=make_engineer_runs_store(ENGINEER_RUNS_PATH),
        agile_store=make_agile_store(AGILE_PATH),
    )
    rprint(f"\n[bold]{manifest.name} PM[/bold] answered ({str(record.id)[:8]})")
    rprint(record.answer)
    if record.citations:
        rprint("\n[dim]Citations: " + ", ".join(record.citations[:6]) + "[/dim]")
    if record.escalated_to:
        rprint(f"[yellow]Escalated action owner:[/yellow] {record.escalated_to}")


sprints_app = typer.Typer(
    no_args_is_help=True, help="Per-project sprint counter inspection + backfill."
)
app.add_typer(sprints_app, name="sprints")
tasks_app = typer.Typer(no_args_is_help=True, help="Inspect refined sprint Tasks.")
app.add_typer(tasks_app, name="tasks")
agents_app = typer.Typer(no_args_is_help=True, help="Agent naming registry.")
app.add_typer(agents_app, name="agents")


@tasks_app.command("list")
def tasks_list(
    project: str | None = typer.Option(None, "--project", "-p"),
    sprint: int | None = typer.Option(None, "--sprint", "-s"),
    owner: str | None = typer.Option(
        None, "--owner", help="Filter by owner agent_id, e.g. engineer@Demo"
    ),
    status: str | None = typer.Option(
        None, "--status", help="queued|in_progress|review|done|blocked|cancelled"
    ),
) -> None:
    """Show Tasks with optional filters."""
    from minions.tasks.store_factory import make_task_store

    store = make_task_store(TASKS_PATH)
    if owner is not None:
        rows = store.list_by_owner(owner)
    elif project is not None:
        rows = store.list_by_project(project, sprint_number=sprint)
    else:
        rows = store.list_all()
    if status is not None:
        rows = [t for t in rows if t.status == status]
    if not rows:
        rprint("[dim]No tasks match.[/dim]")
        return
    table = Table(title="Tasks")
    table.add_column("ID", style="cyan", no_wrap=True)
    table.add_column("Project")
    table.add_column("Sprint", justify="right")
    table.add_column("Cat")
    table.add_column("Title")
    table.add_column("Owner")
    table.add_column("Status", style="bold")
    table.add_column("Eff")
    for t in rows:
        owner_label = t.owner_display_name or t.owner_agent_id
        table.add_row(
            str(t.id)[:8] + "…",
            t.project,
            str(t.sprint_number) if t.sprint_number is not None else "—",
            t.category,
            t.title[:48],
            owner_label,
            t.status,
            t.estimated_effort,
        )
    console.print(table)


@tasks_app.command("show")
def tasks_show(task_id: str = typer.Argument(...)) -> None:
    """Full detail for a Task (id prefix is OK)."""
    from minions.tasks.store_factory import make_task_store

    store = make_task_store(TASKS_PATH)
    rows = [t for t in store.list_all() if str(t.id).startswith(task_id)]
    if not rows:
        rprint(f"[red]no task with id prefix '{task_id}'[/red]")
        raise typer.Exit(1)
    t = rows[0]
    rprint(f"[bold]ID:[/bold]        {t.id}")
    rprint(f"[bold]Project:[/bold]   {t.project}  ·  Sprint {t.sprint_number}")
    rprint(
        f"[bold]Category:[/bold]  {t.category}  ·  effort {t.estimated_effort}  ·  status {t.status}"
    )
    rprint(f"[bold]Owner:[/bold]     {t.owner_display_name or '—'}  ({t.owner_agent_id})")
    rprint(f"[bold]Decision:[/bold]  {t.decision_id}")
    rprint(f"\n[bold]Title:[/bold]\n{t.title}")
    rprint(f"\n[bold]Description:[/bold]\n{t.description}")
    if t.acceptance_criteria:
        rprint(f"\n[bold]Acceptance:[/bold]\n{t.acceptance_criteria}")
    if t.pr_url:
        rprint(f"\n[bold]PR:[/bold] {t.pr_url}")


@agents_app.command("list")
def agents_list() -> None:
    """List every agent and their display name."""
    from minions.agents.naming import list_all

    names = list_all()
    if not names:
        rprint("[dim]No names registered. See config/agent_names.yaml.[/dim]")
        return
    table = Table(title="Agent names")
    table.add_column("Agent ID", style="cyan")
    table.add_column("Display name")
    for agent_id in sorted(names):
        table.add_row(agent_id, names[agent_id])
    console.print(table)


@agents_app.command("name")
def agents_name(
    agent_id: str = typer.Argument(..., help="e.g. engineer@Demo"),
    display_name: str = typer.Argument(..., help='e.g. "Sasha"'),
) -> None:
    """Rename an agent. Already-stamped Decisions / Tasks keep their old name."""
    from minions.agents.naming import set_display_name

    try:
        set_display_name(agent_id, display_name)
    except ValueError as e:
        rprint(f"[red]{e}[/red]")
        raise typer.Exit(1) from e
    rprint(f'[green]✓[/green] {agent_id} → "{display_name}"')


@sprints_app.command("status")
def sprints_status(
    project: str | None = typer.Argument(None, help="Project name (omit for all)."),
) -> None:
    """Show the current sprint number per project."""
    from minions.sprints.store_factory import make_sprint_counter_store

    counter = make_sprint_counter_store(SPRINTS_PATH)
    rows = counter.list_all()
    if project is not None:
        rows = [r for r in rows if r.project.lower() == project.lower()]
    if not rows:
        rprint(f"[dim]No sprint counters yet{' for ' + project if project else ''}.[/dim]")
        return
    table = Table(title="Sprint counters")
    table.add_column("Project", style="cyan")
    table.add_column("Current sprint", justify="right")
    table.add_column("Updated")
    for r in rows:
        table.add_row(r.project, str(r.current_sprint_number), r.updated_at.isoformat())
    console.print(table)


@sprints_app.command("backfill")
def sprints_backfill(
    project: str = typer.Argument(..., help="Project name to backfill."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip confirmation."),
) -> None:
    """Stamp sprint numbers onto existing Decisions chronologically.

    Walks every Sprint Proposal Decision for the project in created_at order
    and assigns Sprint 0, 1, 2, … Also resets the counter to match the
    highest assigned number. Skips Decisions that already have a
    ``sprint_number`` set.
    """
    from minions.sprints.store_factory import make_sprint_counter_store

    store = _store()
    all_decisions = store.list_all()
    candidates = [
        d
        for d in all_decisions
        if d.project.lower() == project.lower()
        and d.type.value == "feature"
        and "sprint proposal" in (d.summary or "").lower()
        and "[dry run]" not in (d.summary or "").lower()
    ]
    candidates.sort(key=lambda d: d.created_at)
    pending = [d for d in candidates if d.sprint_number is None]
    if not pending:
        rprint(f"[dim]No unnumbered Sprint Proposals to backfill for {project}.[/dim]")
        return

    last_assigned = max(
        (d.sprint_number for d in candidates if d.sprint_number is not None),
        default=-1,
    )
    start = last_assigned + 1
    rprint(f"[bold]{len(pending)} Decision(s) to stamp[/bold] starting at Sprint {start}:")
    for i, d in enumerate(pending):
        rprint(f"  · {str(d.id)[:8]} → Sprint {start + i} ({d.summary[:60]})")
    if not yes and not typer.confirm("\nProceed?", default=False):
        rprint("[yellow]Aborted.[/yellow]")
        raise typer.Exit(1)

    for i, d in enumerate(pending):
        d.sprint_number = start + i
        store.save(d)
    # Resync the counter so the next planning cycle continues from here.
    counter = make_sprint_counter_store(SPRINTS_PATH)
    final_number = start + len(pending) - 1
    # Bump until the counter matches; idempotent enough for one-off use.
    while (counter.current(project) or -1) < final_number:
        counter.bump(project)
    rprint(
        f"[green]✓ stamped {len(pending)} Decision(s); counter now at {counter.current(project)}.[/green]"
    )


@app.command("spokesperson-backfill")
def spokesperson_backfill(
    decision_id: str = typer.Argument(..., help="SPIKE Decision id or prefix"),
) -> None:
    """Retroactively relay an answer for a SPIKE that already executed.

    For SPIKEs whose engineer crew already opened a PR but whose answer
    never made it back into the Leadership Room thread (e.g., the relay
    hook landed after the SPIKE was processed). Reconstructs the answer
    from the persisted engineer run + Decision payload and posts it as a
    spokesperson message in the original thread.
    """
    from minions.crews.engineer import EngineerResult
    from minions.crews.engineer_runs_store_factory import make_engineer_runs_store
    from minions.spokesperson.interview_relay import relay_spike_answer

    decision = _find_by_prefix(decision_id)
    if decision is None:
        raise typer.Exit(1)

    runs = make_engineer_runs_store(ENGINEER_RUNS_PATH)
    record = runs.get(str(decision.id))
    if record is None:
        rprint(f"[red]No engineer run found for {str(decision.id)[:8]}.[/red]")
        raise typer.Exit(1)

    # Synthesize an EngineerResult from the persisted record so the relay
    # helper sees the same shape it would in a live run.
    result = EngineerResult(
        decision_id=record.decision_id,
        pr_url=record.pr_url,
        pr_number=record.pr_number,
        branch_name=record.branch_name,
        files_changed=list(record.files_changed),
        files_rejected=list(record.files_rejected),
        operator_comment_posted=record.operator_comment_posted,
        skipped=record.skipped,
        skip_reason=record.skip_reason,
        dry_run=record.dry_run,
    )

    message_id = relay_spike_answer(
        decision_id=str(decision.id),
        project=decision.project,
        engineer_result=result,
    )
    if message_id is None:
        rprint(
            "[yellow]Relay returned None.[/yellow] Likely cause: this Decision is "
            "not a spokesperson SPIKE, the payload has no thread_id, or the DB is "
            "unreachable. Check logs for the specific reason."
        )
        raise typer.Exit(1)
    rprint(
        f"[green]✓ relayed[/green] message {message_id[:8]} "
        f"into the Leadership Room thread for decision {str(decision.id)[:8]}."
    )


@app.command("ask")
def ask_executive(
    role: str = typer.Argument(
        ...,
        help="Executive role to ask: cto / md / ceo / portfolio_owner / "
        "security_champion / product_manager. Aliases accepted.",
    ),
    question: str = typer.Argument(..., help="What you want to ask."),
    project: str | None = typer.Option(
        None,
        "--project",
        "-p",
        help="Scope to one project. Omit for portfolio-level questions.",
    ),
    thread_id: str | None = typer.Option(
        None,
        "--thread",
        "-t",
        help="Continue an existing thread (multi-turn conversation).",
    ),
) -> None:
    """Ask a specific executive a question — multi-turn thread supported.

    Routes through the spokesperson framework: the named role gets the
    question, may consult other roles for grounding, returns a
    structured answer with citations. Continue the thread by passing
    ``--thread <id>`` from a previous answer.

    Examples:
      minions ask cto "Should we migrate demo_five to next-forge?"
      minions ask md "What's our cost trajectory this month?" --project demo_five
      minions ask cto "Follow-up on that" --thread <prior-thread-id>
    """
    from minions.agile.store_factory import make_agile_store
    from minions.crews.engineer_runs_store_factory import make_engineer_runs_store
    from minions.spokesperson.routing import SPOKESPERSON_ROLES, normalize_role
    from minions.spokesperson.service import ask_spokesperson
    from minions.spokesperson.store_factory import make_interview_store

    normalized = normalize_role(role)
    if normalized not in SPOKESPERSON_ROLES:
        rprint(f"[red]Unknown role:[/red] {role!r}. Allowed: {', '.join(SPOKESPERSON_ROLES)}.")
        raise typer.Exit(1)

    manifests = load_active_manifests(PROJECTS_DIR)
    if project is not None:
        _resolve_project(project, manifests)

    result = ask_spokesperson(
        spokesperson_role=normalized,
        question=question,
        project=project,
        thread_id=thread_id,
        interview_store=make_interview_store(INTERVIEWS_PATH),
        decision_store=_store(),
        engineer_runs_store=make_engineer_runs_store(ENGINEER_RUNS_PATH),
        agile_store=make_agile_store(AGILE_PATH),
        manifests=manifests,
        activity_log_path=ACTIVITY_LOG_PATH,
        cost_log_path=COST_LOG_PATH,
    )
    answer = result.answer_message
    rprint(
        f"\n[bold cyan]{answer.agent_role}[/bold cyan] "
        f"[dim](msg {str(answer.id)[:8]}, confidence={answer.confidence})[/dim]\n"
    )
    rprint(answer.content)
    if answer.consulted_roles:
        rprint("\n[dim]Consulted: " + ", ".join(answer.consulted_roles) + "[/dim]")
    if answer.citations:
        labels = [c.label for c in answer.citations[:8]]
        rprint("[dim]Citations: " + ", ".join(labels) + "[/dim]")
    if result.task:
        rprint(f"\n[yellow]Follow-up proposal:[/yellow] {result.task.title}")
    rprint(
        f'\n[dim]Continue this thread: `minions ask {role} "..." --thread {result.thread.id}`[/dim]'
    )


@app.command("ask-spokesperson")
def ask_spokesperson_cmd(
    question: str = typer.Argument(..., help="Question for the spokesperson"),
    role: str = typer.Option("cto", "--role", "-r", help="Spokesperson role"),
    project: str | None = typer.Option(None, "--project", "-p", help="Project name"),
    thread_id: str | None = typer.Option(None, "--thread-id", help="Continue an existing thread"),
) -> None:
    """Ask a selected spokesperson and persist the interview trace."""
    from minions.agile.store_factory import make_agile_store
    from minions.crews.engineer_runs_store_factory import make_engineer_runs_store
    from minions.spokesperson.service import ask_spokesperson
    from minions.spokesperson.store_factory import make_interview_store

    manifests = load_active_manifests(PROJECTS_DIR)
    if project is not None:
        _resolve_project(project, manifests)
    result = ask_spokesperson(
        spokesperson_role=role,
        question=question,
        project=project,
        thread_id=thread_id,
        interview_store=make_interview_store(INTERVIEWS_PATH),
        decision_store=_store(),
        engineer_runs_store=make_engineer_runs_store(ENGINEER_RUNS_PATH),
        agile_store=make_agile_store(AGILE_PATH),
        manifests=manifests,
        activity_log_path=ACTIVITY_LOG_PATH,
        cost_log_path=COST_LOG_PATH,
    )
    answer = result.answer_message
    rprint(
        f"\n[bold]{answer.agent_role}[/bold] answered "
        f"({str(answer.id)[:8]}, confidence={answer.confidence})"
    )
    rprint(answer.content)
    if answer.consulted_roles:
        rprint("\n[dim]Consulted: " + ", ".join(answer.consulted_roles) + "[/dim]")
    if answer.citations:
        labels = [c.label for c in answer.citations[:8]]
        rprint("[dim]Citations: " + ", ".join(labels) + "[/dim]")
    if result.task:
        rprint(f"[yellow]Follow-up proposal:[/yellow] {result.task.title}")


@cron_app.command("refine-approved")
def cron_refine_approved() -> None:
    """Break newly-approved Sprint Proposals into Tasks (Phase 3 of sprint-tasks-memory).

    Idempotent — a Decision that already has Tasks is left alone. No LLM call
    in the common path (suggested_owner_role + naming registry handles routing).
    """
    from minions.scheduled.refine_approved import run_refine_approved
    from minions.tasks.store_factory import make_task_store

    report = run_refine_approved(
        store=_store(),
        task_store=make_task_store(TASKS_PATH),
    )
    rprint(
        f"\n[bold]Refine sweep[/bold] — "
        f"refined {report.refined}, skipped {report.skipped}, errored {report.errored}"
    )
    for o in report.outcomes:
        tag = {
            "refined": "[green]✓[/green]",
            "skipped": "[dim]·[/dim]",
            "error": "[red]✗[/red]",
        }[o.status]
        line = f"  {tag} {o.project} ({o.decision_id[:8]})"
        if o.task_count:
            line += f" → {o.task_count} task(s)"
        if o.reason:
            line += f" — {o.reason}"
        rprint(line)


@cron_app.command("assign-backlog-tasks")
def cron_assign_backlog_tasks() -> None:
    """Sweep ``unassigned`` Tasks and assign them when an agent's WIP drops.

    Cheap — no-op when there's no backlog. See openspec/changes/
    enriched-sprint-planning Phase D for the design.
    """
    from minions.scheduled import run_assign_backlog_tasks
    from minions.tasks.store_factory import make_task_store

    report = run_assign_backlog_tasks(task_store=make_task_store(TASKS_PATH))
    rprint(
        f"\n[bold]Backlog assignment[/bold] — "
        f"assigned {report.assigned}, kept_unassigned {report.kept_unassigned}"
    )
    for o in report.outcomes:
        tag = "[green]✓[/green]" if o.status == "assigned" else "[dim]·[/dim]"
        line = f"  {tag} {o.project} ({o.task_id[:8]})"
        if o.new_owner_agent_id:
            line += f" → {o.new_owner_agent_id}"
        rprint(line)


@cron_app.command("blocker-escalation")
def cron_blocker_escalation() -> None:
    """Escalate Tasks blocked past a day to the owner (#519).

    A blocked Task files one owner question when its age crosses 24h,
    re-escalates at growing intervals once the previous question has
    closed, and withdraws its escalation when the block clears.
    Machinery-blocked tasks are skipped — the operator was already told.
    """
    from minions.questions.store_factory import make_question_store
    from minions.scheduled import run_blocker_escalation
    from minions.tasks.store_factory import make_task_store

    report = run_blocker_escalation(
        task_store=make_task_store(TASKS_PATH),
        questions_store=make_question_store(QUESTIONS_PATH),
    )
    rprint(
        f"\n[bold]Blocker escalation[/bold] — "
        f"escalated {report.escalated}, resolved {report.resolved}"
    )
    for o in report.outcomes:
        tag = {
            "escalated": "[red]![/red]",
            "resolved": "[green]✓[/green]",
            "already_escalated": "[dim]·[/dim]",
            "waiting": "[dim]·[/dim]",
            "machinery": "[dim]·[/dim]",
        }[o.status]
        line = f"  {tag} {o.project} ({o.task_id[:8]}) {o.status}"
        if o.level:
            line += f" — level {o.level}"
        rprint(line)


@cron_app.command("branch-sweep")
def cron_branch_sweep(
    dry_run: bool = typer.Option(
        True,
        "--dry-run/--no-dry-run",
        help="Dry run reports 'would_delete' without touching branches.",
    ),
    min_age_minutes: int = typer.Option(
        30,
        "--min-age-minutes",
        help="Skip branches whose tip commit is younger than this (protects "
        "active runs that have not opened their PR yet).",
    ),
) -> None:
    """Garbage-collect stranded ``minions/eng/*`` branches.

    Safety guards: deletes only branches whose every commit carries the
    ``Minions-Run-Id`` trailer AND whose run_id is known to the engineer-runs
    store AND have no open PR AND are older than ``--min-age-minutes``. Any
    branch touched by the operator (commit without trailer) is kept forever.
    """
    from minions.scheduled.branch_sweep import run_branch_sweep

    report = run_branch_sweep(
        projects_dir=PROJECTS_DIR,
        open_github_client=_open_github_client,
        dry_run=dry_run,
        min_age_minutes=min_age_minutes,
    )

    suffix = " (dry-run)" if dry_run else ""
    rprint(
        f"\n[bold]Branch sweep{suffix}[/bold] — "
        f"deleted {report.deleted}, would_delete {report.would_delete}, "
        f"kept {report.kept}, errored {report.errored}"
    )
    for o in report.outcomes:
        tag = {
            "deleted": "[red]✗ deleted[/red]",
            "would_delete": "[yellow]⚠ would delete[/yellow]",
            "kept_no_trailer": "[dim]· kept (no trailer)[/dim]",
            "kept_unknown_run_id": "[dim]· kept (unknown run)[/dim]",
            "kept_too_young": "[dim]· kept (too young)[/dim]",
            "kept_open_pr": "[dim]· kept (open PR)[/dim]",
            "kept_outside_namespace": "[dim]· kept (outside namespace)[/dim]",
            "error": "[red]✗ error[/red]",
        }.get(o.status, o.status)
        line = f"  {tag} {o.repo}  {o.branch}"
        if o.reason:
            line += f" — {o.reason[:80]}"
        rprint(line)


@cron_app.command("pr-followup")
def cron_pr_followup(
    dry_run: bool = typer.Option(
        False,
        "--dry-run/--no-dry-run",
        help="Dry run skips submitting fix Decisions and posting PR comments.",
    ),
    max_attempts: int = typer.Option(
        3, "--max-attempts", help="Cap on auto-fix attempts per original PR."
    ),
) -> None:
    """Watch minions PRs; on CI failure, queue a fix Decision automatically."""
    from minions.crews.engineer_runs_store_factory import make_engineer_runs_store
    from minions.scheduled import run_pr_followup

    api_key: str | None = None
    try:
        api_key = get_anthropic_api_key()
    except SecretNotFound:
        api_key = None  # QA review will skip; CI-failure handling still works

    report = run_pr_followup(
        projects_dir=PROJECTS_DIR,
        store=_store(),
        engineer_runs_store=make_engineer_runs_store(ENGINEER_RUNS_PATH),
        notifier=_notifier(),
        open_github_client=_open_github_client,
        max_attempts=max_attempts,
        dry_run=dry_run,
        api_key=api_key,
    )

    rprint(
        f"\n[bold]PR follow-up sweep[/bold] — "
        f"queued_fixes {report.queued_fixes}, errored {report.errored}, "
        f"total_checked {len(report.outcomes)}"
    )
    for o in report.outcomes:
        tag = {
            "ok": "[green]✓[/green]",
            "queued_fix": "[yellow]↻[/yellow]",
            "skipped": "[dim]⊘[/dim]",
            "error": "[red]✗[/red]",
        }[o.status]
        line = f"  {tag} {o.project} — {o.pr_url or o.decision_id[:8]}"
        if o.ci_conclusion:
            line += f" [ci={o.ci_conclusion}]"
        if o.fix_decision_id:
            line += f" → fix decision {o.fix_decision_id[:8]}"
        if o.reason:
            line += f" — {o.reason[:80]}"
        rprint(line)


@cron_app.command("pr-review-loop")
def cron_pr_review_loop(
    dry_run: bool = typer.Option(
        False,
        "--dry-run/--no-dry-run",
        help="Dry run skips PR comments and engineer-run updates.",
    ),
) -> None:
    """Assign internal reviewers and post structured PR review comments."""
    from contextlib import suppress

    from minions.crews.engineer_runs_store_factory import make_engineer_runs_store
    from minions.learning.store_factory import make_agent_learning_store
    from minions.questions.store_factory import make_question_store
    from minions.scheduled import run_pr_review_loop
    from minions.settings.store_factory import make_settings_store

    # When the Anthropic key is available, reviewers run LLM-driven and
    # actually read the diff + prior comments. Without it, the legacy
    # deterministic stub kicks in — kept so dry-runs and credentialless
    # cron firings still complete without crashing.
    api_key: str | None = None
    with suppress(SecretNotFound):
        api_key = get_anthropic_api_key()

    report = run_pr_review_loop(
        projects_dir=PROJECTS_DIR,
        store=_store(),
        engineer_runs_store=make_engineer_runs_store(ENGINEER_RUNS_PATH),
        open_github_client=_open_github_client,
        dry_run=dry_run,
        api_key=api_key,
        questions_store=make_question_store(QUESTIONS_PATH),
        settings_store=make_settings_store(),
        learning_store=make_agent_learning_store(AGENT_LEARNING_PATH),
    )

    rprint(
        f"\n[bold]PR review-loop sweep[/bold] — "
        f"assigned {report.assigned}, reviewed {report.reviewed}, "
        f"creator_responded {report.creator_responded}, merged {report.merged}, "
        f"handoff {report.handoff}, errored {report.errored}, "
        f"total_checked {len(report.outcomes)}"
    )
    for o in report.outcomes:
        tag = {
            "assigned": "[cyan]+[/cyan]",
            "reviewed": "[green]✓[/green]",
            "creator_responded": "[yellow]↻[/yellow]",
            "conflict_queued": "[yellow]⚠[/yellow]",
            "superseded": "[cyan]↦[/cyan]",
            "merged": "[green]✓[/green]",
            "handoff": "[yellow]→[/yellow]",
            "skipped": "[dim]⊘[/dim]",
            "error": "[red]✗[/red]",
        }[o.status]
        line = f"  {tag} {o.project} — {o.pr_url or o.decision_id[:8]}"
        if o.review_status:
            line += f" [{o.review_status}]"
        if o.comments_posted:
            line += f" comments={o.comments_posted}"
        if o.fix_decision_id:
            line += f" fix={o.fix_decision_id[:8]}"
        if o.assigned_reviewers:
            line += " reviewers=" + ",".join(o.assigned_reviewers)
        if o.reason:
            line += f" — {o.reason[:80]}"
        rprint(line)


@cost_app.command("weekly")
def cost_weekly() -> None:
    """Show this-week-to-date LLM cost per project."""
    from minions.cost import week_to_date_cost

    manifests = load_active_manifests(PROJECTS_DIR)
    table = Table(title="Cost — week to date (UTC)")
    table.add_column("Project")
    table.add_column("Cost (USD)", justify="right")
    table.add_column("Weekly cap", justify="right")
    table.add_column("% of cap", justify="right")
    total = 0.0
    for name, m in sorted(manifests.items()):
        wtd = week_to_date_cost(name, path=COST_LOG_PATH)
        total += wtd
        pct = (wtd / m.weekly_budget_usd * 100) if m.weekly_budget_usd else 0
        color = "red" if pct >= 100 else ("yellow" if pct >= 80 else "green")
        table.add_row(
            name,
            f"${wtd:.4f}",
            f"${m.weekly_budget_usd:.2f}",
            f"[{color}]{pct:.1f}%[/{color}]",
        )
    table.add_row("[bold]TOTAL[/bold]", f"[bold]${total:.4f}[/bold]", "", "")
    console.print(table)


@cost_app.command("monthly")
def cost_monthly() -> None:
    """Show this-month-to-date LLM cost per project."""
    from minions.cost import month_to_date_cost

    manifests = load_active_manifests(PROJECTS_DIR)
    table = Table(title="Cost — month to date (UTC)")
    table.add_column("Project")
    table.add_column("Cost (USD)", justify="right")
    table.add_column("Monthly cap", justify="right")
    table.add_column("% of cap", justify="right")
    total = 0.0
    for name, m in sorted(manifests.items()):
        mtd = month_to_date_cost(name, path=COST_LOG_PATH)
        total += mtd
        pct = (mtd / m.monthly_budget_usd * 100) if m.monthly_budget_usd else 0
        color = "red" if pct >= 100 else ("yellow" if pct >= 80 else "green")
        table.add_row(
            name,
            f"${mtd:.4f}",
            f"${m.monthly_budget_usd:.2f}",
            f"[{color}]{pct:.1f}%[/{color}]",
        )
    table.add_row("[bold]TOTAL[/bold]", f"[bold]${total:.4f}[/bold]", "", "")
    console.print(table)


@app.command()
def sync(
    project: str = typer.Option(
        None, "--project", "-p", help="Limit to one project. Default: all."
    ),
) -> None:
    """Sync open PR state from GitHub → engineer runs store. Updates the sprint board."""
    from minions.crews.engineer_runs_store_factory import make_engineer_runs_store
    from minions.sync import sync_pr_status

    manifests = load_active_manifests(PROJECTS_DIR)
    if project is not None:
        manifest = _resolve_project(project, manifests)
        manifests = {manifest.name: manifest}

    store = make_engineer_runs_store(ENGINEER_RUNS_PATH)
    report = sync_pr_status(
        store=store,
        open_github_client=_open_github_client,
        manifests=manifests,
        decision_store=_store(),
    )

    if not report.outcomes:
        rprint("[dim]no engineer runs with open PRs to sync[/dim]")
        return

    rprint(
        f"\n[bold]PR sync[/bold] — {report.changed} changed, "
        f"{report.merged} merged, {report.errors} errored\n"
    )
    for o in report.outcomes:
        if o.error:
            rprint(f"  [red]✗[/red] {o.project} · {o.decision_id[:8]} — {o.error}")
        elif o.changed:
            arrow = f"{o.before or 'unknown'} → [bold]{o.after}[/bold]"
            color = "green" if o.after == "merged" else "yellow"
            rprint(f"  [{color}]↻[/{color}] {o.project} · {o.decision_id[:8]} — {arrow}")
        else:
            rprint(f"  [dim]·[/dim] {o.project} · {o.decision_id[:8]} — unchanged ({o.after})")


@app.command()
def dashboard(
    port: int = typer.Option(8501, "--port", help="Port to bind Streamlit to."),
    headless: bool = typer.Option(
        False, "--headless/--no-headless", help="Run without opening a browser tab."
    ),
) -> None:
    """Launch the Streamlit operator dashboard (agents grid, decisions, sprint board)."""
    import importlib.util
    import subprocess
    import sys

    if importlib.util.find_spec("streamlit") is None:
        rprint(
            "[red]The dashboard needs Streamlit.[/red] "
            'Install it with: [bold]uv pip install -e ".\[dashboard]"[/bold]'
        )
        raise typer.Exit(1)

    app_path = Path(__file__).parent / "dashboard" / "app.py"
    if not app_path.exists():
        rprint(f"[red]Dashboard app not found at {app_path}[/red]")
        raise typer.Exit(1)

    cmd = [
        sys.executable,
        "-m",
        "streamlit",
        "run",
        str(app_path),
        "--server.port",
        str(port),
    ]
    if headless:
        cmd += ["--server.headless", "true"]

    rprint(f"[bold]Launching dashboard[/bold] on http://localhost:{port}")
    rprint("[dim]Press Ctrl-C to stop.[/dim]\n")
    try:
        subprocess.run(cmd, check=False)
    except KeyboardInterrupt:
        pass


@audit_app.command("list")
def audit_list(
    severity: str = typer.Option("all", help="all|advisory|medium|high"),
    project: str = typer.Option(None, "--project", "-p"),
    open_only: bool = typer.Option(True, "--open/--all-statuses"),
) -> None:
    """List audit findings (default: open only)."""
    from minions.audit.store_factory import make_audit_findings_store

    store = make_audit_findings_store(AUDIT_FINDINGS_PATH)
    findings = store.list_open() if open_only else store.list_all()
    if severity != "all":
        findings = [f for f in findings if f.severity == severity]
    if project is not None:
        findings = [f for f in findings if f.source_project == project]
    if not findings:
        rprint("[dim]no findings match[/dim]")
        return
    table = Table(title=f"Audit findings ({len(findings)})")
    table.add_column("ID")
    table.add_column("When (UTC)")
    table.add_column("Project")
    table.add_column("Severity")
    table.add_column("Auditor")
    table.add_column("Summary")
    for f in sorted(findings, key=lambda x: x.created_at, reverse=True):
        sev_color = {"high": "red", "medium": "yellow", "advisory": "cyan"}.get(f.severity, "white")
        table.add_row(
            str(f.id)[:8],
            f.created_at.strftime("%m-%d %H:%M"),
            f.source_project or "—",
            f"[{sev_color}]{f.severity}[/{sev_color}]",
            f.auditor_role,
            f.summary[:60],
        )
    console.print(table)


@audit_app.command("show")
def audit_show(finding_id: str = typer.Argument(...)) -> None:
    """Show full detail of one finding."""
    from minions.audit.store_factory import make_audit_findings_store

    store = make_audit_findings_store(AUDIT_FINDINGS_PATH)
    matches = [f for f in store.list_all() if str(f.id).startswith(finding_id)]
    if not matches:
        rprint(f"[red]no finding with id prefix '{finding_id}'[/red]")
        raise typer.Exit(1)
    if len(matches) > 1:
        rprint("[red]ambiguous prefix — matches:[/red]")
        for m in matches:
            rprint(f"  {m.id}")
        raise typer.Exit(1)
    f = matches[0]
    sev_color = {"high": "red", "medium": "yellow", "advisory": "cyan"}.get(f.severity, "white")
    rprint(f"\n[bold]{f.summary}[/bold]")
    rprint(
        f"[dim]id:[/dim]      {f.id}\n"
        f"[dim]severity:[/dim] [{sev_color}]{f.severity}[/{sev_color}]\n"
        f"[dim]category:[/dim] {f.category.value}\n"
        f"[dim]project:[/dim]  {f.source_project or '—'}\n"
        f"[dim]decision:[/dim] {f.source_decision_id or '—'}\n"
        f"[dim]PR:[/dim]       {f.source_pr_url or '—'}\n"
        f"[dim]auditor:[/dim]  {f.auditor_role} ({f.auditor_agent_id})\n"
        f"[dim]status:[/dim]   {f.status.value}\n"
        f"[dim]created:[/dim]  {f.created_at}\n"
    )
    rprint("[bold]Evidence[/bold]")
    rprint(f.evidence)
    rprint("\n[bold]Recommendation[/bold]")
    rprint(f.recommendation)


def _window_correction_inputs() -> tuple[Any, Any, list[Any]]:
    """(decision store, terminal store, every decision) for window corrections."""
    from minions.scheduled.sprint_close import make_close_stores

    store = _store()
    _receipts, _claims, terminal = make_close_stores()
    return store, terminal, list(store.list_all())


@audit_app.command("window-corrections")
def audit_window_corrections(
    project: str = typer.Option(None, "--project", "-p"),
) -> None:
    """List closed sprints whose window was frozen from creation, not approval.

    Read-only: lists what ``minions audit correct-window`` would re-judge,
    and any correction already stored beside the original records."""
    from minions.sprint_audit.window_correction import plan_corrections
    from minions.window_corrections.store_factory import make_window_correction_store

    _store_, terminal, decisions = _window_correction_inputs()
    if project is not None:
        decisions = [d for d in decisions if d.project == project]

    def closed(d: Any) -> bool:
        return (
            terminal.terminal_for(
                tenant_id=str(d.tenant_id or ""), project=d.project, decision_id=str(d.id)
            )
            is not None
        )

    plans = plan_corrections(decisions, closed=closed)
    if not plans:
        rprint("[dim]no closed sprint needs a window correction[/dim]")
        return
    corrections = make_window_correction_store()
    table = Table(title=f"Sprints closed on a creation-time window ({len(plans)})")
    table.add_column("Decision")
    table.add_column("Project")
    table.add_column("Sprint")
    table.add_column("Moved")
    table.add_column("Ended before approval")
    table.add_column("Correction")
    for p in plans:
        stored = corrections.for_decision(p.tenant_id, p.decision_id)
        table.add_row(
            p.decision_id[:8],
            p.project,
            str(p.sprint_number),
            f"{p.shift.total_seconds() / 3600:.1f}h",
            "yes" if p.original_ended_before_approval else "no",
            stored[-1].corrected.get("floor", {}).get("verdict", "stored") if stored else "—",
        )
    rprint(table)


@audit_app.command("correct-window")
def audit_correct_window(
    decision_id: str = typer.Argument(..., help="The sprint's decision id."),
    dry_run: bool = typer.Option(True, "--dry-run/--no-dry-run"),
) -> None:
    """Re-judge one sprint on its approval-time window.

    Dry run by default: reads the sprint's tasks, runs and pull requests
    (read-only) and prints the corrected verdicts. ``--no-dry-run`` also
    stores ONE correction record beside the original close records. The
    original audit, floor, lead and terminal records are never changed;
    no question is filed and planning is not re-gated."""
    from minions.crews.engineer_runs_store_factory import make_engineer_runs_store
    from minions.models.manifest import load_active_manifests
    from minions.questions.store_factory import make_question_store
    from minions.runs.api import resolve_tenant
    from minions.sprint_audit.store_factory import make_sprint_audit_store
    from minions.sprint_audit.window_correction import plan_correction
    from minions.tasks.store_factory import make_task_store
    from minions.window_corrections.apply import build_correction, store_correction
    from minions.window_corrections.store_factory import make_window_correction_store

    store, terminal, decisions = _window_correction_inputs()
    matches = [d for d in decisions if str(d.id).startswith(decision_id)]
    if len(matches) != 1:
        rprint(f"[red]{len(matches)} decisions match '{decision_id}'[/red]")
        raise typer.Exit(1)
    d = matches[0]
    plan = plan_correction(d)
    if plan is None:
        rprint("[dim]this sprint's window already starts at its approval: nothing to correct[/dim]")
        return
    original_terminal = terminal.terminal_for(
        tenant_id=plan.tenant_id, project=plan.project, decision_id=plan.decision_id
    )
    if original_terminal is None:
        rprint("[yellow]this sprint has not closed yet; it closes on the right window now[/yellow]")
        return
    manifests = load_active_manifests(PROJECTS_DIR)
    manifest = next(
        (m for m in manifests.values() if (m.tenant_id, m.name) == (d.tenant_id, d.project)),
        None,
    )
    gh = _open_github_client(manifest, required=False) if manifest is not None else None
    if gh is None:
        rprint("[red]no GitHub client for this project; nothing was judged[/red]")
        raise typer.Exit(1)
    tasks = list(make_task_store(TASKS_PATH).list_by_decision(d.id))
    runs = {
        str(r.task_id): r
        for r in make_engineer_runs_store(ENGINEER_RUNS_PATH).list_all()
        if getattr(r, "task_id", None)
    }
    tenant = resolve_tenant(d.tenant_id)
    original_audit = (
        make_sprint_audit_store().for_decision(tenant, str(d.id)) if tenant is not None else None
    )
    result, record = build_correction(
        plan,
        decision=d,
        decisions=decisions,
        tasks=tasks,
        runs_by_task=runs,
        gh=gh,
        questions=make_question_store(QUESTIONS_PATH).list_all(),
        original_audit=original_audit,
        original_terminal=original_terminal,
        applied_by="operator:cli",
    )
    rprint(result.summary())
    if dry_run:
        rprint("[dim]dry run: no correction stored (pass --no-dry-run to store it)[/dim]")
        return
    if store_correction(make_window_correction_store(), record):
        rprint(f"[green]correction stored beside the original records: {record.id}[/green]")
    else:
        rprint("[dim]a correction under this rules version was already stored; kept as is[/dim]")


@cost_app.command("holds")
def cost_holds(
    tenant: str | None = typer.Option(None, help="Only this tenant's holds."),
    project: str | None = typer.Option(None, help="Only this project's holds."),
) -> None:
    """List live budget holds with their age (open, or usage unknown).

    A hold reserves headroom before a paid call; it is not spend. A hold
    whose usage is unknown keeps counting until it is released."""
    from datetime import UTC, datetime

    from minions.budget_holds.store_factory import make_hold_store

    now = datetime.now(tz=UTC)
    holds = make_hold_store().live(tenant_id=tenant, project=project)
    if not holds:
        rprint("[dim]no live budget holds[/dim]")
        return
    table = Table(title="Live budget holds")
    for col in ("Hold", "Tenant", "Project", "Operation", "Status", "Held (USD)", "Age"):
        table.add_column(col, justify="right" if col == "Held (USD)" else "left")
    for h in holds:
        age = h.age_seconds(now)
        table.add_row(
            h.id,
            h.tenant_id,
            h.project,
            h.operation,
            h.status + (f" ({h.reason})" if h.reason else ""),
            f"${h.remaining_usd:.4f}",
            f"{age / 3600:.1f} h" if age >= 3600 else f"{age / 60:.0f} min",
        )
    console.print(table)


@cost_app.command("release-hold")
def cost_release_hold(
    hold_id: str = typer.Argument(..., help="The hold to release."),
    reason: str = typer.Option(..., help="Why it is released (recorded on the hold)."),
    yes: bool = typer.Option(False, "--yes", help="Release it; without this, only show it."),
) -> None:
    """Release a live budget hold so it stops counting against the budget.

    The operator's release: the only way a hold whose usage is unknown stops
    counting. Dry run unless --yes."""
    from datetime import UTC, datetime

    from minions.budget_holds.store_factory import make_hold_store

    store = make_hold_store()
    hold = store.get(hold_id)
    if hold is None:
        rprint(f"[red]no budget hold {hold_id}[/red]")
        raise typer.Exit(1)
    if not yes:
        rprint(
            f"would release {hold.id} ({hold.project}, {hold.operation}, {hold.status}, "
            f"${hold.remaining_usd:.4f} held); pass --yes to release it"
        )
        return
    released = store.release(hold_id, reason, now=datetime.now(tz=UTC))
    rprint(f"released {released.id}: {released.reason}")


@cost_app.command("tail")
def cost_tail(n: int = typer.Option(20, help="Show the last N entries.")) -> None:
    """Show the last N entries from the cost log."""
    from minions.cost import read_log

    entries = read_log(COST_LOG_PATH)
    if not entries:
        rprint("[dim]no cost entries yet — run a non-dry-run command first[/dim]")
        return
    table = Table(title=f"Cost log — last {min(n, len(entries))}")
    table.add_column("When (UTC)")
    table.add_column("Project")
    table.add_column("Role", no_wrap=True)
    table.add_column("Model")
    table.add_column("In", justify="right")
    table.add_column("Out", justify="right")
    table.add_column("USD", justify="right")
    for e in entries[-n:]:
        table.add_row(
            e.timestamp.strftime("%m-%d %H:%M:%S"),
            e.project or "[dim]—[/dim]",
            e.role or "[dim]—[/dim]",
            e.model.split("/")[-1][:24],
            str(e.input_tokens),
            str(e.output_tokens),
            f"${e.cost_usd:.4f}",
        )
    console.print(table)


@db_app.command("status")
def db_status() -> None:
    """Show whether a Postgres URL resolves and which migrations are applied."""
    from minions.db.connection import connect, get_database_url, has_database_url
    from minions.db.migrate import _migration_files, applied_migrations

    if not has_database_url():
        rprint("[yellow]No database URL configured.[/yellow]")
        rprint(
            "[dim]Set MINIONS_DATABASE_URL or DATABASE_URL, or store secret 'database-url'.[/dim]"
        )
        raise typer.Exit(1)

    url = get_database_url()
    # Hide password component when echoing.
    masked = url
    if "@" in url and "://" in url:
        scheme, rest = url.split("://", 1)
        creds, host = rest.split("@", 1)
        if ":" in creds:
            user = creds.split(":", 1)[0]
            masked = f"{scheme}://{user}:***@{host}"
    rprint(f"[bold]Database:[/bold] {masked}")

    try:
        with connect() as conn:
            applied = applied_migrations(conn)
    except Exception as e:  # noqa: BLE001
        rprint(f"[red]Connection failed:[/red] {e}")
        raise typer.Exit(1) from None

    rprint("\n[bold]Migrations:[/bold]")
    for filename, _ in _migration_files():
        mark = "[green]✓[/green]" if filename in applied else "[yellow]·[/yellow]"
        rprint(f"  {mark} {filename}")


@db_app.command("migrate")
def db_migrate() -> None:
    """Apply any pending SQL migrations forward-only."""
    from minions.db.migrate import apply_migrations

    try:
        applied = apply_migrations()
    except Exception as e:  # noqa: BLE001
        rprint(f"[red]Migration failed:[/red] {e}")
        raise typer.Exit(1) from None

    if not applied:
        rprint("[dim]No migrations to apply — schema is up to date.[/dim]")
        return
    for name in applied:
        rprint(f"[green]✓[/green] applied {name}")


@db_app.command("backfill")
def db_backfill() -> None:
    """Copy decisions / audit findings / engineer runs from JSON into Postgres (idempotent)."""
    from minions.approval.store_postgres import PostgresDecisionStore
    from minions.audit.store import AuditFindingStore
    from minions.audit.store_postgres import PostgresAuditFindingStore
    from minions.crews.engineer_runs_store import EngineerRunStore
    from minions.crews.engineer_runs_store_postgres import PostgresEngineerRunStore

    moved = 0

    if DECISION_STORE_PATH.exists():
        src = DecisionStore(DECISION_STORE_PATH)
        dst = PostgresDecisionStore()
        items = src.list_all()
        for d in items:
            dst.save(d)
        if items:
            rprint(f"[green]✓[/green] decisions: {len(items)} rows")
            moved += len(items)

    if AUDIT_FINDINGS_PATH.exists():
        a_src = AuditFindingStore(AUDIT_FINDINGS_PATH)
        a_dst = PostgresAuditFindingStore()
        items_a = a_src.list_all()
        for f in items_a:
            a_dst.save(f)
        if items_a:
            rprint(f"[green]✓[/green] audit_findings: {len(items_a)} rows")
            moved += len(items_a)

    if ENGINEER_RUNS_PATH.exists():
        e_src = EngineerRunStore(ENGINEER_RUNS_PATH)
        e_dst = PostgresEngineerRunStore()
        items_e = e_src.list_all()
        for r in items_e:
            e_dst.update(r)
        if items_e:
            rprint(f"[green]✓[/green] engineer_runs: {len(items_e)} rows")
            moved += len(items_e)

    # Append-only ledgers.
    cost_path = REPO_ROOT / "data" / "local" / "cost_log.jsonl"
    if cost_path.exists():
        from minions import cost as cost_module

        # Force JSONL read by passing the path explicitly, then bulk-write to PG.
        entries = cost_module.read_log(cost_path)
        if entries:
            for entry in entries:
                cost_module._pg_append(entry)
            rprint(f"[green]✓[/green] cost_log: {len(entries)} rows")
            moved += len(entries)

    activity_path = REPO_ROOT / "data" / "local" / "activity.jsonl"
    if activity_path.exists():
        from minions import activity as activity_module

        events = activity_module.read_log(activity_path)
        if events:
            for ev in events:
                activity_module._pg_append(ev)
            rprint(f"[green]✓[/green] activity_log: {len(events)} events")
            moved += len(events)

    if moved == 0:
        rprint("[dim]Nothing to backfill — all JSON stores empty or absent.[/dim]")
    else:
        rprint(f"\n[bold]Total:[/bold] {moved} rows backfilled to Postgres.")


# ---- War Room mode (openspec war-room-mode, #178) -------------------------------------


def _war_room_tenant(tenant: str | None) -> str:
    """The tenant a war-room command acts for: ``--tenant``, else the founder."""
    tid = tenant or os.environ.get("MINIONS_FOUNDER_TENANT_ID") or ""
    if not tid:
        rprint("[red]no tenant: pass --tenant or set MINIONS_FOUNDER_TENANT_ID[/red]")
        raise typer.Exit(2)
    return tid


@war_room_app.command("status")
def war_room_status(
    tenant: str | None = typer.Option(None, "--tenant", help="Tenant id (default: founder)."),
) -> None:
    """Show the live war room, if any, and the last few."""
    from minions.war_room.store_factory import make_war_room_store

    tid = _war_room_tenant(tenant)
    store = make_war_room_store()
    live = store.live(tid)
    if live is None:
        rprint("No war room is live.")
    else:
        rprint(f"[bold red]WAR ROOM[/bold red] on [bold]{live.project}[/bold]: {live.outcome}")
        rprint(f"  ends {live.ends_at.isoformat()} · declared by {live.declared_by}")
    for r in store.recent(tid, limit=5):
        if live is not None and r.id == live.id:
            continue
        rprint(
            f"  [dim]{r.created_at:%Y-%m-%d} {r.project}: {r.outcome} ({r.end_reason or r.status})[/dim]"
        )


@war_room_app.command("declare")
def war_room_declare(
    project: str = typer.Argument(..., help="Project the push is on."),
    outcome: str = typer.Option(..., "--outcome", help="One line: what done looks like."),
    hours: float = typer.Option(48, "--hours", help="Time box in hours (max 168)."),
    tenant: str | None = typer.Option(None, "--tenant", help="Tenant id (default: founder)."),
    by: str = typer.Option("operator", "--by", help="Who declared it, for the record."),
) -> None:
    """Declare a war room on one project. Refused while another is live."""
    from minions.war_room.models import WarRoom, WarRoomError, time_box_end
    from minions.war_room.store_factory import make_war_room_store

    tid = _war_room_tenant(tenant)
    try:
        room = WarRoom(
            tenant_id=tid, project=project, outcome=outcome,
            ends_at=time_box_end(hours), declared_by=by,
        )  # fmt: skip
        make_war_room_store().declare(room)
    except (WarRoomError, ValueError) as e:
        rprint(f"[red]{e}[/red]")
        raise typer.Exit(1) from e
    rprint(f"[bold red]WAR ROOM[/bold red] declared on {project} until {room.ends_at.isoformat()}")


@war_room_app.command("end")
def war_room_end(
    reason: str = typer.Option("ended by the owner", "--reason"),
    tenant: str | None = typer.Option(None, "--tenant", help="Tenant id (default: founder)."),
) -> None:
    """End the live war room; the weekly cadence resumes."""
    from minions.war_room.store_factory import make_war_room_store

    ended = make_war_room_store().end(_war_room_tenant(tenant), reason)
    if ended is None:
        rprint("No war room was active.")
        return
    rprint(f"War room on {ended.project} ended: {reason}")


@initiative_app.command("capacity")
def initiative_capacity(
    project: str | None = typer.Argument(None, help="One project (default: all)."),
) -> None:
    """Which projects have room for the crew to take on work by itself. No LLM calls."""
    from minions.approval.store_factory import make_decision_store
    from minions.crews.engineer_runs_store_factory import make_engineer_runs_store
    from minions.initiative.capacity import gather, kill_switch_on
    from minions.initiative.store_factory import make_initiative_store
    from minions.tasks.store_factory import make_task_store

    if kill_switch_on():
        rprint("[yellow]MINIONS_INITIATIVE is off: initiative is stopped everywhere.[/yellow]")
    manifests = load_active_manifests(PROJECTS_DIR)
    if project is not None:
        manifests = {k: m for k, m in manifests.items() if m.name == project}
        if not manifests:
            rprint(f"[red]no active project named {project}[/red]")
            raise typer.Exit(1)
    store = make_initiative_store()
    tasks = make_task_store(TASKS_PATH)
    decisions = make_decision_store(DECISION_STORE_PATH)
    runs = make_engineer_runs_store(ENGINEER_RUNS_PATH)
    for _, m in sorted(manifests.items()):
        cap = gather(
            m,
            initiative_store=store,
            task_store=tasks,
            decision_store=decisions,
            engineer_runs_store=runs,
        )
        mark = "[green]✓[/green]" if cap.has_capacity else "[dim]·[/dim]"
        rprint(f"{mark} [bold]{m.name}[/bold] — {cap.summary()}")


@initiative_app.command("pause")
def initiative_pause(
    project: str = typer.Argument(..., help="Project to pause initiative on."),
    reason: str = typer.Option(..., "--reason", help="Why, for the record."),
    tenant: str | None = typer.Option(None, "--tenant", help="Tenant id (default: founder)."),
) -> None:
    """Stop the crew taking on work by itself on one project."""
    from minions.initiative.models import InitiativePause
    from minions.initiative.store_factory import make_initiative_store

    tid = _war_room_tenant(tenant)
    make_initiative_store().pause(InitiativePause(tenant_id=tid, project=project, reason=reason))
    rprint(f"Initiative paused on {project}: {reason}")


@initiative_app.command("resume")
def initiative_resume(
    project: str = typer.Argument(..., help="Project to resume initiative on."),
    tenant: str | None = typer.Option(None, "--tenant", help="Tenant id (default: founder)."),
) -> None:
    """Let the crew take on work by itself again on one project."""
    from minions.initiative.store_factory import make_initiative_store

    if make_initiative_store().resume(_war_room_tenant(tenant), project):
        rprint(f"Initiative resumed on {project}.")
    else:
        rprint(f"Initiative was not paused on {project}.")


@initiative_app.command("eval")
def initiative_eval(
    ask: bool = typer.Option(
        False,
        "--ask/--no-ask",
        help="Run the real Manager and Principal Engineer on every case "
        "(about $0.03 a case). Default: replay each case's reference reply, no model call.",
    ),
    case: str | None = typer.Option(None, "--case", help="One case id."),
) -> None:
    """Score initiative triage on the labelled cases (#337 task 4.4).

    Precision (grounded and labelled proposals over all proposals) must be at
    least 70%, and nothing on a protected path may be tiered auto.
    """
    from minions.initiative.evals import TENANT, _manifest, load_cases, run_eval
    from minions.initiative.triage import role_call

    cases = load_cases()
    if case is not None:
        cases = [c for c in cases if c.id == case]
        if not cases:
            rprint(f"[red]no eval case named {case}[/red]")
            raise typer.Exit(1)
    call_for = None
    if ask:
        try:
            call = role_call(_manifest(), TENANT, api_key=get_anthropic_api_key())
        except SecretNotFound as e:
            rprint(f"[red]Missing API key:[/red] {e}")
            raise typer.Exit(1) from e

        def call_for(_case: object) -> object:
            return call

    report = run_eval(cases, call_for=call_for)
    rprint(report.to_markdown())
    if not report.passed:
        raise typer.Exit(1)


@initiative_app.command("signals")
def initiative_signals(
    project: str = typer.Argument(..., help="Project to collect signals for."),
    tree: bool = typer.Option(
        False, "--tree/--no-tree", help="Clone or use the working tree (enables the TODO scan)."
    ),
    checks: bool = typer.Option(
        False,
        "--checks/--no-checks",
        help="Also run the project's install, typecheck and lint (slow; needs --tree).",
    ),
) -> None:
    """Collect initiative signals for one project. Read-only: no LLM calls, no writes."""
    from minions.dossiers.store_factory import make_dossier_store
    from minions.initiative.collect import CollectContext, collect_signals
    from minions.initiative.collectors import DEFAULT_COLLECTORS
    from minions.initiative.readers import (
        dossier_reader,
        health_samples_reader,
        learning_facts_reader,
    )
    from minions.war_room.priority import tenant_for

    manifests = [m for m in load_active_manifests(PROJECTS_DIR).values() if m.name == project]
    if not manifests:
        rprint(f"[red]no active project named {project}[/red]")
        raise typer.Exit(1)
    if len(manifests) > 1:
        rprint(f"[red]{project} names more than one tenant's project; be specific[/red]")
        raise typer.Exit(1)
    m = manifests[0]
    tid = tenant_for(m.tenant_id)
    if tid is None:
        rprint("[red]no tenant: set MINIONS_FOUNDER_TENANT_ID[/red]")
        raise typer.Exit(2)
    repo_root = None
    if tree or checks:
        from minions.working_tree import resolve_working_tree

        repo_root = resolve_working_tree(m, cache_dir=REPO_ROOT / "data" / "repos")
    run_checks = None
    if checks and repo_root is not None:
        from minions.preflight.runner import run_checks as _run_checks

        root = repo_root

        def run_checks() -> object:
            return _run_checks(manifest=m, repo_clone=root)

    ctx = CollectContext(
        manifest=m,
        tenant_id=tid,
        gh=_open_github_client(m, required=False),
        repo_root=repo_root,
        health_samples=health_samples_reader(tid, m.name),
        learning_facts=learning_facts_reader(tid, m.name),
        dossier_markdown=dossier_reader(make_dossier_store(DOSSIER_DRAFTS_PATH), m.name, tid),
        run_checks=run_checks,  # type: ignore[arg-type]
    )
    result = collect_signals(ctx, DEFAULT_COLLECTORS)
    for s in sorted(result.signals, key=lambda s: (-s.strength, s.source)):
        rprint(f"[bold]{s.source}[/bold] ({s.strength:.1f}) {s.title}")
        for e in s.evidence[:3]:
            quote = f" — {e.quote}" if e.quote else ""
            rprint(f"    [dim]{e.id} {e.kind} {e.ref}{quote}[/dim]")
    rprint("")
    for r in result.reports:
        state = r.error or (f"skipped: {r.skipped}" if r.skipped else f"{r.signals} signal(s)")
        rprint(f"[dim]{r.name}: {state} ({r.seconds:g}s)[/dim]")


if __name__ == "__main__":
    app()


@settings_app.command("backfill")
def settings_backfill(
    dry_run: bool = typer.Option(
        True, "--dry-run/--no-dry-run", help="Report only (default). --no-dry-run writes."
    ),
) -> None:
    """Write each project's settings from its manifest, once (project-settings D6).

    Projects that already have settings are left alone. Founder projects get
    crew merges for low and medium risk: high-risk PRs then come to the owner.
    Prints counts only, never project names.
    """
    from minions.settings.backfill import run_backfill

    founder = (os.environ.get("MINIONS_FOUNDER_TENANT_ID") or "").strip() or None
    report = run_backfill(
        load_active_manifests(PROJECTS_DIR).values(),
        make_settings_store(),
        founder_tenant_id=founder,
        dry_run=dry_run,
    )
    for line in report.lines():
        typer.echo(line)
    for err in report.errors[:5]:
        typer.echo(f"  error: {err}", err=True)
    if not founder:
        typer.echo("  note: MINIONS_FOUNDER_TENANT_ID is unset, so founder projects were skipped.")
    if report.errors:
        raise typer.Exit(1)


@kpis_app.command("show")
def kpis_show(
    project: str = typer.Argument(...),
    tenant: str | None = typer.Option(
        None, "--tenant", help="Workspace id; default the founder's."
    ),
) -> None:
    """Show a project's KPIs: latest value, change over 14 days, and how fresh they are."""
    from datetime import UTC, datetime, timedelta

    from minions.kpis.model import is_stale
    from minions.kpis.store_factory import make_kpi_store

    tid = tenant or (os.environ.get("MINIONS_FOUNDER_TENANT_ID") or "").strip()
    if not tid:
        typer.echo("No workspace: pass --tenant, or set MINIONS_FOUNDER_TENANT_ID.")
        raise typer.Exit(1)
    store = make_kpi_store()
    now = datetime.now(tz=UTC)
    defs = [d for d in store.defs(tid, project) if d.active]
    if not defs:
        typer.echo("No KPIs yet: they are computed once a day by the execute sweep.")
        return
    by_key: dict[str, list] = {}
    for v in store.values_since(tid, project, (now - timedelta(days=14)).date()):
        by_key.setdefault(v.key, []).append(v)
    computed = store.computed_at(tid, project)
    stale = is_stale(computed, now)
    typer.echo(
        f"Computed {computed:%Y-%m-%d %H:%M} UTC" + (" (STALE)" if stale else "")
        if computed
        else "Never computed (STALE)"
    )
    for d in defs:
        rows = by_key.get(d.key, [])
        last = rows[-1] if rows else None
        if last is None or last.value is None:
            line = f"not measured: {last.reason if last else 'no value yet'}"
        else:
            first = next((r.value for r in rows if r.value is not None), None)
            change = "" if first is None or first == last.value else f" ({last.value - first:+.1f})"
            line = f"{last.value:g} {d.unit}{change}, {last.samples} samples"
        target = f"  target {d.target:g}" if d.target is not None else ""
        typer.echo(f"{d.label}: {line}{target}")


@resilience_app.command("observe")
def resilience_observe(
    project: str = typer.Argument(..., help="The project's name in that workspace."),
    tenant: str | None = typer.Option(
        None, "--tenant", help="Workspace id; default the founder's."
    ),
) -> None:
    """Read a project's picture from GitHub and print it with what the
    detectors see. Read-only: no store writes, no GitHub writes, no
    notifications and no LLM (startup identity checks still run). Attempts
    and delivery facts have no loader yet and show as unknown.

    Trusted operator-only command: ``--tenant`` is taken on the operator's
    word, not as end-user authentication. Even so, the lookup never reads
    other workspaces: a conflicting active scope is refused first, then the
    one project row is read inside the workspace's tenant scope (RLS), and
    its canonical project and repository are checked before any token is
    used."""
    from datetime import UTC, datetime
    from uuid import UUID

    from minions.db.connection import active_tenant, tenant_scope
    from minions.intelligence.live import resolve_canonical
    from minions.resilience import Scope, coalesce, detect_all, registry, render_picture
    from minions.resilience.loader import load_picture

    raw_tid = (tenant or os.environ.get("MINIONS_FOUNDER_TENANT_ID") or "").strip()
    try:
        tid = str(UUID(raw_tid))
    except ValueError:
        typer.echo("No workspace: pass --tenant <workspace id>, or set MINIONS_FOUNDER_TENANT_ID.")
        raise typer.Exit(1) from None
    current = active_tenant()
    if current is not None and current != tid:
        typer.echo("Another workspace is active here; refusing to read a different one.")
        raise typer.Exit(1)
    now = datetime.now(tz=UTC)
    with tenant_scope(tid):
        manifest = registry.scoped_manifest(tid, project)
        if manifest is None or str(getattr(manifest, "tenant_id", "") or "") != tid:
            typer.echo(f"No project {project!r} in that workspace.")
            raise typer.Exit(1)
        canonical, why = resolve_canonical(manifest)
        if canonical is None:
            typer.echo(f"Cannot read {project!r}: {why}.")
            raise typer.Exit(1)
        if str(canonical.ref.tenant_id) != tid:
            typer.echo(f"Cannot read {project!r}: its canonical record is another workspace's.")
            raise typer.Exit(1)
        client = _open_github_client(manifest)
        if client is None:
            raise typer.Exit(1)
        with client:
            if client.repo.lower() != canonical.repo.lower():
                typer.echo(
                    "Cannot read: the client is not for the project's canonical repository."
                )
                raise typer.Exit(1)
            scope = Scope(tid, str(canonical.ref.project_id), canonical.repo)
            picture = load_picture(client, scope, now)
    observations = detect_all(picture, now)
    concerns = coalesce(observations)
    typer.echo(render_picture(picture, concerns, now=now))
    if not observations:
        typer.echo("Detectors: nothing observed.")
    for o in observations:
        typer.echo(f"- {o.detector}: {o.label} ({o.reason})")
