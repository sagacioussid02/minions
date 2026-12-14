/**
 * War Room mode (#178, openspec/changes/war-room-mode).
 *
 * The owner declares one outcome on one project for a time box; the crew
 * treats it as the top priority until it ends. This file is the web side of
 * chunk 1: read the live war room, declare one, end it. It mirrors
 * `minions.war_room` (Python): one active war room per tenant, and a room is
 * live only while `status = 'active' AND ends_at > now()`, so an expired
 * time box needs no sweep.
 *
 * Declaring and the banner sit behind `MINIONS_WAR_ROOM=1` until the crew
 * honours a war room (later chunks).
 */

import type { NeonQueryFunction } from "@neondatabase/serverless";

type Db = NeonQueryFunction<false, false>;

export const TIME_BOXES_HOURS = [24, 48, 72, 168] as const;
export const DEFAULT_TIME_BOX_HOURS = 48;
export const OUTCOME_MAX = 200;

export type WarRoom = {
  id: string;
  project: string;
  outcome: string;
  ends_at: string;
  created_at: string;
  declared_by: string;
};

export type WarRoomPriority = "p0" | "p1" | "p2";
export type WarRoomCounts = { p0: number; p1: number };

/** A task's war-room label, from its payload (#178 D2). */
export function warRoomPriorityOf(payload: Record<string, unknown> | null | undefined): WarRoomPriority | null {
  const v = payload?.war_room_priority;
  return v === "p0" || v === "p1" || v === "p2" ? v : null;
}

/** "2 P0 · 1 P1 open", "nothing open yet" — the banner's work line. */
export function describeCounts(counts: WarRoomCounts | null): string | null {
  if (!counts) return null;
  if (counts.p0 === 0 && counts.p1 === 0) return "no P0/P1 work open";
  const parts = [];
  if (counts.p0) parts.push(`${counts.p0} P0`);
  if (counts.p1) parts.push(`${counts.p1} P1`);
  return `${parts.join(" · ")} open`;
}

export type DeclareInput = { project: string; outcome: string; hours: number };

/** The feature flag: on only when `MINIONS_WAR_ROOM=1`. */
export function warRoomEnabled(env: Record<string, string | undefined> = process.env): boolean {
  return env.MINIONS_WAR_ROOM === "1";
}

/** One line, trimmed, at most OUTCOME_MAX characters (same rule as Python). */
export function normaliseOutcome(raw: string): string {
  return raw.replace(/\s+/g, " ").trim();
}

/**
 * Check a declare request body. `projects` is the tenant's own project list:
 * a war room can only target one of them.
 */
export function validateDeclare(
  body: unknown,
  projects: readonly string[],
): { ok: true; value: DeclareInput } | { ok: false; error: string } {
  if (!body || typeof body !== "object") return { ok: false, error: "body must be a JSON object" };
  const b = body as Record<string, unknown>;
  if (typeof b.project !== "string" || !projects.includes(b.project)) {
    return { ok: false, error: "project must be one of your projects" };
  }
  if (typeof b.outcome !== "string") return { ok: false, error: "outcome is required" };
  const outcome = normaliseOutcome(b.outcome);
  if (!outcome) return { ok: false, error: "outcome is required" };
  if (outcome.length > OUTCOME_MAX) {
    return { ok: false, error: `outcome must be at most ${OUTCOME_MAX} characters` };
  }
  const hours = b.hours === undefined ? DEFAULT_TIME_BOX_HOURS : b.hours;
  if (typeof hours !== "number" || !(TIME_BOXES_HOURS as readonly number[]).includes(hours)) {
    return { ok: false, error: `hours must be one of ${TIME_BOXES_HOURS.join(", ")}` };
  }
  return { ok: true, value: { project: b.project, outcome, hours } };
}

/** "36h 12m left", "12m left", "under a minute left", or "time box ran out". */
export function timeLeft(endsAt: string | Date, now: Date = new Date()): string {
  const ms = new Date(endsAt).getTime() - now.getTime();
  if (!(ms > 0)) return "time box ran out";
  const mins = Math.floor(ms / 60_000);
  if (mins < 1) return "under a minute left";
  const h = Math.floor(mins / 60);
  const m = mins % 60;
  return h > 0 ? `${h}h ${m}m left` : `${m}m left`;
}

/** The tenant's live war room, or null. */
export async function getLiveWarRoom(db: Db, tenantId: string): Promise<WarRoom | null> {
  const rows = (await db`
    SELECT id::text AS id, project, outcome, ends_at, created_at, declared_by
    FROM war_rooms
    WHERE tenant_id = ${tenantId} AND status = 'active' AND ends_at > NOW()
    ORDER BY created_at DESC
    LIMIT 1
  `) as Array<Omit<WarRoom, "ends_at" | "created_at"> & { ends_at: string | Date; created_at: string | Date }>;
  const r = rows[0];
  if (!r) return null;
  return {
    ...r,
    ends_at: new Date(r.ends_at).toISOString(),
    created_at: new Date(r.created_at).toISOString(),
  };
}

/** Open P0/P1 tasks planned under this war room (banner counts). */
export async function warRoomCounts(db: Db, tenantId: string, roomId: string): Promise<WarRoomCounts> {
  const rows = (await db`
    SELECT payload->>'war_room_priority' AS priority, COUNT(*)::int AS n
    FROM tasks
    WHERE tenant_id = ${tenantId}
      AND payload->>'war_room_id' = ${roomId}
      AND payload->>'war_room_priority' IN ('p0', 'p1')
      AND status NOT IN ('done', 'cancelled')
    GROUP BY 1
  `) as Array<{ priority: string; n: number }>;
  const counts: WarRoomCounts = { p0: 0, p1: 0 };
  for (const r of rows) if (r.priority === "p0" || r.priority === "p1") counts[r.priority] = Number(r.n);
  return counts;
}

