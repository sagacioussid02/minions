/**
 * "As-of" queries for /replay.
 *
 * Each function mirrors the live equivalent in queries.ts but filters
 * activity to `ts <= asOf`. We never reconstruct *true* past state (we
 * don't have full event sourcing) — we approximate by asking "given the
 * raw `activity_log` + `cost_log` up to this moment, what would the Floor
 * have shown?".
 *
 * Good enough for storytelling and demos; not a substitute for a real
 * historical store.
 */

import { sql } from "./db";
import {
  type ActivityEvent,
  type AgentState,
  type CostSummary,
  type HeroEvent,
} from "./schemas";
import { tierFor } from "./roles";
import { describe, deepLinks } from "./activity-renderer";
import { getCurrentTenant, getTenantId } from "./tenant";
import { loadTeams } from "./queries";
import { tenantSpendSnapshot } from "./runs";
import { configuredAgentRoster } from "./roster";
import { rowsOnSeats } from "./team";

const MEANINGFUL_EVENTS = [
  "pr_opened",
  "pr_merged",
  "decision_resolved",
  "decision_submitted",
  "audit_finding_created",
  "question_submitted",
  "question_escalated",
  "engineer_run_completed",
];

export async function listActiveAgentsAt(asOf: Date | string): Promise<AgentState[]> {
  const s = sql();
  const tenant = await getCurrentTenant();
  const tid = tenant.tenant_id;
  const projectRows = (tenant.founder
    ? await s`
        SELECT DISTINCT project FROM (
          SELECT COALESCE(manifest_json->>'name', project) AS project
          FROM tenant_projects WHERE tenant_id = ${tid}
          UNION ALL
          SELECT project FROM decisions WHERE tenant_id = ${tid} AND created_at <= ${asOf}::timestamptz
          UNION ALL
          SELECT project FROM activity_log WHERE tenant_id = ${tid} AND ts <= ${asOf}::timestamptz
          UNION ALL
          SELECT project FROM cost_log WHERE tenant_id = ${tid} AND ts <= ${asOf}::timestamptz
        ) all_projects
        WHERE project IS NOT NULL AND project NOT IN ('p', '')
      `
    : await s`
        SELECT DISTINCT COALESCE(manifest_json->>'name', project) AS project
        FROM tenant_projects WHERE tenant_id = ${tid}
      `) as Array<{ project: string | null }>;
  const projects = projectRows
    .map((row) => row.project)
    .filter((project): project is string => Boolean(project))
    .sort();
  // team-presets: the current teams (a team's history is in settings).
  const teams = await loadTeams(tid);
  const configured = configuredAgentRoster(projects, teams);
  const rows = (await s`
    WITH all_events AS (
      SELECT project, role, ts, event, decision_id, error, id AS event_id
      FROM activity_log
      WHERE tenant_id = ${tid}
        AND ts <= ${asOf}::timestamptz
        AND ts > ${asOf}::timestamptz - INTERVAL '30 days'
        AND role IS NOT NULL
      UNION ALL
      SELECT
        al.project,
        agent_role AS role,
        al.ts,
        al.event,
        al.decision_id,
        al.error,
        al.id AS event_id
      FROM activity_log al
      CROSS JOIN LATERAL jsonb_array_elements_text(
        COALESCE(al.payload->'agents', '[]'::jsonb)
      ) AS agent_role
      WHERE al.tenant_id = ${tid}
        AND al.ts <= ${asOf}::timestamptz
        AND al.ts > ${asOf}::timestamptz - INTERVAL '30 days'
        AND al.payload ? 'agents'
      UNION ALL
      SELECT project, role, ts, NULL::text AS event, decision_id, NULL::text AS error, id AS event_id
      FROM cost_log
      WHERE tenant_id = ${tid}
        AND ts <= ${asOf}::timestamptz
        AND ts > ${asOf}::timestamptz - INTERVAL '30 days'
        AND role IS NOT NULL
      UNION ALL
      SELECT project, 'ui_healthchecker' AS role, ts, event, decision_id, error, id AS event_id
      FROM activity_log
      WHERE tenant_id = ${tid}
        AND ts <= ${asOf}::timestamptz
        AND ts > ${asOf}::timestamptz - INTERVAL '30 days'
        AND crew = 'site_sentry'
    ),
    recent AS (
      SELECT
        project,
        role,
        MAX(ts) AS last_event_at,
        (ARRAY_AGG(event ORDER BY ts DESC, event_id DESC) FILTER (WHERE event IS NOT NULL))[1] AS last_event,
        (ARRAY_AGG(error ORDER BY ts DESC, event_id DESC) FILTER (WHERE event IS NOT NULL))[1] AS last_error,
        (ARRAY_AGG(decision_id ORDER BY ts DESC, event_id DESC) FILTER (WHERE decision_id IS NOT NULL))[1] AS last_decision_id,
        BOOL_OR(error IS NOT NULL AND ts > ${asOf}::timestamptz - INTERVAL '15 minutes') AS errored_recently
      FROM all_events
      GROUP BY project, role
    )
    SELECT
      r.project,
      r.role,
      r.last_event_at,
      r.last_event,
      r.last_error,
      r.last_decision_id,
      r.errored_recently
    FROM recent r
    ORDER BY r.project NULLS FIRST, r.role
  `) as Array<{
    project: string | null;
    role: string;
    last_event_at: Date | null;
    last_event: string | null;
    last_error: string | null;
    last_decision_id: string | null;
    errored_recently: boolean | null;
  }>;

  const asOfMs = typeof asOf === "string" ? Date.parse(asOf) : asOf.getTime();
  const observed = rowsOnSeats(rows, teams).map((r) => {
    const last = r.last_event_at ? r.last_event_at.getTime() : null;
    // A terminal event decides the status before the recency rule: a run
    // whose last event is crew_failed is not "running" just because it
    // happened within the in-flight window (issue #173).
    const failed = r.last_event === "crew_failed";
    const finished = r.last_event === "crew_finished";
    const inFlight = !failed && !finished && last !== null && asOfMs - last < 90_000;
    return {
      id: `${r.role}@${r.project ?? "shared"}`,
      display_name: null,
      role: r.role,
      role_tier: tierFor(r.role),
      project: r.project,
      tier: "unknown",
      seats: 1,
      last_event_at: r.last_event_at ? r.last_event_at.toISOString() : null,
      last_event: r.last_event,
      last_error: failed ? r.last_error : null,
      last_output: r.last_event,
      last_decision_id: r.last_decision_id,
      in_flight: inFlight,
      errored: failed || Boolean(r.errored_recently),
      cost_today_usd: 0,
      recent_events: [],
      // Replay/as-of mode does not reconstruct the "currently running"
      // window, nor the blocked/reviewing/assigned presence signals —
      // those are only meaningful for live state.
      live_run: null,
      status: failed ? "blocked" as const : inFlight ? "running" as const : "available" as const,
      detail: failed ? "Last run failed" : null,
    };
  });

  const observedById = new Map(observed.map((agent) => [agent.id, agent]));
  const configuredIds = new Set<string>();
  const agents = configured.map(({ project, role, seats }) => {
    const id = `${role}@${project ?? "shared"}`;
    configuredIds.add(id);
    const existing = observedById.get(id);
    if (existing) return { ...existing, seats };
    return {
      id,
      display_name: null,
      role,
      role_tier: tierFor(role),
      project,
      tier: "unknown",
      seats,
      last_event_at: null,
      last_event: null,
      last_error: null,
      last_output: null,
      last_decision_id: null,
      in_flight: false,
      errored: false,
      cost_today_usd: 0,
      recent_events: [],
      live_run: null,
      status: "available" as const,
      detail: null,
    };
  });
  for (const agent of observed) {
    if (!configuredIds.has(agent.id)) agents.push(agent);
  }
  return agents;
}

