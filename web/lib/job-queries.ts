/**
 * HQ reads of the tenant job queue (epic #212, WS5). Contract:
 * openspec/changes/tenant-control-plane/design.md, C7.
 *
 * For tenants, "next planning / next scrum" comes from the queue, never from
 * the cron JSON: the scheduler keeps the next occurrence queued with its real
 * run_at. The founder keeps the JSON-based display (out of v1 scope).
 *
 * Every query filters by tenant_id; the web connects as the table owner with
 * no tenant GUC, so RLS doesn't do it for us.
 */
import { describeTime } from "./cron-schedule";
import { clip, humanizeError } from "./humanize";

type Sql = (strings: TemplateStringsArray, ...values: unknown[]) => Promise<unknown>;

export type RitualKind = "weekly_planning" | "scrum";

export type RitualState =
  | { project: string; state: "scheduled"; runAt: string }
  | { project: string; state: "running"; runAt: string }
  | { project: string; state: "waiting"; sprint: number }
  | { project: string; state: "in_flight"; sprint: number }
  | { project: string; state: "none" };

export type JobRow = {
  id: string;
  kind: string;
  project: string | null;
  status: "pending" | "running" | "succeeded" | "dead";
  run_at: string;
  attempts: number;
  max_attempts: number;
  outcome: string | null;
  last_error: string | null;
  created_at: string;
  finished_at: string | null;
  /** Dead and not yet superseded by a later success of the same job. */
  pinned: boolean;
};

export const ERROR_PREVIEW_CHARS = 500;

const toIso = (v: unknown): string => (v instanceof Date ? v.toISOString() : String(v));

/** One entry per tenant project: its next planning or scrum, from the queue. */
export async function tenantRitualStates(
  db: Sql,
  tenantId: string,
  kind: RitualKind,
): Promise<RitualState[]> {
  const rows = (await db`
    SELECT
      tp.project,
      j.status,
      j.run_at,
      (
        SELECT MAX(d.sprint_number) FROM decisions d
        WHERE d.tenant_id = tp.tenant_id
          AND d.project = COALESCE(tp.manifest_json->>'name', tp.project)
          AND d.status = 'pending' AND d.sprint_number IS NOT NULL
      ) AS pending_sprint,
      (
        -- #229: approved and not finished (no engineer run yet, or its PR is
        -- still open). Same rule as the scheduler's IN_FLIGHT_SPRINTS_SQL.
        SELECT MAX(d.sprint_number) FROM decisions d
        WHERE d.tenant_id = tp.tenant_id
          AND d.project = COALESCE(tp.manifest_json->>'name', tp.project)
          AND d.sprint_number IS NOT NULL
          AND (
            d.status = 'approved'
            OR (
              d.status = 'executed'
              AND EXISTS (
                SELECT 1 FROM engineer_runs er
                WHERE er.decision_id = d.id::text
                  AND er.tenant_id = tp.tenant_id
                  AND er.pr_url IS NOT NULL
                  AND (er.pr_state IS NULL OR er.pr_state = 'open')
              )
            )
          )
      ) AS in_flight_sprint
    FROM tenant_projects tp
    LEFT JOIN LATERAL (
      SELECT status, run_at FROM jobs
      WHERE jobs.tenant_id = tp.tenant_id AND jobs.project = tp.project
        AND jobs.kind = ${kind} AND jobs.status IN ('pending', 'running')
      ORDER BY run_at
      LIMIT 1
    ) j ON TRUE
    WHERE tp.tenant_id = ${tenantId}::uuid
    ORDER BY tp.project
  `) as Array<{
    project: string;
    status: string | null;
    run_at: unknown;
    pending_sprint: number | null;
    in_flight_sprint: number | null;
  }>;
  return rows.map((r) => ritualStateFromRow(r, kind));
}

export function ritualStateFromRow(
  r: {
    project: string;
    status: string | null;
    run_at: unknown;
    pending_sprint: number | null;
    in_flight_sprint?: number | null;
  },
  kind: RitualKind,
): RitualState {
  if (r.status === "running") return { project: r.project, state: "running", runAt: toIso(r.run_at) };
  if (r.status === "pending") return { project: r.project, state: "scheduled", runAt: toIso(r.run_at) };
  // No active planning job while a proposal waits is the scheduler's rule (A11).
  if (kind === "weekly_planning" && r.pending_sprint !== null) {
    return { project: r.project, state: "waiting", sprint: Number(r.pending_sprint) };
  }
  if (kind === "weekly_planning" && r.in_flight_sprint != null) {
    return { project: r.project, state: "in_flight", sprint: Number(r.in_flight_sprint) };
  }
  return { project: r.project, state: "none" };
}