/** Projects a war room can target: the tenant's onboarded projects (plus, for
 *  the founder, projects that only exist in YAML but have decisions). */
export async function warRoomProjects(db: Db, tenantId: string, founder: boolean): Promise<string[]> {
  const rows = (founder
    ? await db`
        SELECT DISTINCT project FROM (
          SELECT COALESCE(manifest_json->>'name', project) AS project
          FROM tenant_projects WHERE tenant_id = ${tenantId}
          UNION ALL
          SELECT project FROM decisions WHERE tenant_id = ${tenantId}
        ) p
        WHERE project IS NOT NULL AND project <> ''
      `
    : await db`
        SELECT DISTINCT COALESCE(manifest_json->>'name', project) AS project
        FROM tenant_projects WHERE tenant_id = ${tenantId}
      `) as Array<{ project: string | null }>;
  return rows
    .map((r) => r.project)
    .filter((p): p is string => Boolean(p))
    .sort();
}

export type DeclareResult = { ok: true; room: WarRoom } | { ok: false; conflict: true };

/**
 * Declare a war room. An expired-but-still-active row is ended first ("time
 * box ran out"); a live one makes this a conflict (one per tenant, enforced by
 * the partial unique index too).
 */
export async function declareWarRoom(
  db: Db,
  tenantId: string,
  input: DeclareInput,
  declaredBy: string,
): Promise<DeclareResult> {
  await db`
    UPDATE war_rooms
    SET status = 'ended', ended_at = NOW(), end_reason = 'time box ran out'
    WHERE tenant_id = ${tenantId} AND status = 'active' AND ends_at <= NOW()
  `;
  const id = crypto.randomUUID();
  try {
    const rows = (await db`
      INSERT INTO war_rooms (id, tenant_id, project, outcome, ends_at, declared_by)
      VALUES (${id}, ${tenantId}, ${input.project}, ${input.outcome},
              NOW() + make_interval(hours => ${input.hours}), ${declaredBy})
      RETURNING id::text AS id, project, outcome, ends_at, created_at, declared_by
    `) as Array<{ id: string; project: string; outcome: string; ends_at: string | Date; created_at: string | Date; declared_by: string }>;
    const r = rows[0];
    return {
      ok: true,
      room: { ...r, ends_at: new Date(r.ends_at).toISOString(), created_at: new Date(r.created_at).toISOString() },
    };
  } catch (err) {
    if (isUniqueViolation(err)) return { ok: false, conflict: true };
    throw err;
  }
}

/** End the tenant's active war room. Returns false when none was active. */
export async function endWarRoom(db: Db, tenantId: string, reason: string): Promise<boolean> {
  const rows = (await db`
    UPDATE war_rooms
    SET status = 'ended', ended_at = NOW(), end_reason = ${reason}
    WHERE tenant_id = ${tenantId} AND status = 'active'
    RETURNING id
  `) as unknown[];
  return rows.length > 0;
}

export function isUniqueViolation(err: unknown): boolean {
  return Boolean(err && typeof err === "object" && (err as { code?: unknown }).code === "23505");
}

/** How long after a war room ends its parking lot stays on the Crew page. */
export const PARKING_LOT_DAYS = 14;

export type ParkedItem = { id: string; title: string; status: string; pr_url: string | null };
export type ParkingLot = {
  project: string;
  outcome: string;
  ended_at: string;
  items: ParkedItem[];
};

/** "queued" → what the owner reads next to a parked item. */
export function parkedStatusLabel(status: string): string {
  switch (status) {
    case "queued":
    case "unassigned":
      return "next up";
    case "in_progress":
      return "in progress";
    case "review":
      return "PR open";
    case "done":
      return "done";
    case "blocked":
      return "blocked";
    default:
      return status;
  }
}

/**
 * The parking lot (#178 D3/D6): the P2 work filed under the tenant's most
 * recent war room, shown once that room has ended. P2 work is not run while
 * the room is live; it is queued again when the room ends. The Crew page
 * asks only while no war room is live.
 */
export async function getParkingLot(db: Db, tenantId: string): Promise<ParkingLot | null> {
  const rooms = (await db`
    SELECT id::text AS id, project, outcome, COALESCE(ended_at, ends_at) AS ended_at
    FROM war_rooms
    WHERE tenant_id = ${tenantId}
      AND (status = 'ended' OR ends_at <= NOW())
      AND COALESCE(ended_at, ends_at) > NOW() - make_interval(days => ${PARKING_LOT_DAYS})
    ORDER BY COALESCE(ended_at, ends_at) DESC
    LIMIT 1
  `) as Array<{ id: string; project: string; outcome: string; ended_at: string | Date }>;
  const room = rooms[0];
  if (!room) return null;
  const items = (await db`
    SELECT id::text AS id, title, status, pr_url
    FROM tasks
    WHERE tenant_id = ${tenantId}
      AND payload->>'war_room_id' = ${room.id}
      AND payload->>'war_room_priority' = 'p2'
      AND status <> 'cancelled'
    ORDER BY created_at
    LIMIT 50
  `) as ParkedItem[];
  if (items.length === 0) return null;
  return {
    project: room.project,
    outcome: room.outcome,
    ended_at: new Date(room.ended_at).toISOString(),
    items,
  };
}
