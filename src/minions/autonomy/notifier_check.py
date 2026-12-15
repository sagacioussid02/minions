"""Proving the owner's notifier works (always-busy-crew task 8).

Autonomy stays in shadow for a project until a test notification to its owner
was delivered. The owner asks for one from Home (that writes
``notifier_test_requested_at`` on the project); the next review job sends it
and records the result. "Delivered" means the mail server accepted it: nothing
here can see the inbox, and the owner confirms by receiving it.

A failed attempt is recorded with its reason and is not retried until the
owner asks again, so a broken notifier does not send one every hour.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from minions import activity
from minions.activity import ActivityEntry

if TYPE_CHECKING:
    from minions.models.manifest import Manifest

EVENT = "notifier_test"


def pending(m: Manifest) -> bool:
    """Asked for, and not yet attempted since."""
    req = m.notifier_test_requested_at
    if req is None:
        return False
    done = m.notifier_test_attempted_at
    return done is None or done < req


def save_keys(tenant_id: str, name: str, patch: dict[str, Any]) -> bool:
    """Merge keys into the project's manifest. Only the named project of the
    named tenant; returns whether a row changed."""
    from minions.db.connection import connect

    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            """
            UPDATE tenant_projects
            SET manifest_json = manifest_json || %(patch)s::jsonb
            WHERE tenant_id = %(tenant)s AND manifest_json->>'name' = %(name)s
            """,
            {"patch": json.dumps(patch), "tenant": tenant_id, "name": name},
        )
        return bool(cur.rowcount)


def run_test(
    m: Manifest,
    *,
    send: Callable[[str, str], None],
    save: Callable[[str, str, dict[str, Any]], bool] = save_keys,
    record: Callable[[ActivityEntry], None] = activity.append,
    now: datetime | None = None,
) -> str:
    """Send the test notification and record the outcome. Returns a short line."""
    now = now or datetime.now(tz=UTC)
    tenant = str(m.tenant_id)
    subject = f"[minions] Test notification for {m.name}"
    body = (
        "This is the test you asked for. If you can read it, the crew can tell you about "
        "each step it takes on its own. You do not need to reply."
    )
    ok = True
    error: str | None = None
    try:
        send(subject, body)
    except Exception as e:  # noqa: BLE001 - the reason is recorded for the owner
        ok = False
        error = f"{type(e).__name__}: {e}"[:200]
    patch: dict[str, Any] = {"notifier_test_attempted_at": now.isoformat()}
    if ok:
        patch["notifier_verified_at"] = now.isoformat()
        # A delivered notification is what un-pauses merges after a failed one.
        patch["autonomy_notify_failed_at"] = None
    try:
        save(tenant, m.name, patch)
    except Exception:  # noqa: BLE001 - recorded below; the attempt is not hidden
        ok = False
        error = (error or "") + " (could not save the result)"
    record(
        ActivityEntry(
            timestamp=now,
            event=EVENT,  # type: ignore[arg-type]
            run_id=f"notifier-test-{tenant}-{m.name}-{int(now.timestamp())}",
            crew="autonomy",
            project=m.name,
            decision_id="",
            agents=(),
            error=error,
            tenant_id=m.tenant_id,
            extra={
                "delivered": ok,
                "summary": (
                    "Test notification sent. Autonomy can start once you consent."
                    if ok
                    else f"Test notification failed: {error}. It was not retried; ask again."
                ),
            },
        )
    )
    return "sent" if ok else "failed"