export function describeRitualState(s: RitualState, now: Date = new Date()): string {
  switch (s.state) {
    case "running":
      return "running now";
    case "scheduled": {
      const at = new Date(s.runAt);
      return at.getTime() <= now.getTime() ? "due now" : describeTime(at, now);
    }
    case "waiting":
      return `waiting on your approval of Sprint ${s.sprint}`;
    case "in_flight":
      return `waiting on Sprint ${s.sprint} to finish`;
    case "none":
      return "not queued yet";
  }
}

/** The Crew page's one-line text: bare for one project, labelled for several. */
export function describeRitualStates(states: RitualState[], now: Date = new Date()): string {
  if (states.length === 0) return "no projects yet";
  if (states.length === 1) return describeRitualState(states[0], now);
  return states.map((s) => `${s.project}: ${describeRitualState(s, now)}`).join(", ");
}

/**
 * The tenant's recent jobs for the Jobs panel, with dead jobs pinned at the
 * top until a later job of the same kind and project succeeds.
 */
export async function recentJobs(db: Sql, tenantId: string, limit = 20): Promise<JobRow[]> {
  const recent = (await db`
    SELECT id::text, kind, project, status, run_at, attempts, max_attempts,
           outcome, last_error, created_at, finished_at
    FROM jobs
    WHERE tenant_id = ${tenantId}::uuid
    ORDER BY created_at DESC
    LIMIT ${limit}
  `) as Array<Record<string, unknown>>;
  const dead = (await db`
    SELECT d.id::text, d.kind, d.project, d.status, d.run_at, d.attempts, d.max_attempts,
           d.outcome, d.last_error, d.created_at, d.finished_at
    FROM jobs d
    WHERE d.tenant_id = ${tenantId}::uuid
      AND d.status = 'dead'
      AND NOT EXISTS (
        SELECT 1 FROM jobs s
        WHERE s.tenant_id = d.tenant_id
          AND s.kind = d.kind
          AND s.project IS NOT DISTINCT FROM d.project
          AND s.status = 'succeeded'
          AND s.finished_at > d.finished_at
      )
    ORDER BY d.finished_at DESC
  `) as Array<Record<string, unknown>>;
  return orderJobs(dead.map(toJobRow), recent.map(toJobRow));
}

function toJobRow(r: Record<string, unknown>): JobRow {
  return {
    id: String(r.id),
    kind: String(r.kind),
    project: (r.project as string | null) ?? null,
    status: r.status as JobRow["status"],
    run_at: toIso(r.run_at),
    attempts: Number(r.attempts),
    max_attempts: Number(r.max_attempts),
    outcome: (r.outcome as string | null) ?? null,
    last_error: (r.last_error as string | null) ?? null,
    created_at: toIso(r.created_at),
    finished_at: r.finished_at ? toIso(r.finished_at) : null,
    pinned: false,
  };
}

/** Pinned dead jobs first, then the rest of the recent list without repeats. */
export function orderJobs(pinnedDead: JobRow[], recent: JobRow[]): JobRow[] {
  const pinnedIds = new Set(pinnedDead.map((j) => j.id));
  return [
    ...pinnedDead.map((j) => ({ ...j, pinned: true })),
    ...recent.filter((j) => !pinnedIds.has(j.id)),
  ];
}

/**
 * The note shown under a job: its outcome, or its error as a short human
 * sentence (#244), with the error class for the "details" disclosure.
 */
export function jobNote(
  j: JobRow,
): { text: string; truncated: boolean; isError: boolean; kind: string | null } | null {
  if ((j.status === "dead" || j.status === "pending") && j.last_error) {
    const human = humanizeError(j.last_error);
    const text = clip(human?.headline ?? j.last_error, ERROR_PREVIEW_CHARS);
    return { text, truncated: text !== j.last_error, isError: true, kind: human?.kind ?? null };
  }
  if (j.outcome) {
    const text = clip(j.outcome, ERROR_PREVIEW_CHARS);
    return { text, truncated: text !== j.outcome, isError: false, kind: null };
  }
  return null;
}
