"""One fleet per database (beta design rule 1)."""

from __future__ import annotations

from typing import Any

import pytest

from minions.db import tolerant
from minions.db.tolerant import parse_rows
from minions.models.agile import AgileRitualRecord
from minions.models.decision import Decision

FOUNDER = "22042ccc-806e-4a95-97d8-cc3339d23023"
OTHER = "fc6c42ab-119b-4dd2-96f1-ad379983cb71"


def _decision_payload(**kw: Any) -> dict[str, Any]:
    base = {
        "project": "twin",
        "type": "feature",
        "summary": "s",
        "rationale": "r",
        "proposer_role": "manager",
        "proposer_agent_id": "manager@twin",
    }
    base.update(kw)
    return base


def test_a_row_from_a_newer_writer_is_skipped_not_fatal() -> None:
    """Dec 21: one dossier_merge row failed every founder sweep in the
    older fleet. A list read now skips the row it can't parse."""
    rows = [
        (_decision_payload(summary="ok one"),),
        (_decision_payload(type="from_the_future", id="bad-row"),),
        (_decision_payload(summary="ok two"),),
    ]
    before = tolerant.SKIPPED.get("decisions", 0)
    out = parse_rows("decisions", rows, lambda r: Decision.model_validate(r[0]))
    assert [d.summary for d in out] == ["ok one", "ok two"]
    assert tolerant.SKIPPED["decisions"] == before + 1


def test_the_legacy_sprint_review_ritual_still_reads() -> None:
    rec = AgileRitualRecord.model_validate(
        {
            "project": "twin",
            "ritual": "sprint_review",
            "period_start": "2026-11-30T00:00:00Z",
            "period_end": "2026-11-30T01:00:00Z",
            "summary": "s",
        }
    )
    assert rec.ritual == "sprint_review"


@pytest.mark.parametrize(
    ("flag", "tenant", "expected"),
    [
        ("1", FOUNDER, "operator-pat"),  # the worker owns the founder: PAT
        ("", FOUNDER, None),  # not cut over: fails closed as before
        ("1", OTHER, None),  # any other tenant: never the operator's token
    ],
)
def test_only_the_founder_falls_back_to_the_operator_token(
    monkeypatch: pytest.MonkeyPatch, flag: str, tenant: str, expected: str | None
) -> None:
    from minions.github import app_auth

    def missing(tid: str) -> int:
        raise app_auth.TenantInstallationMissingError(f"no installation for {tid}")

    monkeypatch.setattr(app_auth, "_load_installation_id", missing)
    monkeypatch.setattr("minions.github.auth.get_github_token", lambda **_k: "operator-pat")
    monkeypatch.setenv("MINIONS_FOUNDER_ON_WORKER", flag)
    monkeypatch.setenv("MINIONS_FOUNDER_TENANT_ID", FOUNDER)

    if expected is None:
        with pytest.raises(app_auth.TenantInstallationMissingError):
            app_auth.get_installation_token(tenant)
    else:
        assert app_auth.get_installation_token(tenant) == expected


def test_scheduler_and_execute_exclude_the_founder_unless_the_worker_owns_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both reads pass the switch into SQL, so with it off the founder's
    projects are never scheduled or claimed by the worker."""
    from minions.scheduled import scheduler, tenant_execute

    seen: list[tuple[str, Any]] = []

    class _Cur:
        def __enter__(self) -> _Cur:
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def execute(self, sql: str, params: Any = None) -> None:
            seen.append((sql, params))

        def fetchall(self) -> list[Any]:
            return []

    class _Conn:
        def __enter__(self) -> _Conn:
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def cursor(self) -> _Cur:
            return _Cur()

    monkeypatch.setattr("minions.db.connection.connect", lambda: _Conn())
    monkeypatch.setattr(tenant_execute, "connect", lambda: _Conn())
    for flag, want in (("", False), ("1", True)):
        seen.clear()
        monkeypatch.setenv("MINIONS_FOUNDER_ON_WORKER", flag)
        scheduler.load_scheduler_inputs()
        tenant_execute.list_tenant_projects()
        tenant_execute.list_tenant_projects(OTHER)
        founder_reads = [p for sql, p in seen if "NOT t.founder" in sql]
        assert len(founder_reads) == 3
        assert all(want in (p if isinstance(p, tuple) else (p,)) for p in founder_reads)