export async function listRecentEventsAt(
  asOf: Date | string,
  limit = 200,
): Promise<ActivityEvent[]> {
  const s = sql();
  const tid = await getTenantId();
  const rows = (await s`
    SELECT
      activity_log.id::int8 AS id,
      activity_log.ts,
      activity_log.event,
      activity_log.project,
      activity_log.role,
      activity_log.decision_id,
      d.payload->>'summary' AS decision_summary,
      activity_log.crew,
      activity_log.run_id,
      activity_log.error,
      activity_log.payload
    FROM activity_log
    LEFT JOIN decisions d ON d.id::text = activity_log.decision_id AND d.tenant_id = ${tid}
    WHERE activity_log.tenant_id = ${tid}
      AND activity_log.ts <= ${asOf}::timestamptz
      AND activity_log.ts > ${asOf}::timestamptz - INTERVAL '60 minutes'
      -- Example/placeholder projects ("Demo" ships in the repo; "repo" is a
      -- test placeholder) are not this tenant's work: hidden unless the tenant
      -- really has a project of that name.
      AND (activity_log.project IS NULL OR activity_log.project NOT IN ('Demo', 'repo') OR EXISTS (
        SELECT 1 FROM tenant_projects tp
        WHERE tp.tenant_id = ${tid}
          AND (tp.project = activity_log.project OR tp.manifest_json->>'name' = activity_log.project)))
    ORDER BY activity_log.id DESC
    LIMIT ${limit}
  `) as Array<{
    id: number | bigint;
    ts: Date;
    event: string;
    project: string | null;
    role: string | null;
    decision_id: string | null;
    decision_summary: string | null;
    crew: string | null;
    run_id: string | null;
    error: string | null;
    payload: Record<string, unknown> | null;
  }>;

  return rows.map((r) => ({
    id: Number(r.id),
    ts: r.ts.toISOString(),
    event: r.event,
    project: r.project,
    role: r.role,
    decision_id: r.decision_id,
    decision_summary: r.decision_summary,
    crew: r.crew,
    run_id: r.run_id,
    error: r.error,
    payload: r.payload,
  }));
}

