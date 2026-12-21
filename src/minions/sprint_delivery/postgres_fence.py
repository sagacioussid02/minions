"""Read canonical approval and job-claim fences inside a reservation transaction.

This is a building block for the #548 adapter, not an authority to dispatch.
The caller must hold the occupancy lock before this read and use the same
non-autocommit connection until it has persisted and enqueued the reservation.
It must still prove task scope, capacity and budget; none are inferred here.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from minions.jobs.models import STALE_AFTER
from minions.sprint_delivery.dispatch import DispatchKey, Lease
from minions.sprint_delivery.policy import reliable_sprint_delivery_enabled

if TYPE_CHECKING:
    from psycopg import Cursor

# Sprint revisions bind the approval. A legacy decision mirrors part of the
# state but cannot authorize a shadow sprint on its own.
_APPROVAL_SQL = """
    SELECT s.sprint_id FROM sprints s
    JOIN sprint_revisions r ON r.sprint_id = s.sprint_id
    WHERE s.sprint_id = %s AND s.tenant_id = %s AND s.project_key = %s
      AND s.decision_id = %s AND s.state IN ('approved_not_dispatched', 'running')
      AND s.blocked IS NULL
      AND s.window_start <= %s AND %s < s.window_end
      AND s.approved_revision_id = r.revision_id
      AND s.current_revision_id = r.revision_id
      AND r.revision_id = %s AND r.superseded_at IS NULL
      AND COALESCE(s.payload->'shadow', 'false'::jsonb) = 'false'::jsonb
    FOR UPDATE OF s, r
"""

# The attempt counter alone is not a fence: deferral returns the attempt to
# the queue without burning it. Require the claim timestamp as well.
_LEASE_SQL = """
    SELECT j.id FROM jobs j
    WHERE j.id = %s AND j.tenant_id = %s AND j.project = %s
      AND j.kind = 'execute_approved' AND j.status = 'running'
      AND j.claimed_by = %s AND j.attempts = %s AND j.claimed_at = %s
      AND j.heartbeat_at BETWEEN %s AND %s
    FOR UPDATE OF j
"""


def locked_dispatch_fences(
    cursor: Cursor[Any], *, key: DispatchKey, lease: Lease, now: datetime
) -> bool:
    """Check exact scope, approval and lease, locking matched rows until commit.

    The lease must be project-scoped; a tenant-wide execute job does not yet
    prove the caller has this project's assignment. Missing proof stays held.
    The worker clock and stale horizon must match the queue reaper's.
    """
    if (
        cursor.connection.autocommit
        or not reliable_sprint_delivery_enabled(key.tenant_id)
        or lease.claimed_at is None
        or lease.claimed_at.utcoffset() is None
        or now.utcoffset() is None
        or not lease.worker_id.strip()
        or lease.attempt < 1
    ):
        return False
    cursor.execute(
        _APPROVAL_SQL,
        (
            key.sprint_id,
            str(key.tenant_id),
            key.project_id,
            str(key.decision_id),
            now,
            now,
            key.revision_id,
        ),
    )
    if cursor.fetchone() is None:
        return False
    cursor.execute(
        _LEASE_SQL,
        (
            lease.job_id,
            key.tenant_id,
            key.project_id,
            lease.worker_id,
            lease.attempt,
            lease.claimed_at,
            now - STALE_AFTER,
            now,
        ),
    )
    return cursor.fetchone() is not None
