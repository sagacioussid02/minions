"""War Room mode, chunk 1: the record (openspec war-room-mode D1, #178)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from minions.war_room.models import WarRoom, WarRoomError, time_box_end
from minions.war_room.store import WarRoomStore

T1 = "00000000-0000-0000-0000-000000000001"
T2 = "00000000-0000-0000-0000-000000000002"
NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
REPO_ROOT = Path(__file__).resolve().parents[1]


def _room(tenant: str = T1, *, hours: float = 48, now: datetime = NOW, **kw: object) -> WarRoom:
    return WarRoom(
        tenant_id=tenant, project=kw.pop("project", "demo-site"),  # type: ignore[arg-type]
        outcome=kw.pop("outcome", "Checkout works end to end"),  # type: ignore[arg-type]
        ends_at=time_box_end(hours, now), declared_by="owner", created_at=now, **kw,  # type: ignore[arg-type]
    )  # fmt: skip


def test_a_war_room_is_live_inside_its_time_box_only() -> None:
    room = _room(hours=24)
    assert room.is_live(NOW)
    assert room.is_live(NOW + timedelta(hours=23, minutes=59))
    assert not room.is_live(NOW + timedelta(hours=24))
    room.status = "ended"
    assert not room.is_live(NOW)


def test_the_outcome_is_one_trimmed_line() -> None:
    assert _room(outcome="  Checkout\n works   end to end ").outcome == "Checkout works end to end"
    with pytest.raises(ValidationError):
        _room(outcome="   ")
    with pytest.raises(ValidationError):
        _room(outcome="x" * 201)


@pytest.mark.parametrize("hours", [0, -1, 169])
def test_a_bad_time_box_is_refused(hours: float) -> None:
    with pytest.raises(WarRoomError):
        time_box_end(hours, NOW)


def test_declare_end_and_recent_round_trip(tmp_path: Path) -> None:
    store = WarRoomStore(tmp_path / "war_rooms.json")
    room = store.declare(_room())
    live = store.live(T1, NOW)
    assert live is not None and live.id == room.id
    assert store.live(T2, NOW) is None, "another tenant never sees it"
    ended = store.end(T1, "outcome shipped", NOW + timedelta(hours=3))
    assert ended is not None and ended.end_reason == "outcome shipped"
    assert store.live(T1, NOW) is None
    assert store.end(T1, "again", NOW) is None
    assert [r.status for r in store.recent(T1)] == ["ended"]


def test_one_active_war_room_per_tenant(tmp_path: Path) -> None:
    store = WarRoomStore(tmp_path / "war_rooms.json")
    store.declare(_room())
    with pytest.raises(WarRoomError, match="already live"):
        store.declare(_room(project="docs-site"))
    store.declare(_room(T2))  # another tenant is independent


def test_an_expired_war_room_does_not_block_the_next(tmp_path: Path) -> None:
    store = WarRoomStore(tmp_path / "war_rooms.json")
    store.declare(_room(hours=24))
    later = NOW + timedelta(hours=25)
    assert store.live(T1, later) is None, "expiry needs no sweep"
    store.declare(_room(now=later, outcome="Second push"))
    first, *_ = sorted(store.recent(T1), key=lambda r: r.created_at)
    assert first.status == "ended" and first.end_reason == "time box ran out"


def test_the_migration_keeps_one_active_per_tenant_under_rls() -> None:
    sql = (REPO_ROOT / "src/minions/db/migrations/0038_war_rooms.sql").read_text()
    assert "CREATE UNIQUE INDEX IF NOT EXISTS war_rooms_one_active_per_tenant" in sql
    assert "WHERE status = 'active'" in sql
    assert "FORCE ROW LEVEL SECURITY" in sql
    assert "GRANT SELECT, INSERT, UPDATE, DELETE ON war_rooms TO minions_app" in sql


def test_the_cli_declares_shows_and_ends(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from minions.__main__ import app

    path = tmp_path / "war_rooms.json"
    monkeypatch.setenv("MINIONS_STORE_BACKEND", "json")
    monkeypatch.setattr("minions.war_room.store_factory.DEFAULT_JSON_PATH", path)
    monkeypatch.setenv("MINIONS_FOUNDER_TENANT_ID", T1)
    runner = CliRunner()
    r = runner.invoke(
        app, ["war-room", "declare", "demo-site", "--outcome", "Ship checkout", "--hours", "24"]
    )
    assert r.exit_code == 0, r.output
    assert "WAR ROOM" in r.output
    again = runner.invoke(app, ["war-room", "declare", "docs", "--outcome", "Other"])
    assert again.exit_code == 1 and "already live" in again.output
    status = runner.invoke(app, ["war-room", "status"])
    assert "Ship checkout" in status.output
    end = runner.invoke(app, ["war-room", "end", "--reason", "shipped"])
    assert "ended: shipped" in end.output
    assert "No war room is live." in runner.invoke(app, ["war-room", "status"]).output