export async function getHeroEventAt(asOf: Date | string): Promise<HeroEvent> {
  const s = sql();
  const tid = await getTenantId();
  let rows = (await s`
    SELECT ts, event, project, role, decision_id, crew, run_id, error, payload
    FROM activity_log
    WHERE tenant_id = ${tid} AND event = ANY(${MEANINGFUL_EVENTS}) AND ts <= ${asOf}::timestamptz
    ORDER BY ts DESC
    LIMIT 1
  `) as Array<{
    ts: Date;
    event: string;
    project: string | null;
    role: string | null;
    decision_id: string | null;
    crew: string | null;
    run_id: string | null;
    error: string | null;
    payload: Record<string, unknown> | null;
  }>;

  if (rows.length === 0) {
    rows = (await s`
      SELECT ts, event, project, role, decision_id, crew, run_id, error, payload
      FROM activity_log
      WHERE tenant_id = ${tid} AND event = 'crew_finished' AND ts <= ${asOf}::timestamptz
      ORDER BY ts DESC
      LIMIT 1
    `) as typeof rows;
  }
  if (rows.length === 0) return null;
  const r = rows[0];
  const event: ActivityEvent = {
    id: 0,
    ts: r.ts.toISOString(),
    event: r.event,
    project: r.project,
    role: r.role,
    decision_id: r.decision_id,
    decision_summary: null,
    crew: r.crew,
    run_id: r.run_id,
    error: r.error,
    payload: r.payload,
  };
  const links = deepLinks(event);
  const roleForSeed = r.role || r.crew || "system";
  return {
    ts: r.ts.toISOString(),
    event: r.event,
    project: r.project,
    role: r.role,
    role_tier: tierFor(roleForSeed),
    sentence: describe(event),
    deep_link_href: links[0]?.href ?? null,
    deep_link_label: links[0]?.label ?? null,
    avatar_seed: `${roleForSeed}@${r.project ?? "shared"}`,
  };
}

/** Earliest and latest timestamps we have data for — bounds for the slider. */
export async function activityTimeRange(): Promise<{
  earliest: string;
  latest: string;
  latestCutoff: string;
}> {
  const s = sql();
  const tid = await getTenantId();
  const rows = (await s`
    SELECT MIN(ts) AS earliest,
      TO_CHAR(MAX(ts) AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"') AS latest_cutoff
    FROM activity_log
    WHERE tenant_id = ${tid}
  `) as Array<{ earliest: Date | null; latest_cutoff: string | null }>;
  const r = rows[0] ?? { earliest: null, latest_cutoff: null };
  const now = new Date();
  // The slider uses milliseconds; keep PostgreSQL's full precision for SQL cutoffs.
  const latestCutoff = r.latest_cutoff ?? now.toISOString();
  return {
    earliest: (r.earliest ?? new Date(now.getTime() - 7 * 24 * 3_600_000)).toISOString(),
    latest: new Date(latestCutoff).toISOString(),
    latestCutoff,
  };
}

export async function costSummaryAt(asOf: Date): Promise<CostSummary> {
  const tid = await getTenantId();
  // PR 5 task 5: the as-of path IS the canonical snapshot evaluated at
  // the cutoff — one spend definition for Home and Replay, so the two
  // agree for the same tenant/window/as-of by construction. (This
  // replaced a second SQL implementation with its own week window and
  // its own budget fallback.)
  const row = await tenantSpendSnapshot(tid, asOf);
  const weekCap = row.weekly_budget_usd > 0 ? row.weekly_budget_usd : null;
  return {
    today_usd: row.today_usd,
    week_to_date_usd: row.week_to_date_usd,
    lifetime_usd: row.lifetime_usd,
    unattributed_usd: row.unattributed_usd,
    no_run_usd: row.no_run_usd,
    project_no_run_usd: row.project_no_run_usd,
    other_project_usd: row.other_project_usd,
    week_cap_usd: weekCap,
    fraction_of_week_cap: weekCap ? row.week_to_date_usd / weekCap : null,
    sandbox_limits: row.sandbox_limits,
    // The ledger proof at the cutoff: counts as of then, never today's.
    ledger: row.ledger,
  };
}
