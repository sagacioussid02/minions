/**
 * Typed read queries for the operator console.
 *
 * Every function here is callable from a Next.js route handler or directly
 * from an RSC. Each return type is validated by the matching schema in
 * `./schemas.ts`; the route handler is the final boundary that runs the
 * `.parse()` call.
 *
 * IMPORTANT — read-only by design. Operator writes (approve/reject/answer)
 * live in their own module so this file stays a pure read surface.
 */

import { sql } from "./db";
import { roleKey, roleSpendToday, sandboxSpend, spendByDecision, tenantSpendSnapshot } from "./runs";
import { canonicalPrKey, verifyPrUrl, type PrVerification } from "./pr-verification";
import { mergeTimes, reconcileMerges, type MergeObservation } from "./pr-verification";
import { incidentBrief, type IncidentBrief } from "./incident-brief";
import { getCurrentTenant, getTenantId } from "./tenant";
import type { Cursor } from "./questions-waiting";

/** lib/questions-waiting WAITING_ROW_LIMIT (a test pins them equal; type-only import keeps this module's loaders unchanged). */
const WAITING_PAGE = 200;
import type { ReviewRow } from "./review-learning";
import {
  type ActivityEvent,
  type AgileArtifact,
  type AgilePanel,
  type AgentProfile,
  type AgentState,
  type CostSummary,
  type HeadlineCounters,
  type HeroEvent,
  type Question,
  type SiteHealth,
  type WorkItem,
  type WorkItemStage,
} from "./schemas";
import { tierFor } from "./roles";
import { describe, deepLinks } from "./activity-renderer";
import { humanizeEventName } from "./error-presentation";
import { prReadiness } from "./card-plan";
import { configuredAgentRoster } from "./roster";
import { normalizeTeam, type TeamSettings } from "./settings";
import { rowsOnSeats, seatKey } from "./team";
import { activityLines, type ActivityRow } from "./agent-activity";
import { workLines, type WorkLine, type WorkRow } from "./agent-work";

// ---------- Agents ----------

/** Persistent profile for one agent — stable identity + rolling track record. */
export async function getAgentProfile(agentId: string): Promise<AgentProfile | null> {
  const s = sql();
  const tid = await getTenantId();
  const rows = (await s`
    SELECT agent_id, role, display_name, persona, joined_sprint,
           specialties, stats, updated_at
    FROM agent_profiles
    WHERE tenant_id = ${tid}
      AND agent_id = ${agentId}
    LIMIT 1
  `) as Array<{
    agent_id: string;
    role: string;
    display_name: string | null;
    persona: string;
    joined_sprint: number | null;
    specialties: unknown;
    stats: Record<string, unknown> | null;
    updated_at: Date | string;
  }>;
  if (rows.length === 0) return null;
  const r = rows[0];
  const stats = (r.stats ?? {}) as Record<string, unknown>;
  return {
    agent_id: r.agent_id,
    role: r.role,
    display_name: r.display_name,
    persona: r.persona,
    joined_sprint: r.joined_sprint,
    specialties: Array.isArray(r.specialties) ? r.specialties.map(String) : [],
    stats: {
      prs_opened: Number(stats.prs_opened ?? 0),
      prs_merged: Number(stats.prs_merged ?? 0),
      reviews_received: Number(stats.reviews_received ?? 0),
      blockers_hit: Number(stats.blockers_hit ?? 0),
      last_active_at: stats.last_active_at ? String(stats.last_active_at) : null,
    },
    updated_at: r.updated_at instanceof Date ? r.updated_at.toISOString() : String(r.updated_at),
  };
}

/**
 * Each project's chosen team (team-presets D1), by project name. Projects
 * with no saved team, or one that does not read, are absent: their crew is
 * today's (D4).
 */
export async function loadTeams(tid: string): Promise<Record<string, TeamSettings>> {
  const rows = (await sql()`
    SELECT project, settings->'team' AS team FROM project_settings
    WHERE tenant_id = ${tid}::uuid
  `) as Array<{ project: string; team: unknown }>;
  const out: Record<string, TeamSettings> = {};
  for (const r of rows) {
    const team = normalizeTeam(r.team);
    if (team) out[r.project] = team;
  }
  return out;
}

/** Recent hellos (team-presets D6): which roster card said hello, and when. */
export async function listCrewHellos(): Promise<Array<{ roster_key: string; at: string }>> {
  const tid = await getTenantId();
  const rows = (await sql()`
    SELECT payload->>'roster_key' AS roster_key, ts FROM activity_log
    WHERE tenant_id = ${tid} AND event = 'crew_hello' AND ts > NOW() - INTERVAL '30 days'
    ORDER BY ts DESC
    LIMIT 200
  `) as Array<{ roster_key: string | null; ts: Date | string }>;
  return rows
    .filter((r) => r.roster_key)
    .map((r) => ({
      roster_key: String(r.roster_key),
      at: r.ts instanceof Date ? r.ts.toISOString() : String(r.ts),
    }));
}

/** Every stored profile for this tenant — the roster's durable identities. */
export async function listAgentProfiles(): Promise<AgentProfile[]> {
  const s = sql();
  const tid = await getTenantId();
  const rows = (await s`
    SELECT agent_id, role, display_name, persona, joined_sprint,
           specialties, stats, updated_at
    FROM agent_profiles
    WHERE tenant_id = ${tid}
    ORDER BY role, agent_id
  `) as Array<{
    agent_id: string;
    role: string;
    display_name: string | null;
    persona: string;
    joined_sprint: number | null;
    specialties: unknown;
    stats: Record<string, unknown> | null;
    updated_at: Date | string;
  }>;
  return rows.map((r) => {
    const stats = (r.stats ?? {}) as Record<string, unknown>;
    return {
      agent_id: r.agent_id,
      role: r.role,
      display_name: r.display_name,
      persona: r.persona,
      joined_sprint: r.joined_sprint,
      specialties: Array.isArray(r.specialties) ? r.specialties.map(String) : [],
      stats: {
        prs_opened: Number(stats.prs_opened ?? 0),
        prs_merged: Number(stats.prs_merged ?? 0),
        reviews_received: Number(stats.reviews_received ?? 0),
        blockers_hit: Number(stats.blockers_hit ?? 0),
        last_active_at: stats.last_active_at ? String(stats.last_active_at) : null,
      },
      updated_at: r.updated_at instanceof Date ? r.updated_at.toISOString() : String(r.updated_at),
    };
  });
}

/**
 * Derive live agent state from activity_log + cost_log.
 *
 * v0 trick: we synthesize an `agents` list from *distinct (project, role)
 * combinations seen in activity_log over the past 30 days*. This matches the
 * Python roster without needing to mirror the YAML over here. Agents that
 * never produced an event simply do not appear yet.
 *
 * RCA-2 R7: the synthesis is restricted to projects registered in
 * tenant_projects for the tenant. History rows alone used to be enough to
 * conjure a project pod (the alpha/beta/Demo ghosts); deleting those rows
 * only suppressed the symptom. A project with history but no registry row
 * no longer appears — registration is what makes a project.
 */
export async function listActiveAgents(): Promise<AgentState[]> {
  const s = sql();
  const tenant = await getCurrentTenant();
  const tid = tenant.tenant_id;
  // The Python side writes role per-LLM-call into cost_log (most authoritative
  // for "who exists"), and per-event into activity_log.role when it has it. For
  // the many crew events where activity_log.role is null, derive role from
  // jsonb payload->'agents' (an array of role strings). Union the three sources
  // and pick the freshest event per (project, role).
  const rows = (await s`
    WITH registered_projects AS (
      -- RCA-2 R7: the registry keys a project can be known by — the
      -- tenant_projects slug and its manifest display name (history rows
      -- were written against either). NULL project = shared bench, kept.
      SELECT project AS key FROM tenant_projects WHERE tenant_id = ${tid}
      UNION
      SELECT manifest_json->>'name' AS key FROM tenant_projects
      WHERE tenant_id = ${tid} AND manifest_json->>'name' IS NOT NULL
    ),
    all_events AS (
      SELECT project, role, ts, event, decision_id, error, id AS event_id
      FROM activity_log
      WHERE ts > NOW() - INTERVAL '30 days' AND role IS NOT NULL
        AND tenant_id = ${tid}
        AND (project IS NULL OR project IN (SELECT key FROM registered_projects))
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
      WHERE al.ts > NOW() - INTERVAL '30 days'
        AND al.payload ? 'agents'
        AND al.tenant_id = ${tid}
        AND (al.project IS NULL OR al.project IN (SELECT key FROM registered_projects))
      UNION ALL
      SELECT project, role, ts, NULL::text AS event, decision_id, NULL::text AS error, id AS event_id
      FROM cost_log -- presence, not spend (see lib/runs.ts)
      WHERE ts > NOW() - INTERVAL '30 days' AND role IS NOT NULL
        AND tenant_id = ${tid}
        AND (project IS NULL OR project IN (SELECT key FROM registered_projects))
      UNION ALL
      -- team-presets: Site Sentry's checks are the UI Healthchecker seat's work.
      SELECT project, 'ui_healthchecker' AS role, ts, event, decision_id, error, id AS event_id
      FROM activity_log
      WHERE ts > NOW() - INTERVAL '30 days' AND crew = 'site_sentry'
        AND tenant_id = ${tid}
        AND (project IS NULL OR project IN (SELECT key FROM registered_projects))
    ),
    recent AS (
      SELECT
        project,
        role,
        MAX(ts) AS last_event_at,
        (ARRAY_AGG(event ORDER BY ts DESC, event_id DESC) FILTER (WHERE event IS NOT NULL))[1] AS last_event,
        (ARRAY_AGG(error ORDER BY ts DESC, event_id DESC) FILTER (WHERE event IS NOT NULL))[1] AS last_error,
        (ARRAY_AGG(decision_id ORDER BY ts DESC, event_id DESC) FILTER (WHERE decision_id IS NOT NULL))[1] AS last_decision_id,
        BOOL_OR(error IS NOT NULL AND ts > NOW() - INTERVAL '15 minutes') AS errored_recently
      FROM all_events
      GROUP BY project, role
    ),
    -- Latest decision per (project, proposer_role) gives us a stable display
    -- name. The Python side fills proposer_display_name whenever it knows.
    -- Names are stamped onto whatever record an agent touched. Pull from
    -- every source (decisions proposed, tasks owned, meeting turns spoken)
    -- and keep the most recent per (project, role) — otherwise an agent that
    -- never proposed a Decision shows up nameless.
    display_names AS (
      SELECT DISTINCT ON (project, role) project, role, display_name
      FROM (
        SELECT project,
               payload->>'proposer_role' AS role,
               payload->>'proposer_display_name' AS display_name,
               created_at
        FROM decisions
        WHERE COALESCE(payload->>'proposer_display_name', '') <> ''
          AND payload->>'proposer_display_name' NOT LIKE '%@%'
          AND tenant_id = ${tid}
        UNION ALL
        SELECT project, owner_role AS role, owner_display_name AS display_name, created_at
        FROM tasks
        WHERE COALESCE(owner_display_name, '') <> ''
          AND owner_display_name NOT LIKE '%@%'
          AND tenant_id = ${tid}
      ) name_sources
      ORDER BY project, role, created_at DESC
    )
    SELECT
      r.project,
      r.role,
      r.last_event_at,
      r.last_event,
      r.last_error,
      r.last_decision_id,
      r.errored_recently,
      0::float8 AS cost_today_usd,
      (r.last_event_at > NOW() - INTERVAL '90 seconds'
       AND COALESCE(r.last_event NOT IN ('crew_finished', 'crew_failed'), TRUE)) AS in_flight,
      -- Name resolution: the agent_names registry (this project, then the
      -- shared bench) is the source of truth; fall back to whatever name was
      -- stamped onto a Decision/Task only when the registry has no entry.
      COALESCE(an_proj.display_name, an_shared.display_name, dn.display_name) AS display_name,
      COALESCE(ld.summary, r.last_event) AS last_output,
      live.run_id AS live_run_id,
      live.crew AS live_crew,
      live.project AS live_project,
      live.decision_id AS live_decision_id,
      live.decision_summary AS live_decision_summary,
      live.started_at AS live_started_at,
      -- Live presence (running > blocked > reviewing > assigned > available).
      -- Precedence mirrors src/minions/presence.py's compute_presence() on
      -- the Python side — keep both in sync.
      CASE
        WHEN live.run_id IS NOT NULL THEN 'running'
        WHEN r.last_event = 'crew_failed' THEN 'blocked'
        WHEN blocked.target_role IS NOT NULL THEN 'blocked'
        WHEN reviewing.decision_id IS NOT NULL THEN 'reviewing'
        WHEN assigned.reason IS NOT NULL THEN 'assigned'
        ELSE 'available'
      END AS status,
      CASE
        WHEN live.run_id IS NOT NULL THEN live.crew
        WHEN r.last_event = 'crew_failed' THEN 'Last run failed'
        WHEN blocked.target_role IS NOT NULL THEN 'waiting on ' || blocked.target_role
        WHEN reviewing.decision_id IS NOT NULL THEN
          COALESCE('PR #' || reviewing.pr_number, reviewing.pr_url)
        WHEN assigned.reason IS NOT NULL THEN NULLIF(assigned.reason, '')
        ELSE NULL
      END AS detail
    FROM recent r
    LEFT JOIN display_names dn USING (project, role)
    LEFT JOIN agent_names an_proj ON an_proj.role = r.role AND an_proj.project = r.project
    LEFT JOIN agent_names an_shared ON an_shared.role = r.role AND an_shared.project = 'shared'
    LEFT JOIN LATERAL (
      SELECT payload->>'summary' AS summary
      FROM decisions d
      WHERE d.id::text = r.last_decision_id
        AND d.tenant_id = ${tid}
      LIMIT 1
    ) ld ON TRUE
    -- Most recent crew_started for this agent (last 10 min, no finish/fail).
    -- "For this agent" means either: the activity_log row's role column
    -- matches exactly, OR the role is listed in the payload's agents array.
    -- Shared agents (r.project IS NULL) match any project; per-project agents
    -- only match their own project's runs.
    LEFT JOIN LATERAL (
      SELECT
        s.run_id,
        s.crew,
        s.project,
        s.ts AS started_at,
        s.decision_id,
        (SELECT payload->>'summary' FROM decisions WHERE id::text = s.decision_id AND tenant_id = ${tid} LIMIT 1) AS decision_summary
      FROM activity_log s
      WHERE s.event = 'crew_started'
        AND s.tenant_id = ${tid}
        AND s.ts > NOW() - INTERVAL '10 minutes'
        AND (r.project IS NULL OR s.project = r.project)
        AND (
          s.role = r.role
          OR EXISTS (
            SELECT 1
            FROM jsonb_array_elements_text(COALESCE(s.payload->'agents', '[]'::jsonb)) ag
            WHERE ag = r.role
          )
        )
        AND NOT EXISTS (
          SELECT 1 FROM activity_log f
          WHERE f.run_id = s.run_id
            AND f.event IN ('crew_finished', 'crew_failed')
            AND f.tenant_id = ${tid}
        )
      ORDER BY s.ts DESC
      LIMIT 1
    ) live ON TRUE
    -- Open question this agent asked ("blocked" precedence tier).
    LEFT JOIN LATERAL (
      SELECT q.payload->>'target_role' AS target_role
      FROM questions q
      WHERE q.status IN ('open', 'asked')
        AND q.tenant_id = ${tid}
        AND q.payload->>'asker_agent_id' = (r.role || '@' || COALESCE(r.project, 'shared'))
      ORDER BY q.created_at DESC
      LIMIT 1
    ) blocked ON TRUE
    -- Engineer-run PR this agent owns, actively in review ("reviewing" tier).
    -- awaiting_operator_merge_approval and later states are deliberately
    -- excluded — that reads as "blocked on operator", not "in review".
    -- review_status is written only by the review loop, which stops
    -- candidating a record once sync reconciles pr_state; a PR merged
    -- outside the loop would otherwise leave its reviewer "reviewing"
    -- forever (RCA-2 R1). Defer to the reconciled pr_state: only a PR
    -- sync has not closed out (NULL or 'open') can be in review.
    LEFT JOIN LATERAL (
      SELECT er.decision_id, (er.payload->>'pr_number')::int AS pr_number, er.pr_url
      FROM engineer_runs er
      WHERE er.tenant_id = ${tid}
        AND er.payload->>'owner_agent_id' = (r.role || '@' || COALESCE(r.project, 'shared'))
        AND er.payload->>'review_status' IN
          ('assigned', 'reviewing', 'changes_requested', 'creator_responded')
        AND (er.pr_state IS NULL OR er.pr_state = 'open')
      ORDER BY er.completed_at DESC
      LIMIT 1
    ) reviewing ON TRUE
    -- Active standup allocation ("assigned" tier).
    LEFT JOIN LATERAL (
      SELECT aa.reason
      FROM agent_assignments aa
      WHERE aa.tenant_id = ${tid}
        AND aa.active = TRUE
        AND aa.agent_id = (r.role || '@' || COALESCE(r.project, 'shared'))
      ORDER BY aa.started_at DESC
      LIMIT 1
    ) assigned ON TRUE
    ORDER BY r.project NULLS FIRST, r.role
  `) as Array<{
    project: string | null;
    role: string;
    last_event_at: Date | null;
    last_event: string | null;
    last_error: string | null;
    last_decision_id: string | null;
    errored_recently: boolean | null;
    cost_today_usd: number;
    in_flight: boolean | null;
    display_name: string | null;
    last_output: string | null;
    live_run_id: string | null;
    live_crew: string | null;
    live_project: string | null;
    live_decision_id: string | null;
    live_decision_summary: string | null;
    live_started_at: Date | null;
    status: AgentState["status"];
    detail: string | null;
  }>;

  const spentToday = await roleSpendToday(tid);
  for (const r of rows) r.cost_today_usd = spentToday.get(roleKey(r.project, r.role)) ?? 0;
  // team-presets: activity moves onto the seats that do the work now.
  const teams = await loadTeams(tid);

  const recentEventRows = (await s`
    WITH registered_projects AS (
      -- RCA-2 R7: same registry restriction as the presence query above.
      SELECT project AS key FROM tenant_projects WHERE tenant_id = ${tid}
      UNION
      SELECT manifest_json->>'name' AS key FROM tenant_projects
      WHERE tenant_id = ${tid} AND manifest_json->>'name' IS NOT NULL
    ),
    agent_events AS (
      SELECT project, role, ts, event, decision_id, error, payload, id AS event_id
      FROM activity_log
      WHERE ts > NOW() - INTERVAL '30 days' AND role IS NOT NULL
        AND tenant_id = ${tid}
        AND (project IS NULL OR project IN (SELECT key FROM registered_projects))
      UNION ALL
      SELECT
        al.project,
        agent_role AS role,
        al.ts,
        al.event,
        al.decision_id,
        al.error,
        al.payload,
        al.id AS event_id
      FROM activity_log al
      CROSS JOIN LATERAL jsonb_array_elements_text(
        COALESCE(al.payload->'agents', '[]'::jsonb)
      ) AS agent_role
      WHERE al.ts > NOW() - INTERVAL '30 days'
        AND al.payload ? 'agents'
        AND al.tenant_id = ${tid}
        AND (al.project IS NULL OR al.project IN (SELECT key FROM registered_projects))
      UNION ALL
      SELECT project, 'ui_healthchecker' AS role, ts, event, decision_id, error, payload, id AS event_id
      FROM activity_log
      WHERE ts > NOW() - INTERVAL '30 days' AND crew = 'site_sentry'
        AND tenant_id = ${tid}
        AND (project IS NULL OR project IN (SELECT key FROM registered_projects))
    ),
    ranked AS (
      SELECT
        project,
        role,
        ts,
        event,
        decision_id,
        error,
        payload,
        event_id,
        ROW_NUMBER() OVER (PARTITION BY project, role ORDER BY ts DESC, event_id DESC) AS rn
      FROM agent_events
      WHERE event IS NOT NULL
    )
    SELECT
      ranked.project, ranked.role, ranked.ts, ranked.event, ranked.decision_id, ranked.error, ranked.payload,
      (SELECT payload->>'summary' FROM decisions WHERE id::text = ranked.decision_id AND tenant_id = ${tid} LIMIT 1)
        AS decision_summary
    FROM ranked
    -- #335: room for a run of check-ins that fold into one line.
    WHERE rn <= 20
    ORDER BY project NULLS FIRST, role, ts DESC, event_id DESC
  `) as Array<{
    project: string | null;
    role: string;
    ts: Date;
    event: string;
    decision_id: string | null;
    error: string | null;
    payload: Record<string, unknown> | null;
    decision_summary: string | null;
  }>;

  // #335: rows become "what · result" lines with a detail, and runs of
  // check-ins fold into one line (lib/agent-activity.ts).
  const rowsByKey = new Map<string, ActivityRow[]>();
  for (const event of recentEventRows) {
    const key = seatKey(event.role, event.project, teams);
    if (key === null) continue;
    const list = rowsByKey.get(key) ?? [];
    list.push({
      ts: event.ts.toISOString(),
      event: event.event,
      decision_id: event.decision_id,
      decision_summary: event.decision_summary,
      error: event.error,
      payload: event.payload,
    });
    rowsByKey.set(key, list);
  }
  const recentByKey = new Map<string, AgentState["recent_events"]>();
  for (const [key, rows] of rowsByKey) {
    rows.sort((a, b) => Date.parse(b.ts) - Date.parse(a.ts));
    recentByKey.set(key, activityLines(rows, 8));
  }

  // ---- Scaffold the full configured roster ----------------------------------
  // The Floor wants to show every agent that *should exist* in the org, not
  // just those that have already fired. Pull the active project list from
  // Postgres + add SHARED_* roles, then union with the activity-derived data.

  // Tenant project manifests define pods even before their first activity.
  // RCA-2 R7: the founder is a tenant like any other (decision D7) — the
  // founder's projects come from tenant_projects too (PR 5 task 7 backfill
  // registers the YAML portfolio there). The old founder branch unioned
  // decisions/activity/cost history back in, which is exactly how history
  // ghosts (alpha/beta/Demo) reappeared as pods after their rows were
  // cleaned up by hand.
  const projectRows = (await s`
        SELECT DISTINCT COALESCE(manifest_json->>'name', project) AS project
        FROM tenant_projects WHERE tenant_id = ${tid}
      `) as Array<{ project: string | null }>;
  const projects = projectRows
    .map((r) => r.project)
    .filter((p): p is string => Boolean(p))
    .sort();

  const configured = configuredAgentRoster(projects, teams);

  // Lookup map for activity data keyed by `${role}@${project ?? "shared"}`.
  const activityByKey = new Map<string, (typeof rows)[number]>();
  const seated = rowsOnSeats(rows, teams);
  for (const r of seated) {
    activityByKey.set(`${r.role}@${r.project ?? "shared"}`, r);
  }

  const merged = configured.map(({ project, role, seats }) => {
    const key = `${role}@${project ?? "shared"}`;
    const r = activityByKey.get(key);
    return {
      id: key,
      display_name: r?.display_name ?? null,
      role,
      role_tier: tierFor(role),
      project,
      tier: "unknown",
      seats,
      last_event_at: r?.last_event_at ? r.last_event_at.toISOString() : null,
      last_event: r?.last_event ?? null,
      last_error: r?.last_event === "crew_failed" ? r.last_error : null,
      last_output: summarizeAgentOutput(r?.last_output ?? null, r?.last_event ?? null),
      last_decision_id: r?.last_decision_id ?? null,
      in_flight: Boolean(r?.in_flight) || liveRunFromRow(r) !== null,
      errored: Boolean(r?.errored_recently),
      cost_today_usd: r?.cost_today_usd ?? 0,
      recent_events: recentByKey.get(key) ?? [],
      live_run: liveRunFromRow(r),
      status: r?.status ?? "available",
      detail: r?.detail ?? null,
    };
  });

  // Surface any activity-derived agents that aren't in the static roster
  // (e.g. the `pr_followup` synthetic agent the PR-followup sweep emits).
  // Their seats default to 1.
  for (const r of seated) {
    // RCA-2 R7: unregistered projects never surface, founder included —
    // the presence query already restricts rows to the registry, and this
    // is the same rule at the merge step.
    if (r.project && !projects.includes(r.project)) continue;
    const key = `${r.role}@${r.project ?? "shared"}`;
    if (configured.some((c) => `${c.role}@${c.project ?? "shared"}` === key)) {
      continue;
    }
    merged.push({
      id: key,
      display_name: r.display_name,
      role: r.role,
      role_tier: tierFor(r.role),
      project: r.project,
      tier: "unknown",
      seats: 1,
      last_event_at: r.last_event_at ? r.last_event_at.toISOString() : null,
      last_event: r.last_event,
      last_error: r.last_event === "crew_failed" ? r.last_error : null,
      last_output: summarizeAgentOutput(r.last_output, r.last_event),
      last_decision_id: r.last_decision_id,
      in_flight: Boolean(r.in_flight) || liveRunFromRow(r) !== null,
      errored: Boolean(r.errored_recently),
      cost_today_usd: r.cost_today_usd,
      recent_events: recentByKey.get(key) ?? [],
      live_run: liveRunFromRow(r),
      status: r.status,
      detail: r.detail,
    });
  }

  return merged;
}

function liveRunFromRow(
  r: {
    live_run_id: string | null;
    live_crew: string | null;
    live_project: string | null;
    live_decision_id: string | null;
    live_decision_summary: string | null;
    live_started_at: Date | null;
  } | undefined,
): AgentState["live_run"] {
  if (!r || !r.live_run_id || !r.live_crew || !r.live_started_at) return null;
  return {
    run_id: r.live_run_id,
    crew: r.live_crew,
    project: r.live_project,
    decision_id: r.live_decision_id,
    decision_summary: r.live_decision_summary,
    started_at: r.live_started_at.toISOString(),
  };
}

function summarizeAgentOutput(output: string | null, fallback: string | null): string | null {
  const text = (output ?? fallback ?? "").trim();
  if (!text) return null;
  // No decision summary: the fallback is a raw activity event name
  // (`crew_finished`) — never show the enum as prose (#244).
  if (!output && /^[a-z][a-z0-9_]*$/.test(text)) {
    return humanizeEventName(text).toLowerCase();
  }
  const clean = text.replace(/\s+/g, " ");
  return clean.length > 96 ? `${clean.slice(0, 95)}…` : clean;
}

// ---------- Work items (pipeline view) ----------

export async function listOpenWorkItems(): Promise<WorkItem[]> {
  const s = sql();
  const tid = await getTenantId();
  // The Neon serverless template-tag only handles bound values; raw SQL
  // fragments are inlined directly in the query string. The stage CASE
  // stays inline.
  const rows = (await s`
    SELECT
      d.id::text AS decision_id,
      d.project,
      COALESCE(d.payload->>'summary', '(no summary)') AS summary,
      d.risk,
      CASE
        WHEN d.status = 'pending' THEN 'awaiting_you'
        WHEN d.status = 'rejected' THEN 'merged'
        WHEN d.status = 'timed_out' THEN 'merged'
        WHEN d.status = 'executed' AND er.pr_state = 'merged' THEN 'merged'
        WHEN d.status = 'executed' AND er.payload->>'ci_conclusion' = 'failure' THEN 'ci'
        WHEN d.status = 'executed' AND er.payload->>'ci_conclusion' = 'pending' THEN 'ci'
        WHEN d.status = 'executed' THEN 'review'
        WHEN d.status = 'approved' AND er.decision_id IS NULL THEN 'approved'
        WHEN d.status = 'approved' THEN 'coding'
        ELSE 'proposed'
      END AS stage,
      er.pr_url,
      (er.payload->>'pr_number')::int AS pr_number,
      er.payload->>'ci_conclusion' AS ci_conclusion,
      GREATEST(d.created_at, d.resolved_at, er.completed_at) AS stage_since
    FROM decisions d
    LEFT JOIN engineer_runs er ON er.decision_id = d.id::text AND er.tenant_id = ${tid}
    WHERE d.tenant_id = ${tid}
      AND d.status IN ('pending', 'approved', 'executed')
      AND COALESCE(er.pr_state, 'open') IN ('open', 'closed')
      AND COALESCE(d.payload->>'summary', '') NOT LIKE '%[DRY RUN]%'
    ORDER BY GREATEST(d.created_at, d.resolved_at, er.completed_at) DESC NULLS LAST
    LIMIT 50
  `) as Array<{
    decision_id: string;
    project: string;
    summary: string;
    risk: "low" | "medium" | "high";
    stage: WorkItemStage;
    pr_url: string | null;
    pr_number: number | null;
    ci_conclusion: string | null;
    stage_since: Date | null;
  }>;

  const now = Date.now();
  return rows
    .filter((r) => r.stage !== "merged") // keep view focused on in-flight
    .map((r) => {
      const stageSince = r.stage_since ? r.stage_since.getTime() : now;
      const ageHours = (now - stageSince) / 3_600_000;
      const stalled =
        (r.stage === "awaiting_you" && ageHours > 24) ||
        (r.stage === "ci" && r.ci_conclusion === "failure" && ageHours > 6) ||
        (r.stage === "coding" && ageHours > 0.5);

      return {
        decision_id: r.decision_id,
        project: r.project,
        summary: r.summary,
        risk: r.risk,
        stage: r.stage,
        pr_url: r.pr_url,
        pr_number: r.pr_number,
        ci_conclusion: r.ci_conclusion,
        stage_since: (r.stage_since ?? new Date()).toISOString(),
        stalled,
      };
    });
}

// ---------- Activity stream ----------

export async function listRecentEvents(opts: {
  limit?: number;
  sinceId?: number;
  project?: string;
  role?: string;
  event?: string;
  windowMinutes?: number;
}): Promise<ActivityEvent[]> {
  const s = sql();
  const tid = await getTenantId();
  const limit = Math.min(opts.limit ?? 100, 500);
  const sinceId = opts.sinceId ?? 0;
  const windowMinutes = Math.min(Math.max(opts.windowMinutes ?? 60, 1), 24 * 60);

  // Filter clauses are stitched conditionally so we don't send empty SQL.
  const rows = (await s`
    SELECT
      al.id::int8 AS id,
      al.ts,
      al.event,
      al.project,
      al.role,
      al.decision_id,
      d.payload->>'summary' AS decision_summary,
      al.crew,
      al.run_id,
      al.error,
      al.payload,
      -- RCA-2 R4: the #415 recovery rule, shared with Home's needs-you
      -- tile (lib/needs-you.ts) and the Jobs list's recovered_at
      -- (lib/job-queries.ts): a job failure a later job of the same kind
      -- and project has succeeded past is history, not a current failure.
      -- Carrying the first such success's finish time lets the River
      -- render the row as recovered instead of contradicting Home.
      CASE WHEN al.event IN ('job_dead', 'job_retrying')
            AND al.payload->>'kind' IS NOT NULL THEN (
        SELECT MIN(s.finished_at) FROM jobs s
        WHERE s.tenant_id = ${tid}
          AND s.kind = al.payload->>'kind'
          AND s.project IS NOT DISTINCT FROM al.project
          AND s.status = 'succeeded'
          AND s.finished_at > al.ts
      ) END AS recovered_at
    FROM activity_log al
    LEFT JOIN decisions d ON d.id::text = al.decision_id AND d.tenant_id = ${tid}
    WHERE al.tenant_id = ${tid}
      AND al.id > ${sinceId}
      AND al.ts > NOW() - (${windowMinutes}::text || ' minutes')::interval
      -- Example/placeholder projects ("Demo" ships in the repo; "repo" is a
      -- test placeholder) are not this tenant's work: hidden unless the tenant
      -- really has a project of that name.
      AND (al.project IS NULL OR al.project NOT IN ('Demo', 'repo') OR EXISTS (
        SELECT 1 FROM tenant_projects tp
        WHERE tp.tenant_id = ${tid}
          AND (tp.project = al.project OR tp.manifest_json->>'name' = al.project)))
      AND (${opts.project ?? null}::text IS NULL OR al.project = ${opts.project ?? null})
      AND (${opts.role ?? null}::text IS NULL OR al.role = ${opts.role ?? null})
      AND (${opts.event ?? null}::text IS NULL OR al.event = ${opts.event ?? null})
    ORDER BY al.id DESC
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
    recovered_at: Date | null;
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
    recovered_at: r.recovered_at ? r.recovered_at.toISOString() : null,
  }));
}

// ---------- Cost ----------

export async function tenantSandboxLimits(
  tid: string,
  asOf: Date | null = null,
): Promise<CostSummary["sandbox_limits"]> {
  return sandboxSpend(tid, asOf);
}

/**
 * The live spend answer and what the ledger proves (#772); callers that
 * serve it attach provenance (lib/cost-provenance). The weekly budget is
 * a manifest fact read in the same snapshot (PR 5 task 5: no env or
 * hardcoded fallback; null is honest absence).
 */
export async function costSummary(): Promise<CostSummary> {
  return costSummaryFor(await getTenantId());
}

/** The spend answer for a tenant the caller already resolved, so the
 * read and its provenance are bound to one scope (#772). */
export async function costSummaryFor(tid: string): Promise<CostSummary> {
  const row = await tenantSpendSnapshot(tid);
  // Spend totals and per-project limits share one DB snapshot, and the
  // budget comes from that same snapshot — null when no manifest budget
  // exists (honest absence, PR 5 task 5; no env/hardcoded fallback).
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
    ledger: row.ledger,
  };
}

// ---------- Questions ----------

/**
 * The /api/questions list: waiting questions PLUS recently settled ones
 * (dropped / decided within 14 days — answering one reopens it, #287).
 * Consumers must split by WAITING_QUESTION_STATUSES (lib/decisions-inbox)
 * before counting or heading anything "waiting"; the raw list's length is
 * not a waiting count.
 */
export async function listOpenQuestions(): Promise<Question[]> {
  const s = sql();
  const tid = await getTenantId();
  return mapOpenQuestions(await openQuestionsQuery(s as unknown as QuestionsSql, tid));
}

type QuestionsSql = (strings: TemplateStringsArray, ...values: unknown[]) => Promise<unknown>;

/**
 * Continue one waiting kind after a cursor from lib/questions-waiting
 * (#804): only that kind's waiting rows after it, in the one priority.
 */
export type OpenQuestionsPage = { kind: "questions" | "merges"; after: Cursor };

/**
 * The /api/questions read, un-awaited so the route can run it in one
 * read-only snapshot with the waiting counts (#804, Dot). Waiting rows come
 * in the one priority from lib/questions-waiting (nearest decide_at first,
 * none last, oldest, id), each kind paged apart (WAITING_PAGE);
 * recently settled rows follow, newest first, at most 50.
 */
export function openQuestionsQuery(s: QuestionsSql, tid: string, page: OpenQuestionsPage | null = null): Promise<unknown> {
  const pageKind = page?.kind ?? null;
  return s`
    WITH base AS (
      SELECT q.*,
             (status IN ('open', 'escalated', 'asked') AND payload->>'answer' IS NULL) AS waiting,
             COALESCE(payload->>'kind', '') = 'merge_pr' AS is_merge,
             COALESCE((payload->>'decide_at')::timestamptz, 'infinity'::timestamptz) AS sort_k
      FROM questions q
      WHERE q.tenant_id = ${tid}
        AND NOT (COALESCE(payload->>'target_role', '') = 'principal_engineer'
          AND payload->>'escalated_at' IS NULL
          AND COALESCE(payload->>'authority', '') NOT IN ('cto', 'owner'))
        AND (
          -- Waiting: the same set lib/questions-waiting counts (#789).
          (status IN ('open', 'escalated', 'asked') AND payload->>'answer' IS NULL)
          -- Dropped in the last two weeks: answering one reopens it.
          OR (status = 'dropped' AND (payload->>'decide_at')::timestamptz > now() - interval '14 days')
          -- Decided by the crew in the last two weeks: answering one overrides it.
          OR (status = 'decided' AND (payload->>'meeting_at')::timestamptz > now() - interval '14 days')
        )
    ),
    paged AS (
      SELECT * FROM base
      WHERE ${pageKind}::text IS NULL
        OR (waiting AND is_merge = (${pageKind}::text = 'merges')
          AND (sort_k, created_at, id::text COLLATE "C")
            > (${page?.after.k ?? null}::timestamptz, ${page?.after.c ?? null}::timestamptz, ${page?.after.id ?? null}::text COLLATE "C"))
    ),
    ranked AS (
      SELECT paged.*,
             count(*) OVER (PARTITION BY waiting, is_merge)::int AS kind_after,
             row_number() OVER (
               PARTITION BY waiting, is_merge
               ORDER BY CASE WHEN waiting THEN sort_k END,
                        CASE WHEN waiting THEN created_at END,
                        CASE WHEN waiting THEN id::text END COLLATE "C",
                        CASE WHEN NOT waiting THEN created_at END DESC,
                        CASE WHEN NOT waiting THEN id::text END COLLATE "C" DESC
             ) AS rn,
             CASE WHEN sort_k = 'infinity'::timestamptz THEN 'infinity'
               ELSE to_char(sort_k AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"') END
             || '|' || to_char(created_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"')
             || '|' || id::text AS cursor
      FROM paged
    )
    SELECT
      id,
      project,
      payload->>'asker_role' AS asker_role,
      payload->>'asker_agent_id' AS asker_agent_id,
      (
        SELECT ap.display_name FROM agent_profiles ap
        WHERE ap.tenant_id = ${tid} AND ap.agent_id = questions.payload->>'asker_agent_id'
        LIMIT 1
      ) AS asker_display_name,
      target_role,
      payload->>'question' AS question,
      payload->>'context' AS context,
      payload->>'why' AS why,
      payload->>'default_answer' AS default_answer,
      payload->>'direction_id' AS direction_id,
      payload->>'related_decision_id' AS related_decision_id,
      payload->>'related_pr_url' AS related_pr_url,
      payload->>'related_pr_repo' AS related_pr_repo,
      (payload->>'related_pr_number')::int AS related_pr_number,
      -- PR 5 task 4: resolve the referenced PR's CURRENT state/title
      -- from its owning record at read time (the question stores only
      -- the reference). No matching run row -> both stay null and the
      -- mapping flags the reference unavailable.
      (SELECT er.pr_state FROM engineer_runs er
        WHERE er.tenant_id = ${tid} AND er.pr_url = payload->>'related_pr_url'
        ORDER BY er.completed_at DESC NULLS LAST LIMIT 1) AS related_pr_state,
      (SELECT er.payload->>'pr_title' FROM engineer_runs er
        WHERE er.tenant_id = ${tid} AND er.pr_url = payload->>'related_pr_url'
        ORDER BY er.completed_at DESC NULLS LAST LIMIT 1) AS related_pr_title,
      (SELECT d.status FROM decisions d
        WHERE d.tenant_id = ${tid}
          AND d.id::text = payload->>'related_decision_id' LIMIT 1) AS related_decision_status,
      status,
      created_at,
      (payload->>'escalated_at')::timestamptz AS escalated_at,
      (payload->>'decide_at')::timestamptz AS decide_at,
      payload->>'risk' AS risk,
      payload->>'authority' AS authority,
      payload->>'dropped_reason' AS dropped_reason,
      payload->>'decision' AS decision,
      payload->>'decided_by' AS decided_by,
      payload->>'recommendation' AS recommendation,
      COALESCE((payload->>'nudges_sent')::int, 0) AS nudges_sent,
      payload->>'meeting_run_id' AS meeting_run_id,
      payload->>'kind' AS kind,
      waiting,
      cursor,
      kind_after
    FROM ranked AS questions
    WHERE rn <= CASE WHEN waiting THEN ${WAITING_PAGE}::int ELSE 50 END
    -- #789: waiting rows first, so recently settled ones can never push a
    -- waiting question off the list; questions before merge requests, each
    -- in the one priority.
    ORDER BY waiting DESC, is_merge, rn
  `;
}

/** Waiting rows of one kind after this page, by the same snapshot (#804). */
export type OpenQuestionsMeta = { questionsAfter: number; mergesAfter: number };

export function openQuestionsMeta(result: unknown): OpenQuestionsMeta {
  const rows = result as Array<{ waiting: boolean; kind: string | null; kind_after: number }>;
  const after = (merge: boolean) =>
    Number(rows.find((r) => r.waiting && (r.kind === "merge_pr") === merge)?.kind_after ?? 0);
  return { questionsAfter: after(false), mergesAfter: after(true) };
}

export function mapOpenQuestions(result: unknown): Question[] {
  const rows = result as Array<{
    id: string;
    project: string;
    asker_role: string;
    asker_agent_id: string;
    asker_display_name: string | null;
    target_role: string;
    question: string;
    context: string | null;
    why: string | null;
    default_answer: string | null;
    direction_id: string | null;
    related_decision_id: string | null;
    related_pr_url: string | null;
    related_pr_repo: string | null;
    related_pr_number: number | null;
    related_pr_state: string | null;
    related_pr_title: string | null;
    related_decision_status: string | null;
    status: "open" | "escalated" | "asked" | "dropped" | "decided";
    created_at: Date;
    escalated_at: Date | null;
    decide_at: Date | null;
    risk: "low" | "medium" | "high" | null;
    authority: "po" | "cto" | "owner" | null;
    dropped_reason: string | null;
    decision: string | null;
    decided_by: string | null;
    recommendation: string | null;
    nudges_sent: number;
    meeting_run_id: string | null;
    kind: string | null;
    waiting: boolean;
    cursor: string;
  }>;

  return rows.map((r) => ({
    id: r.id,
    project: r.project,
    asker_role: r.asker_role,
    asker_agent_id: r.asker_agent_id,
    asker_display_name: r.asker_display_name,
    target_role: r.target_role,
    question: r.question,
    context: r.context,
    why: r.why,
    default_answer: r.default_answer,
    direction_id: r.direction_id,
    related_decision_id: r.related_decision_id,
    related_pr_url: r.related_pr_url,
    related_pr_repo: r.related_pr_repo,
    related_pr_number: r.related_pr_number,
    related_pr_state: r.related_pr_state,
    related_pr_title: r.related_pr_title,
    related_decision_status: r.related_decision_status,
    // A referenced PR with no owning run row is explicitly unavailable
    // (removed or never recorded) — not silently blank.
    related_reference_unavailable:
      r.related_pr_url !== null && r.related_pr_state === null && r.related_pr_title === null,
    status: r.status,
    created_at: r.created_at.toISOString(),
    escalated_at: r.escalated_at ? r.escalated_at.toISOString() : null,
    decide_at: r.decide_at ? r.decide_at.toISOString() : null,
    risk: r.risk,
    authority: r.authority,
    dropped_reason: r.dropped_reason,
    decision: r.decision,
    decided_by: r.decided_by,
    recommendation: r.recommendation,
    nudges_sent: Number(r.nudges_sent),
    meeting_run_id: r.meeting_run_id,
    kind: r.kind,
    ...(r.waiting ? { cursor: r.cursor } : {}),
  }));
}

// ---------- Hero event ----------

const MEANINGFUL_EVENTS = [
  "pr_opened",
  "pr_merged",
  "decision_resolved",
  "decision_submitted",
  "audit_finding_created",
  "question_submitted",
  "question_escalated",
  "question_dropped",
  "engineer_run_completed",
  "incident_opened",
  "incident_regressed",
  "incident_resolved",
  "crew_failed",
  "scrum_created",
];

/** How far back the hero looks. Older than this, the strip says nothing
 * rather than presenting a months-old event as the latest news. */
export const HERO_WINDOW_DAYS = 7;

/** Most attention-worthy recent event for the page hero strip. */
export async function getHeroEvent(): Promise<HeroEvent> {
  const s = sql();
  const tid = await getTenantId();
  let rows = (await s`
    SELECT ts, event, project, role, decision_id, crew, run_id, error, payload
    FROM activity_log
    WHERE tenant_id = ${tid}
      AND event = ANY(${MEANINGFUL_EVENTS})
      AND ts > NOW() - make_interval(days => ${HERO_WINDOW_DAYS})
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
    // Soft fallback: surface the freshest crew run.
    rows = (await s`
      SELECT ts, event, project, role, decision_id, crew, run_id, error, payload
      FROM activity_log
      WHERE tenant_id = ${tid}
        AND event = 'crew_finished'
        AND ts > NOW() - make_interval(days => ${HERO_WINDOW_DAYS})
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
    incident: await heroIncident(r.event, r.payload),
  };
}

/** The incident behind a hero event. Founder only; missing data just leaves
 * the plain sentence. */
async function heroIncident(
  event: string,
  payload: Record<string, unknown> | null,
): Promise<IncidentBrief | undefined> {
  const id = payload?.["incident_id"];
  if (!event.startsWith("incident_") || typeof id !== "string") return undefined;
  if (!(await getCurrentTenant()).founder) return undefined;
  const s = sql();
  // tenant-scoping: allow-global — founder-only, like /admin/incidents: the
  // affected project names and latest error across tenants, never tenant ids.
  const rows = (await s`
    SELECT i.summary, i.severity, i.status, i.resolution, i.regression, i.first_seen,
           i.last_seen, i.resolved_at, i.occurrences,
           (SELECT left(x.sample_error, 600) FROM incident_impacts x
             WHERE x.incident_id = i.id ORDER BY x.last_seen DESC LIMIT 1) AS sample,
           (SELECT string_agg(DISTINCT NULLIF(x.project, ''), ', ') FROM incident_impacts x
             WHERE x.incident_id = i.id) AS projects,
           (SELECT string_agg(DISTINCT x.kind, ',') FROM incident_impacts x
             WHERE x.incident_id = i.id) AS kinds,
           d.state AS diagnosis_state, d.result->>'cause' AS cause,
           f.state AS fix_state, f.pr_number AS fix_pr
    FROM incidents i
    LEFT JOIN incident_diagnoses d ON d.incident_id = i.id
    LEFT JOIN incident_fixes f ON f.incident_id = i.id
    WHERE i.id::text = ${id}
  `) as Record<string, unknown>[];
  const r = rows[0];
  if (!r) return undefined;
  const text = (v: unknown) => (typeof v === "string" && v ? v : null);
  return incidentBrief({
    summary: String(r.summary),
    sample: text(r.sample),
    severity: String(r.severity),
    status: String(r.status),
    resolution: text(r.resolution),
    regression: Boolean(r.regression),
    firstSeen: new Date(r.first_seen as string),
    lastSeen: new Date(r.last_seen as string),
    resolvedAt: r.resolved_at ? new Date(r.resolved_at as string) : null,
    occurrences: Number(r.occurrences),
    projects: text(r.projects),
    kinds: text(r.kinds),
    diagnosisState: text(r.diagnosis_state),
    cause: text(r.cause),
    fixState: text(r.fix_state),
    fixPr: r.fix_pr == null ? null : Number(r.fix_pr),
  });
}

// ---------- Sprint Board ----------

import {
  type SprintBoard,
  type SprintCard,
  type SprintColumn,
  type SprintReviewer,
  type SprintReviewStatus,
  type SprintWindow,
  type Task,
  type AgentMemory,
  StructuredSprintPlanSchema,
} from "./schemas";
import {
  mergeDeclaredChecks,
  siteHealthCheckState,
  type DeclaredCheck,
  type DeclaredProjectChecks,
} from "./sentry";

/**
 * Build the kanban view of the org.
 *
 * Lanes follow the operator narrative: idea → human gate → engineer → CI →
 * review → merge. Every visible card is a Decision Record in some state; the
 * Decision id is the stable key callers use for approve/reject/merge.
 *
 * Cards labelled `[DRY RUN]` are filtered out — they have no real plan and
 * pollute the board.
 */
// Board-column ordering, least-advanced → most. Used to place a story at the
// column of its least-progressed subtask.
const COLUMN_RANK: Record<SprintColumn, number> = {
  backlog: 0,
  awaiting_you: 1,
  approved: 2,
  in_progress: 3,
  review: 4,
  done: 5,
};

// Map a Task.status to the board column its subtask sits in.
function taskBoardColumn(status: Task["status"]): SprintColumn | null {
  switch (status) {
    case "unassigned":
    case "queued":
      // Both are "work not yet started". The board hides the backlog lane,
      // so surface these in the visible "approved/queued" column rather than
      // letting an unassigned subtask hide the whole story.
      return "approved";
    case "in_progress":
    case "blocked":
      return "in_progress";
    case "review":
      return "review";
    case "done":
      return "done";
    case "cancelled":
      return null; // excluded — a cancelled subtask never holds the story back
    default:
      return null;
  }
}

/**
 * Derive a story's board column from its subtasks: the least-advanced
 * (lowest-rank) column across all non-cancelled subtasks. A story only
 * reaches "done" when every subtask is done. Falls back to the
 * decision-derived column when the story has no subtasks.
 */
/** An ISO timestamp from a text or Date column, or null when absent or unparseable. */
function isoOrNull(v: Date | string | null | undefined): string | null {
  if (v === null || v === undefined || v === "") return null;
  const d = v instanceof Date ? v : new Date(v);
  return Number.isFinite(d.getTime()) ? d.toISOString() : null;
}

function storyColumnFromTasks(tasks: Task[], fallback: SprintColumn): SprintColumn {
  let least: SprintColumn | null = null;
  for (const t of tasks) {
    const col = taskBoardColumn(t.status);
    if (col === null) continue;
    if (least === null || COLUMN_RANK[col] < COLUMN_RANK[least]) {
      least = col;
    }
  }
  return least ?? fallback;
}

export async function listSprintBoard(
  project?: string,
  // Default is last_30d, not this_week: the board is a work queue, and a
  // Monday-00:00-UTC week boundary must not hide pending approvals and
  // in-flight stories created last week (first-user finding, Dec 6, 2026 —
  // the default view emptied on Sunday evening US time).
  window: SprintWindow = "last_30d",
): Promise<SprintBoard> {
  const s = sql();
  const tid = await getTenantId();
  const { since, until } = sprintWindowBounds(window);

  // Projects strip for the tab UI — projects with at least one non-dry-run
  // decision, regardless of status, sorted alphabetically.
  const projectRows = (await s`
    SELECT DISTINCT project
    FROM decisions
    WHERE tenant_id = ${tid}
      AND COALESCE(payload->>'summary', '') NOT LIKE '%[DRY RUN]%'
    ORDER BY project
  `) as Array<{ project: string }>;
  const projects = projectRows.map((r) => r.project);

  const rows = (await s`
    SELECT
      d.id::text AS decision_id,
      d.project,
      d.type,
      d.status AS decision_status,
      d.risk,
      d.created_at,
      d.resolved_at,
      NULLIF(d.payload->>'resolved_reason', '') AS resolved_reason,
      COALESCE(d.payload->>'summary', '(no summary)') AS summary,
      d.payload->>'rationale' AS rationale,
      d.payload->>'diff_or_plan' AS diff_or_plan,
      COALESCE((d.payload->>'sprint_number')::int, d.sprint_number) AS sprint_number,
      COALESCE(d.structured_plan, d.payload->'structured_plan') AS structured_plan,
      CASE
        WHEN d.payload->>'priority' IN ('p1', 'p2', 'p3') THEN d.payload->>'priority'
        WHEN lower(COALESCE(d.payload->>'requested_by_role', '')) IN (
          'ceo', 'cto', 'md', 'managing_director', 'chair', 'board',
          'chief_product_officer', 'coo'
        ) THEN 'p1'
        WHEN lower(COALESCE(d.payload->>'requested_by_role', '')) IN (
          'principal', 'principal_engineer', 'pm', 'product_manager',
          'portfolio_owner', 'security_champion', 'spokesperson',
          'pr_followup', 'pr_review_loop'
        ) THEN 'p2'
        ELSE 'p3'
      END AS priority,
      CASE
        WHEN d.payload ? 'expedited' THEN COALESCE((d.payload->>'expedited')::boolean, false)
        WHEN lower(COALESCE(d.payload->>'requested_by_role', '')) IN (
          'ceo', 'cto', 'md', 'managing_director', 'chair', 'board',
          'chief_product_officer', 'coo', 'principal', 'principal_engineer',
          'pm', 'product_manager', 'portfolio_owner', 'security_champion',
          'spokesperson', 'pr_followup', 'pr_review_loop'
        ) THEN true
        ELSE false
      END AS expedited,
      d.payload->>'requested_by_role' AS requested_by_role,
      d.payload->'engineer_dispatch'->>'status' AS dispatch_status,
      d.payload->>'notification_error' AS notification_error,
      d.payload->'engineer_dispatch'->>'at' AS dispatch_at,
      d.payload->>'proposer_role' AS proposer_role,
      d.payload->>'proposer_display_name' AS proposer_display_name,
      (d.payload ? 'security_review') AS has_security_review,
      (d.payload ? 'critique') AS has_devils_advocate,
      CASE
        WHEN d.status = 'pending' THEN 'awaiting_you'
        -- #260: a rejected or expired proposal is closed, not gone. It sits
        -- in Done with a Rejected/Expired state, which the board lists only
        -- under "Show unshipped", so the owner can see what they turned down.
        WHEN d.status IN ('rejected', 'timed_out') THEN 'done'
        WHEN d.status = 'executed' AND er.pr_state = 'merged' THEN 'done'
        WHEN d.status = 'executed' AND er.pr_state = 'closed' THEN 'done'
        -- Review of #602: a standing request for changes, on GitHub or from
        -- the crew, outranks green CI, so the card is not "ready to merge".
        -- Mirrors prReadiness in card-plan.ts.
        WHEN d.status = 'executed' AND (
          er.payload->>'gh_review_state' = 'changes_requested'
          OR er.payload->>'review_status' = 'changes_requested'
        ) THEN 'in_progress'
        WHEN d.status = 'executed' AND er.payload->>'ci_conclusion' = 'failure' THEN 'in_progress'
        WHEN d.status = 'executed' AND er.payload->>'ci_conclusion' = 'pending' THEN 'in_progress'
        WHEN d.status = 'executed' AND er.payload->>'ci_conclusion' = 'success' THEN 'review'
        WHEN d.status = 'executed' THEN 'review'
        WHEN d.status = 'approved' AND er.decision_id IS NULL THEN 'approved'
        WHEN d.status = 'approved' THEN 'in_progress'
        ELSE 'backlog'
      END AS column,
      er.pr_url,
      er.pr_state,
      (er.payload->>'pr_number')::int AS pr_number,
      er.payload->>'ci_conclusion' AS ci_conclusion,
      er.payload->>'ci_last_checked_at' AS ci_checked_at,
      er.payload->>'sync_error' AS sync_error,
      er.payload->>'review_status' AS explicit_review_status,
      er.payload->'reviewers' AS explicit_reviewers,
      -- Per-PR iteration counter. Org repo renamed followup_attempts to
      -- iteration_count in the pr-lifecycle-resilience change (Phase 3).
      -- Reads tolerate both keys until every record has been re-saved on
      -- the new schema.
      COALESCE(
        (er.payload->>'iteration_count')::int,
        (er.payload->>'followup_attempts')::int,
        0
      ) AS iteration_count,
      er.payload->>'last_failure_kind' AS last_failure_kind,
      NULLIF(er.payload->>'last_followup_at', '')::timestamptz AS last_followup_at,
      NULLIF(er.payload->>'qa_review_posted_at', '')::timestamptz AS qa_review_posted_at,
      COALESCE((er.payload->>'operator_comment_posted')::boolean, false) AS operator_comment_posted,
      er.payload->>'merge_blocked_reason' AS merge_blocked_reason,
      er.payload->>'superseded_by_pr_url' AS superseded_by_pr_url,
      er.payload->>'skip_reason' AS skip_reason,
      NULLIF(er.payload->>'superseded_at', '')::timestamptz AS superseded_at,
      NULLIF(er.payload->>'human_handoff_posted_at', '')::timestamptz AS human_handoff_posted_at,
      er.payload->>'gh_review_state' AS gh_review_state,
      NULLIF(er.payload->>'gh_changes_requested_at', '') AS gh_changes_requested_at,
      NULLIF(er.payload->>'gh_changes_requested_commit', '') AS gh_changes_requested_commit,
      NULLIF(er.payload->>'gh_head_sha', '') AS gh_head_sha,
      NULLIF(er.payload->>'gh_review_event_at', '') AS gh_review_event_at,
      NULLIF(er.payload->>'last_synced_at', '') AS last_synced_at,
      -- When the crew's reviewers asked for changes: the newest comment of a
      -- reviewer whose standing verdict is changes_requested.
      (
        SELECT MAX(NULLIF(rv->>'comment_posted_at', ''))
        FROM jsonb_array_elements(
          CASE WHEN jsonb_typeof(er.payload->'reviewers') = 'array'
            THEN er.payload->'reviewers' ELSE '[]'::jsonb END
        ) rv
        WHERE rv->>'status' = 'changes_requested'
      ) AS crew_changes_requested_at,
      fx.status AS repair_status,
      fx.at AS repair_at,
      ej.status AS exec_job_status,
      ej.run_at AS exec_job_run_at,
      ej.attempts AS exec_job_attempts,
      ej.last_error AS exec_job_error,
      lc.crew AS live_crew_name,
      lc.started_at AS live_crew_started_at,
      lc.agents AS live_crew_agents,
      lc.run_id AS live_crew_run_id,
      GREATEST(d.created_at, d.resolved_at, er.completed_at) AS stage_since
    FROM decisions d
    LEFT JOIN engineer_runs er ON er.decision_id = d.id::text AND er.tenant_id = ${tid}
    LEFT JOIN LATERAL (
      -- #227: the latest execute job this Decision's approval queued, so the
      -- card can say what the engineer run is waiting on.
      SELECT j.status, j.run_at, j.attempts, j.last_error
      FROM jobs j
      WHERE j.tenant_id = ${tid}
        AND j.kind = 'execute_approved'
        AND j.payload->>'decision_id' = d.id::text
      ORDER BY j.created_at DESC
      LIMIT 1
    ) ej ON TRUE
    LEFT JOIN LATERAL (
      -- Most recent crew_started for this Decision with no matching
      -- crew_finished/crew_failed in the last 10 minutes. Mirrors the
      -- Python RUNNING_WINDOW_SECONDS = 10*60 invariant in activity.py.
      SELECT
        s.crew,
        s.ts AS started_at,
        COALESCE(s.payload->'agents', '[]'::jsonb) AS agents,
        s.run_id
      FROM activity_log s
      WHERE s.tenant_id = ${tid}
        AND s.decision_id = d.id::text
        AND s.event = 'crew_started'
        AND s.ts > NOW() - INTERVAL '10 minutes'
        AND NOT EXISTS (
          SELECT 1 FROM activity_log f
          WHERE f.tenant_id = ${tid}
            AND f.run_id = s.run_id
            AND f.event IN ('crew_finished', 'crew_failed')
        )
      ORDER BY s.ts DESC
      LIMIT 1
    ) lc ON TRUE
    LEFT JOIN LATERAL (
      -- Review of #602: what the repair queue itself holds for this PR, so a
      -- card says "queued" only on a queue receipt. A fix decision is the
      -- tenant repair path's unit of work (scheduled/fix_decision.py):
      -- approved = queued, executed = its engineer run happened.
      SELECT
        fd.status,
        COALESCE(fr.completed_at, fd.resolved_at, fd.created_at) AS at
      FROM decisions fd
      LEFT JOIN engineer_runs fr ON fr.decision_id = fd.id::text AND fr.tenant_id = ${tid}
      WHERE fd.tenant_id = ${tid}
        AND fd.payload->>'proposer_role' = 'fix_decision'
        AND fd.payload->>'original_decision_id' = d.id::text
        AND fd.status IN ('approved', 'executed')
      ORDER BY fd.created_at DESC
      LIMIT 1
    ) fx ON TRUE
    WHERE d.tenant_id = ${tid}
      AND COALESCE(d.payload->>'summary', '') NOT LIKE '%[DRY RUN]%'
      AND (${project ?? null}::text IS NULL OR d.project = ${project ?? null})
      AND (
        ${since}::timestamptz IS NULL
        OR GREATEST(d.created_at, d.resolved_at, er.completed_at) >= ${since}
      )
      AND (
        ${until}::timestamptz IS NULL
        OR GREATEST(d.created_at, d.resolved_at, er.completed_at) < ${until}
      )
    -- #399: a total order. stage_since ties (two rows created in the same
    -- second) otherwise come back in whatever order Postgres pleases, so
    -- the board could present the same sprint's cards in a different
    -- order — and a different one expanded — on consecutive reads.
    ORDER BY GREATEST(d.created_at, d.resolved_at, er.completed_at) DESC NULLS LAST,
      d.created_at DESC, d.id DESC
    LIMIT 200
  `) as Array<{
    decision_id: string;
    project: string;
    type: string;
    decision_status: string;
    risk: "low" | "medium" | "high";
    created_at: Date;
    resolved_at: Date | null;
    resolved_reason: string | null;
    summary: string;
    rationale: string | null;
    diff_or_plan: string | null;
    sprint_number: number | null;
    structured_plan: unknown;
    priority: "p1" | "p2" | "p3";
    expedited: boolean;
    requested_by_role: string | null;
    dispatch_status: string | null;
    notification_error: string | null;
    dispatch_at: string | null;
    proposer_role: string | null;
    proposer_display_name: string | null;
    has_security_review: boolean;
    has_devils_advocate: boolean;
    column: SprintColumn | null;
    pr_url: string | null;
    pr_state: string | null;
    pr_number: number | null;
    ci_conclusion: string | null;
    ci_checked_at: string | null;
    sync_error: string | null;
    explicit_review_status: string | null;
    explicit_reviewers: unknown;
    iteration_count: number;
    last_failure_kind: string | null;
    last_followup_at: Date | null;
    qa_review_posted_at: Date | null;
    operator_comment_posted: boolean;
    merge_blocked_reason: string | null;
    superseded_by_pr_url: string | null;
    skip_reason: string | null;
    superseded_at: Date | null;
    human_handoff_posted_at: Date | null;
    gh_review_state: string | null;
    gh_changes_requested_at: string | null;
    gh_changes_requested_commit: string | null;
    gh_head_sha: string | null;
    gh_review_event_at: string | null;
    last_synced_at: string | null;
    crew_changes_requested_at: string | null;
    repair_status: string | null;
    repair_at: Date | string | null;
    exec_job_status: string | null;
    exec_job_run_at: Date | null;
    exec_job_attempts: number | null;
    exec_job_error: string | null;
    live_crew_name: string | null;
    live_crew_started_at: Date | null;
    live_crew_agents: unknown;
    live_crew_run_id: string | null;
    stage_since: Date | null;
  }>;

  const now = Date.now();
  const taskRows = await listTasksForDecisions(rows.map((r) => r.decision_id));
  const tasksByDecision = new Map<string, Task[]>();
  for (const task of taskRows) {
    const arr = tasksByDecision.get(task.decision_id) ?? [];
    arr.push(task);
    tasksByDecision.set(task.decision_id, arr);
  }
  const cards: SprintCard[] = rows
    .filter((r) => r.column !== null)
    .map((r) => {
      const stageSince = (r.stage_since ?? r.created_at).getTime();
      const ageMin = Math.max(0, (now - stageSince) / 60_000);
      const liveCrew = r.live_crew_name && r.live_crew_started_at && r.live_crew_run_id
        ? {
            crew: r.live_crew_name,
            started_at: r.live_crew_started_at.toISOString(),
            agents: Array.isArray(r.live_crew_agents)
              ? r.live_crew_agents.map(String)
              : [],
            run_id: r.live_crew_run_id,
          }
        : null;
      // An active crew on an "approved" card means the engineer crew has
      // already picked it up — surface it as in_progress so the operator
      // sees the work move out of the queue immediately, not after the
      // engineer_runs row is persisted at the end of the run.
      const decisionColumn: SprintColumn =
        liveCrew && r.column === "approved" ? "in_progress" : (r.column as SprintColumn);
      // Story sits at its least-advanced subtask (only "done" when all
      // subtasks are done). Decisions in pre-execution states keep their
      // decision-derived column; once subtasks exist they drive placement.
      const cardTasks = tasksByDecision.get(r.decision_id) ?? [];
      const closedUnexecuted =
        r.decision_status === "rejected" || r.decision_status === "timed_out";
      const storyColumn: SprintColumn =
        decisionColumn === "awaiting_you" ||
        closedUnexecuted ||
        cardTasks.length === 0 ||
        // A terminal PR state is the card's one source of truth (#228):
        // subtask status must not pull a merged/closed story out of Done.
        r.pr_state === "merged" ||
        r.pr_state === "closed"
          ? decisionColumn
          : storyColumnFromTasks(cardTasks, decisionColumn);
      // One readiness rule for the board, the summary and the card line
      // (review of #602): an open PR that is not ready to merge never sits
      // in Review, whichever way its column was derived.
      const readiness =
        r.pr_state === "open" && r.pr_url !== null
          ? prReadiness({
              column: storyColumn,
              ci_conclusion: r.ci_conclusion,
              review_status: r.explicit_review_status ?? "",
              gh_review_state: r.gh_review_state,
              last_failure_kind: r.last_failure_kind,
              human_handoff_posted_at: r.human_handoff_posted_at ? r.human_handoff_posted_at.toISOString() : null,
              merge_blocked_reason: r.merge_blocked_reason,
            })
          : null;
      const column: SprintColumn =
        storyColumn === "review" &&
        (readiness === "changes_requested" || readiness === "ci_failing" || readiness === "ci_running")
          ? "in_progress"
          : storyColumn;
      const stalled =
        !liveCrew && (
          (column === "awaiting_you" && ageMin > 24 * 60) ||
          (column === "in_progress" && r.ci_conclusion === "failure" && ageMin > 6 * 60) ||
          (column === "approved" && r.expedited && ageMin > 15) ||
          (column === "approved" && ageMin > 6.5 * 60)
        );
      // Tightened only (review of #602): a standing request for changes on
      // GitHub or from the crew keeps the merge button off.
      const can_auto_merge =
        r.column === "review" &&
        column === "review" &&
        r.risk === "low" &&
        r.ci_conclusion === "success" &&
        r.gh_review_state !== "changes_requested" &&
        r.explicit_review_status !== "changes_requested" &&
        r.pr_url !== null &&
        r.pr_number !== null;
      const proposerRole = r.proposer_role ?? "system";
      const review = sprintReviewState({
        decision_status: r.decision_status,
        resolved_reason: r.resolved_reason,
        column: r.column,
        ci_conclusion: r.ci_conclusion,
        ci_checked_at: r.ci_checked_at,
        explicit_review_status: r.explicit_review_status,
        explicit_reviewers: r.explicit_reviewers,
        merge_blocked_reason: r.merge_blocked_reason,
        superseded_by_pr_url: r.superseded_by_pr_url,
        pr_url: r.pr_url,
        pr_number: r.pr_number,
        skip_reason: r.skip_reason,
        superseded_at: r.superseded_at,
        human_handoff_posted_at: r.human_handoff_posted_at,
        iteration_count: r.iteration_count,
        qa_review_posted_at: r.qa_review_posted_at,
        operator_comment_posted: r.operator_comment_posted,
        pr_state: r.pr_state,
        can_auto_merge,
      });
      // The pill follows the same readiness rule: a standing GitHub request
      // for changes is not cleared by the crew's own approval.
      const githubHolds =
        readiness === "changes_requested" &&
        r.gh_review_state === "changes_requested" &&
        review.status !== "changes_requested";
      const shownReview = githubHolds
        ? {
            ...review,
            status: "changes_requested" as const,
            label: "Changes requested on GitHub",
            lastAction: "A reviewer on GitHub asked for changes. The crew's approval does not clear that request.",
          }
        : review;
      return {
        decision_id: r.decision_id,
        project: r.project,
        decision_status: r.decision_status,
        resolved_at: r.resolved_at ? r.resolved_at.toISOString() : null,
        resolved_reason: r.resolved_reason,
        pr_state: r.pr_state,
        column,
        type: r.type,
        risk: r.risk,
        sprint_number: r.sprint_number,
        structured_plan: parseStructuredPlan(r.structured_plan),
        tasks: tasksByDecision.get(r.decision_id) ?? [],
        priority: r.priority,
        expedited: r.expedited,
        requested_by_role: r.requested_by_role,
        summary: r.summary,
        rationale: r.rationale,
        diff_or_plan: r.diff_or_plan,
        proposer_role: r.proposer_role,
        proposer_display_name: r.proposer_display_name,
        avatar_seed: `${proposerRole}@${r.project}`,
        pr_url: r.pr_url,
        pr_number: r.pr_number,
        ci_conclusion: r.ci_conclusion,
        ci_checked_at: r.ci_checked_at,
        sync_error: r.sync_error,
        age_minutes: Math.round(ageMin),
        notification_error: r.column === "awaiting_you" ? r.notification_error : null,
        engineer_dispatch:
          (r.dispatch_status === "dispatched" || r.dispatch_status === "failed") && r.dispatch_at
            ? { status: r.dispatch_status, at: r.dispatch_at }
            : null,
        proposed_at: r.created_at.toISOString(),
        stalled,
        has_security_review: r.has_security_review,
        has_devils_advocate: r.has_devils_advocate,
        can_auto_merge,
        review_status: shownReview.status,
        review_status_label: shownReview.label,
        crew_last_action: shownReview.lastAction,
        reviewers: review.reviewers,
        iteration_count: r.iteration_count,
        last_failure_kind: r.last_failure_kind,
        last_followup_at: r.last_followup_at ? r.last_followup_at.toISOString() : null,
        qa_review_posted_at: r.qa_review_posted_at ? r.qa_review_posted_at.toISOString() : null,
        operator_comment_posted: r.operator_comment_posted,
        merge_blocked_reason: r.merge_blocked_reason,
        human_handoff_posted_at: r.human_handoff_posted_at
          ? r.human_handoff_posted_at.toISOString()
          : null,
        gh_review_state: r.gh_review_state ?? null,
        gh_changes_requested_at: isoOrNull(r.gh_changes_requested_at),
        gh_changes_requested_commit: r.gh_changes_requested_commit ?? null,
        gh_head_sha: r.gh_head_sha ?? null,
        gh_review_event_at: isoOrNull(r.gh_review_event_at),
        last_synced_at: isoOrNull(r.last_synced_at),
        crew_changes_requested_at: isoOrNull(r.crew_changes_requested_at),
        repair:
          (r.repair_status === "approved" || r.repair_status === "executed") && isoOrNull(r.repair_at)
            ? {
                status: r.repair_status === "approved" ? ("queued" as const) : ("ran" as const),
                at: isoOrNull(r.repair_at) as string,
              }
            : null,
        live_crew: liveCrew,
        execution_job: r.exec_job_status
          ? {
              status: r.exec_job_status as "pending" | "running" | "succeeded" | "dead",
              run_at: (r.exec_job_run_at ?? new Date()).toISOString(),
              attempts: Number(r.exec_job_attempts ?? 0),
              last_error: r.exec_job_error,
            }
          : null,
      };
    });

  const tenant = await getCurrentTenant();
  return { projects, cards, viewer_is_founder: tenant.founder };
}

function parseStructuredPlan(raw: unknown): SprintCard["structured_plan"] {
  if (!raw) return null;
  const parsed = StructuredSprintPlanSchema.safeParse(raw);
  return parsed.success ? parsed.data : null;
}

async function listTasksForDecisions(decisionIds: string[]): Promise<Task[]> {
  if (decisionIds.length === 0) return [];
  const s = sql();
  const tid = await getTenantId();
  const rows = (await s`
    SELECT
      id::text,
      decision_id::text,
      project,
      sprint_number,
      category,
      title,
      description,
      acceptance_criteria,
      owner_role,
      owner_agent_id,
      owner_display_name,
      estimated_effort,
      status,
      pr_url,
      pr_number,
      created_at,
      updated_at,
      completed_at,
      payload
    FROM tasks
    WHERE tenant_id = ${tid}
      AND decision_id::text = ANY(${decisionIds})
    ORDER BY created_at ASC
  `) as Array<{
    id: string;
    decision_id: string;
    project: string;
    sprint_number: number | null;
    category: Task["category"];
    title: string;
    description: string;
    acceptance_criteria: string | null;
    owner_role: string;
    owner_agent_id: string | null;
    owner_display_name: string | null;
    estimated_effort: Task["estimated_effort"];
    status: Task["status"];
    pr_url: string | null;
    pr_number: number | null;
    created_at: Date;
    updated_at: Date;
    completed_at: Date | null;
    payload: Record<string, unknown> | null;
  }>;
  return rows.map(rowToTask);
}

export async function listTasksForDecision(decisionId: string): Promise<Task[]> {
  return listTasksForDecisions([decisionId]);
}

export async function listTasksForProject(project: string, sprintNumber?: number): Promise<Task[]> {
  const s = sql();
  const tid = await getTenantId();
  const rows = (await s`
    SELECT
      id::text,
      decision_id::text,
      project,
      sprint_number,
      category,
      title,
      description,
      acceptance_criteria,
      owner_role,
      owner_agent_id,
      owner_display_name,
      estimated_effort,
      status,
      pr_url,
      pr_number,
      created_at,
      updated_at,
      completed_at,
      payload
    FROM tasks
    WHERE tenant_id = ${tid}
      AND project = ${project}
      AND (${sprintNumber ?? null}::int IS NULL OR sprint_number = ${sprintNumber ?? null})
    ORDER BY sprint_number DESC NULLS LAST, created_at ASC
    LIMIT 200
  `) as Parameters<typeof rowToTask>[0][];
  return rows.map(rowToTask);
}

/**
 * A crew member's own work (#335): engineer runs they own, decisions they
 * proposed and open tasks assigned to them. Seats ("engineer@app#1") count
 * as the member. A run with no recorded owner was the project's engineer
 * (older Postgres saves dropped the owner).
 */
export async function listAgentWork(agentId: string): Promise<WorkLine[]> {
  const s = sql();
  const tid = await getTenantId();
  const [runs, proposals, tasks] = await Promise.all([
    s`
      SELECT 'built' AS kind, r.completed_at AS at, r.project, r.decision_id,
             d.payload->>'summary' AS summary, t.title AS task_title,
             COALESCE(t.sprint_number, d.sprint_number) AS sprint_number,
             t.estimated_effort, d.status, r.pr_url, r.payload AS run,
             NULL::float8 AS cost_usd
      FROM engineer_runs r
      LEFT JOIN decisions d ON d.tenant_id = ${tid} AND d.id::text = r.decision_id
      LEFT JOIN tasks t ON t.tenant_id = ${tid} AND t.id::text = r.payload->>'task_id'
      WHERE r.tenant_id = ${tid}
        AND COALESCE(r.payload->>'dry_run', 'false') <> 'true'
        AND regexp_replace(
              COALESCE(r.payload->>'owner_agent_id', 'engineer@' || r.project), '#[0-9]+$', ''
            ) = ${agentId}
      ORDER BY r.completed_at DESC
      LIMIT 12
    `,
    s`
      SELECT 'proposed' AS kind, d.created_at AS at, d.project, d.id::text AS decision_id,
             d.payload->>'summary' AS summary, NULL::text AS task_title, d.sprint_number,
             NULL::text AS estimated_effort, d.status, NULL::text AS pr_url, NULL::jsonb AS run,
             NULL::float8 AS cost_usd
      FROM decisions d
      WHERE d.tenant_id = ${tid}
        AND regexp_replace(d.payload->>'proposer_agent_id', '#[0-9]+$', '') = ${agentId}
      ORDER BY d.created_at DESC
      LIMIT 12
    `,
    s`
      SELECT 'assigned' AS kind, t.updated_at AS at, t.project, t.decision_id::text AS decision_id,
             NULL::text AS summary, t.title AS task_title, t.sprint_number,
             t.estimated_effort, t.status, t.pr_url, NULL::jsonb AS run, NULL::float8 AS cost_usd
      FROM tasks t
      WHERE t.tenant_id = ${tid}
        AND regexp_replace(t.owner_agent_id, '#[0-9]+$', '') = ${agentId}
        AND t.status NOT IN ('done', 'cancelled')
        AND NOT EXISTS (
          SELECT 1 FROM engineer_runs r
          WHERE r.tenant_id = ${tid} AND r.payload->>'task_id' = t.id::text
        )
      ORDER BY t.updated_at DESC
      LIMIT 6
    `,
  ]);
  const rows = [...runs, ...proposals, ...tasks] as Array<Omit<WorkRow, "at"> & { at: Date }>;
  const builtIds = rows.filter((r) => r.kind === "built" && r.decision_id).map((r) => String(r.decision_id));
  const spent = await spendByDecision(tid, builtIds);
  for (const r of rows) {
    if (r.kind === "built" && r.decision_id && spent.has(String(r.decision_id))) {
      r.cost_usd = spent.get(String(r.decision_id)) ?? null;
    }
  }
  return workLines(rows.map((r) => ({ ...r, at: r.at.toISOString() })));
}

export async function listAgentMemory(
  agentId: string,
  includeCold = false,
): Promise<AgentMemory[]> {
  const s = sql();
  const tid = await getTenantId();
  const rows = (await s`
    SELECT
      id::text,
      agent_id,
      sprint_number,
      decision_id::text,
      task_id::text,
      pr_url,
      event,
      summary,
      details,
      created_at,
      tier
    FROM agent_memory
    WHERE tenant_id = ${tid}
      AND agent_id = ${agentId}
      AND (${includeCold}::boolean OR tier = 'hot')
    ORDER BY created_at DESC
    LIMIT 50
  `) as Array<{
    id: string;
    agent_id: string;
    sprint_number: number | null;
    decision_id: string | null;
    task_id: string | null;
    pr_url: string | null;
    event: string;
    summary: string;
    details: string | null;
    created_at: Date;
    tier: "hot" | "cold";
  }>;
  return rows.map((r) => ({
    ...r,
    created_at: r.created_at.toISOString(),
  }));
}

function rowToTask(row: {
  id: string;
  decision_id: string;
  project: string;
  sprint_number: number | null;
  category: Task["category"];
  title: string;
  description: string;
  acceptance_criteria: string | null;
  owner_role: string;
  owner_agent_id: string | null;
  owner_display_name: string | null;
  estimated_effort: Task["estimated_effort"];
  status: Task["status"];
  pr_url: string | null;
  pr_number: number | null;
  created_at: Date;
  updated_at: Date;
  completed_at: Date | null;
  payload: Record<string, unknown> | null;
}): Task {
  return {
    ...row,
    acceptance_criteria: row.acceptance_criteria ?? "",
    created_at: row.created_at.toISOString(),
    updated_at: row.updated_at.toISOString(),
    completed_at: row.completed_at ? row.completed_at.toISOString() : null,
    payload: row.payload ?? {},
  };
}

function sprintWindowBounds(window: SprintWindow): {
  since: Date | null;
  until: Date | null;
} {
  const now = new Date();
  const startOfToday = new Date(now);
  startOfToday.setHours(0, 0, 0, 0);
  const day = startOfToday.getDay();
  const daysSinceMonday = (day + 6) % 7;
  const thisWeek = new Date(startOfToday);
  thisWeek.setDate(startOfToday.getDate() - daysSinceMonday);

  if (window === "this_week") {
    return { since: thisWeek, until: null };
  }
  if (window === "last_week") {
    const lastWeek = new Date(thisWeek);
    lastWeek.setDate(thisWeek.getDate() - 7);
    return { since: lastWeek, until: thisWeek };
  }
  if (window === "last_30d") {
    const since = new Date(now);
    since.setDate(now.getDate() - 30);
    return { since, until: null };
  }
  if (window === "last_90d") {
    const since = new Date(now);
    since.setDate(now.getDate() - 90);
    return { since, until: null };
  }
  return { since: null, until: null };
}

/**
 * A reviewer's chip once the PR is merged or closed. A merge or a close is
 * not a review: only what the reviewer actually did is shown. A reviewer who
 * never acted reads "not run", and one who asked for changes keeps saying so
 * (a closed PR used to flip that to approved, and a merged one marked every
 * reviewer approved, so QA read as passed with no QA ever run).
 */
export function settledReviewer(r: SprintReviewer, prState: "merged" | "closed"): SprintReviewer {
  if (r.status === "approved" || r.status === "changes_requested" || r.status === "blocked") {
    return r;
  }
  const verb = prState === "merged" ? "merged" : "closed";
  return { ...r, status: "not_run", detail: `no review before the PR was ${verb}` };
}

export function sprintReviewState(input: {
  decision_status?: string | null;
  resolved_reason?: string | null;
  column: SprintColumn | null;
  ci_conclusion: string | null;
  ci_checked_at?: string | null;
  explicit_review_status: string | null;
  explicit_reviewers: unknown;
  merge_blocked_reason: string | null;
  superseded_by_pr_url: string | null;
  // #410: the run's own record of whether a PR exists. Undefined = the caller
  // did not say, so the old behaviour holds.
  pr_url?: string | null;
  pr_number?: number | null;
  skip_reason?: string | null;
  superseded_at: Date | null;
  human_handoff_posted_at: Date | null;
  iteration_count: number;
  qa_review_posted_at: Date | null;
  operator_comment_posted: boolean;
  pr_state: string | null;
  can_auto_merge: boolean;
}): {
  status: SprintReviewStatus;
  label: string;
  lastAction: string;
  reviewers: SprintReviewer[];
} {
  // #260: a proposal that was never approved has no PR and no review; its
  // Decision's own resolution is the whole story.
  if (input.decision_status === "rejected" || input.decision_status === "timed_out") {
    const rejected = input.decision_status === "rejected";
    const reason = input.resolved_reason?.trim();
    // #389: the system closes a proposal the repo no longer supports; that is
    // not an expiry, and its reason is the whole story.
    const withdrawn = !rejected && /^withdrawn by the system/i.test(reason ?? "");
    return {
      status: rejected ? "rejected" : "timed_out",
      label: rejected ? "Rejected" : withdrawn ? "Withdrawn" : "Expired",
      lastAction: rejected
        ? `Rejected by the owner${reason ? `: ${reason}` : "."}`
        : withdrawn
          ? `${reason}`
          : `Expired before anyone approved it${reason ? ` (${reason})` : "."}`,
      reviewers: [],
    };
  }

  // Terminal PR states win over the stored review status (#228): the
  // payload's review_status is written at review time and is not updated
  // when the PR later merges or closes, so letting it take precedence
  // showed an open-PR label next to "PR #N MERGED" on the same card.
  // pr_state is the synced source of truth — when it is terminal, the
  // merged/closed branches below derive the one label the card shows.
  const explicit =
    input.pr_state === "merged" || input.pr_state === "closed"
      ? null
      : explicitSprintReviewState({
          rawStatus: input.explicit_review_status,
          rawReviewers: input.explicit_reviewers,
          mergeBlockedReason: input.merge_blocked_reason,
          humanHandoffPostedAt: input.human_handoff_posted_at,
        });
  if (explicit) return explicit;

  // #410: "PR opened" must be backed by a PR. A run that exists with no PR url
  // or number and no CI result is a run that opened nothing (a guardrail
  // blocked it, or preflight failed), and the card says so.
  const noPr =
    input.pr_url === null &&
    input.pr_number === null &&
    input.ci_conclusion === null &&
    input.pr_state === null &&
    (input.column === "in_progress" || input.column === "review");
  const noPrReason = input.skip_reason?.trim() || null;
  const creatorStatus =
    input.column === "approved" || input.column === "backlog" || input.column === "awaiting_you"
      ? "waiting"
      : noPr
        ? "blocked"
        : "approved";
  const reviewers: SprintReviewer[] = [
    {
      role: "engineer",
      label: "Creator",
      status: creatorStatus,
      detail:
        creatorStatus === "approved"
          ? "PR opened"
          : creatorStatus === "blocked"
            ? "no PR was opened"
            : "waiting for pickup",
    },
    {
      role: "ttl",
      label: "TTL",
      status: input.operator_comment_posted ? "approved" : input.column === "review" ? "reviewing" : "waiting",
      detail: input.operator_comment_posted ? "briefed PR" : "will review PR shape",
    },
    {
      role: "qa_engineer",
      label: "QA",
      // #318: "none" means the repo has no CI workflows — there is no CI
      // signal to wait for, so QA is not_run rather than waiting forever.
      // A null conclusion on an open PR whose CI was already checked is
      // its own explicit state ("no checks reported yet"): the repo has
      // workflows, but this PR has produced no checks. Only an unchecked
      // or actually-pending PR reads "waiting on CI".
      status: input.qa_review_posted_at
        ? "approved"
        : input.ci_conclusion === "failure"
          ? "changes_requested"
          : input.ci_conclusion === "success"
            ? "reviewing"
            : input.ci_conclusion === "none"
              ? "not_run"
              : "waiting",
      detail: input.qa_review_posted_at
        ? "QA comment posted"
        : input.ci_conclusion === "failure"
          ? "CI needs a fix"
          : input.ci_conclusion === "success"
            ? "reviewing green PR"
            : input.ci_conclusion === "none"
              ? "no CI configured"
              : input.pr_state === "open" && input.ci_checked_at
                ? "no checks reported yet"
                : "waiting on CI",
    },
  ];

  // A merged or closed PR shows the verdicts the crew review actually
  // stored when there are any, so a TTL's "changes requested" survives the
  // merge; the derived chips above are the fallback.
  const stored = storedReviewers(input.explicit_reviewers);
  const settled = stored.length > 0 ? stored : reviewers;

  if (input.pr_state === "merged") {
    return {
      status: "merged",
      label: "Merged",
      lastAction: "The PR has shipped.",
      reviewers: settled.map((r) => settledReviewer(r, "merged")),
    };
  }

  if (input.pr_state === "closed") {
    const superseded =
      input.superseded_at !== null ||
      input.superseded_by_pr_url !== null ||
      input.iteration_count > 0;
    return {
      status: superseded ? "superseded" : "closed",
      label: superseded ? "Superseded" : "Closed",
      lastAction: superseded
        ? `This PR was closed after a replacement path was queued${input.superseded_by_pr_url ? `: ${input.superseded_by_pr_url}` : "."}`
        : "This PR was closed without merging.",
      reviewers: settled.map((r) => settledReviewer(r, "closed")),
    };
  }

  if (noPr) {
    return {
      status: "needs_operator",
      label: "No PR opened",
      lastAction: noPrReason
        ? `The engineer run stopped and opened no PR: ${noPrReason}. Use the diagnostic in the run's skip reason above \u2014 it names the claim, path, or step to fix \u2014 or re-plan the task.`
        : "The engineer run finished without opening a PR. Check Crew Jobs for the reason, then re-plan.",
      reviewers,
    };
  }

  if (input.iteration_count > 0 && input.ci_conclusion === "failure") {
    return {
      status: "fix_queued",
      label: "Fix queued",
      lastAction: `PR follow-up queued ${input.iteration_count} fix attempt${input.iteration_count === 1 ? "" : "s"}.`,
      reviewers,
    };
  }

  if (input.ci_conclusion === "failure") {
    return {
      status: "changes_requested",
      label: "Changes requested",
      lastAction: "CI is red; the crew needs to open or queue a correction.",
      reviewers,
    };
  }

  if (input.ci_conclusion === "pending") {
    return {
      status: "ci_running",
      label: "CI running",
      lastAction: "Checks are still running before peer review finishes.",
      reviewers,
    };
  }

  if (input.can_auto_merge && input.qa_review_posted_at) {
    return {
      status: "crew_approved",
      label: "Crew approved",
      lastAction: "Creator and reviewers are satisfied; merge is available.",
      reviewers,
    };
  }

  if (input.column === "review" && input.ci_conclusion === "success") {
    return {
      status: "crew_reviewing",
      label: "Crew reviewing",
      lastAction: "CI is green; reviewers are doing the final pass.",
      reviewers,
    };
  }

  if (input.column === "review") {
    return {
      status: "needs_operator",
      label: "Needs operator",
      lastAction: "PR is open, but the crew does not have enough signal to merge.",
      reviewers,
    };
  }

  // #227: "Not in review" for both columns read as "my approval didn't work".
  // Say which side of the owner's approval the card is on.
  if (input.column === "awaiting_you") {
    return {
      status: "not_started",
      label: "Awaiting your approval",
      lastAction: "Waiting for you to approve or reject this proposal.",
      reviewers,
    };
  }
  if (input.column === "approved") {
    return {
      status: "not_started",
      label: "Approved · queued",
      lastAction: "Approved; the engineer run is queued.",
      reviewers,
    };
  }
  return {
    status: "not_started",
    label: "Not in review",
    lastAction: "Waiting for the PR to reach crew review.",
    reviewers,
  };
}

/** The reviewer verdicts the crew review stored on the engineer run. */
function storedReviewers(rawReviewers: unknown): SprintReviewer[] {
  if (!Array.isArray(rawReviewers)) return [];
  return rawReviewers
    .map((r): SprintReviewer | null => {
      if (!r || typeof r !== "object") return null;
      const item = r as Record<string, unknown>;
      const role = String(item.role ?? "reviewer");
      const status = String(item.status ?? "assigned");
      return {
        role,
        label: String(item.display_name ?? role),
        status: mapReviewerStatus(status),
        detail: String(item.summary ?? mapReviewerDetail(status)),
      };
    })
    .filter((r): r is SprintReviewer => r !== null);
}

function explicitSprintReviewState(input: {
  rawStatus: string | null;
  rawReviewers: unknown;
  mergeBlockedReason: string | null;
  humanHandoffPostedAt: Date | null;
}): {
  status: SprintReviewStatus;
  label: string;
  lastAction: string;
  reviewers: SprintReviewer[];
} | null {
  const { rawStatus, rawReviewers, mergeBlockedReason, humanHandoffPostedAt } = input;
  if (!rawStatus || rawStatus === "not_started") return null;

  const reviewers = storedReviewers(rawReviewers);
  const status = mapReviewStatus(rawStatus);
  return {
    status,
    label: mapReviewLabel(status, rawStatus),
    lastAction: mapReviewLastAction(status, mergeBlockedReason, humanHandoffPostedAt),
    reviewers,
  };
}

function mapReviewerStatus(raw: string): SprintReviewer["status"] {
  switch (raw) {
    case "approved":
      return "approved";
    case "changes_requested":
      return "changes_requested";
    case "commented":
      return "reviewing";
    default:
      return "waiting";
  }
}

function mapReviewerDetail(raw: string): string {
  switch (raw) {
    case "approved":
      return "approved";
    case "changes_requested":
      return "requested changes";
    case "commented":
      return "commented";
    default:
      return "assigned";
  }
}

function mapReviewStatus(raw: string): SprintReviewStatus {
  switch (raw) {
    case "assigned":
    case "reviewing":
    case "creator_responded":
      return "crew_reviewing";
    case "changes_requested":
      return "changes_requested";
    case "crew_approved":
    case "merge_attempted":
      return "crew_approved";
    case "merge_blocked":
      return "needs_operator";
    case "merged":
      return "merged";
    case "superseded":
      return "superseded";
    case "closed":
      return "closed";
    default:
      return "not_started";
  }
}

function mapReviewLabel(status: SprintReviewStatus, raw: string): string {
  if (raw === "assigned") return "Review assigned";
  if (raw === "creator_responded") return "Creator responded";
  if (raw === "merge_attempted") return "Merge attempted";
  switch (status) {
    case "crew_reviewing":
      return "Crew reviewing";
    case "changes_requested":
      return "Changes requested";
    case "crew_approved":
      return "Crew approved";
    case "needs_operator":
      return "Ready for you";
    case "merged":
      return "Merged";
    case "superseded":
      return "Superseded";
    case "closed":
      return "Closed";
    default:
      return "Not in review";
  }
}

function mapReviewLastAction(
  status: SprintReviewStatus,
  mergeBlockedReason?: string | null,
  humanHandoffPostedAt?: Date | null,
): string {
  switch (status) {
    case "crew_reviewing":
      return "Internal reviewers are assigned and posting structured comments.";
    case "changes_requested":
      return "At least one crew reviewer requested changes.";
    case "crew_approved":
      return "Crew reviewers approved this PR.";
    case "needs_operator":
      return humanHandoffPostedAt
        ? `Crew approval is complete; branch protection needs the operator. ${mergeBlockedReason ?? ""}`.trim()
        : "Crew approval is complete; branch protection needs the operator.";
    case "merged":
      return "The PR has shipped.";
    case "superseded":
      return "The original PR was closed after a replacement PR took over.";
    case "closed":
      return "The PR was closed without merging.";
    default:
      return "Waiting for the PR to reach crew review.";
  }
}

// ---------- Open PRs (the "Open PRs" counter, listed) ----------

export type OpenPr = {
  project: string;
  prUrl: string;
  prNumber: number | null;
  title: string | null;
  branch: string | null;
  openedAt: string | null;
  reviewStatus: string | null;
  ci: string | null;
  blockedReason: string | null;
  /** #169: why this reference isn't a PR on the project's repo, or null. */
  unverifiedReason: string | null;
  /**
   * PR 5 task 1: the sync's recorded error for this row (e.g. a pr_url
   * naming another repo), or null when the last sync succeeded. Shown on
   * the card so a stale state never looks current.
   */
  syncError: string | null;
  /** PR 5 task 1: when the PR sync last confirmed this row against GitHub. */
  lastSyncedAt: string | null;
  /**
   * PR 5 task 1: whether a sync has ever confirmed this row exists on
   * GitHub. Unconfirmed rows render explicitly unverified and are
   * excluded from the open-PR count. Dossiers use the reconciliation
   * pass’s GitHub state and timestamp, never local creation status.
   */
  syncConfirmed: boolean;
  /** PR 5 task 1: last sync is older than PR_SYNC_FRESHNESS_BOUND. */
  syncStale: boolean;
  /**
   * PR 5 task 1: GitHub's own review state ("approved" |
   * "changes_requested" | "commented"), or null when no decisive review
   * exists / sync hasn't read it. Distinct from reviewStatus, which is
   * the crew's local review workflow state. "No review yet" may only be
   * rendered when syncConfirmed is true.
   */
  githubReview: string | null;
  /** PR 5 task 1: GitHub's check conclusion for the PR head, or null. */
  githubChecks: string | null;
  /**
   * #534: what opened the PR. A dossier PR is opened by the dossier flow
   * and merges only on the owner's own decision — never through the crew
   * review policy that governs implementation PRs.
   */
  kind: "implementation" | "dossier";
  /**
   * #534: for a dossier PR, the state of the owner's dossier_merge
   * decision — the approval fact Minions owns (GitHub owns the PR's
   * open/merged state). Null for implementation PRs, and for a dossier
   * PR whose ask is no longer live.
   */
  approvalState: "waiting" | "approved" | "declined" | null;
  /** #534: the dossier_merge decision the owner answers, if one is linked. */
  decisionId: string | null;
  /** Matching reviewed/synced head and fresh recorded CI, not merge authority. */
  freshReviewEvidence: boolean;
};

type OpenPrRow = {
  project: string;
  pr_url: string;
  completed_at: Date | null;
  payload: Record<string, unknown> | null;
  decision_summary: string | null;
  project_repo: string | null;
  kind: string;
  decision_id: string | null;
  decision_status: string | null;
  dossier_blocked: string | null;
  /** PR 5 task 1: dossier rows carry GitHub's reconciled state here. */
  gh_pr_state?: string | null;
  pr_state?: string | null;
  candidate?: boolean;
};

/**
 * The named freshness bound for PR sync (One Source of Truth PR 5
 * task 1): the sync sweeps run at least hourly, so a record whose last
 * successful sync is older than this is stale — shown as stale, never
 * silently presented as current. Inside the bound a truthful stale
 * state is acceptable; past it, exact equality with GitHub is
 * required. Python mirror: `PR_SYNC_FRESHNESS_BOUND` in
 * src/minions/sync.py.
 */
export const PR_SYNC_FRESHNESS_MS = 3 * 3_600_000;

/**
 * The tenant's open-PR rows with each project's manifest repo (#169), the
 * one source for both the Open PRs list and the headline counter.
 *
 * "Open" is GitHub's lifecycle fact, projected by two syncs (#534): the
 * PR sync keeps `pr_state` on engineer runs, and the dossier sync keeps
 * `status` on dossier drafts. The dossier PR is opened by the dossier
 * flow itself, so it has no engineer run — reading engineer runs alone
 * defined it out of the set and HQ reported zero open PRs while it sat
 * open on GitHub awaiting the owner. A draft at `pr_open` is a pending
 * reference until GitHub confirms it open. The linked dossier_merge
 * decision is a separate approval fact.
 */
async function openPrRows(
  s: (strings: TemplateStringsArray, ...values: unknown[]) => Promise<unknown>,
  tid: string,
): Promise<OpenPrRow[]> {
  const observations = (await s`
    SELECT er.project, er.pr_url, er.completed_at, er.payload,
           d.payload->>'summary' AS decision_summary,
           tp.repo AS project_repo,
           'implementation' AS kind,
           NULL::text AS decision_id,
           NULL::text AS decision_status,
           NULL::text AS dossier_blocked,
           er.pr_state, NULL::text AS gh_pr_state, (er.pr_state = 'open') AS candidate
    FROM engineer_runs er
    LEFT JOIN decisions d ON d.id::text = er.decision_id::text AND d.tenant_id = ${tid}
    LEFT JOIN LATERAL (
      SELECT CASE WHEN COUNT(DISTINCT lower(NULLIF(t.manifest_json->'source'->>'repo', ''))) = 1
                  THEN MIN(NULLIF(t.manifest_json->'source'->>'repo', '')) END AS repo
      FROM tenant_projects t
      WHERE t.tenant_id = ${tid}
        AND COALESCE(t.manifest_json->>'name', t.project) = er.project
    ) tp ON TRUE
    WHERE er.tenant_id = ${tid} AND er.pr_url IS NOT NULL
      AND (er.pr_state = 'open' OR er.payload->>'last_synced_at' IS NOT NULL)
    UNION ALL
    SELECT dd.project, dd.pr_url,
           COALESCE(dec.created_at, dd.generated_at) AS completed_at,
           jsonb_build_object(
             'last_synced_at', dd.payload->>'last_synced_at',
             'pr_title', dd.payload->>'pr_title'
           ) AS payload,
           NULL::text AS decision_summary,
           tp.repo AS project_repo,
           'dossier' AS kind,
           dec.id::text AS decision_id,
           dec.status AS decision_status,
           dec.payload->>'dossier_merge_blocked' AS dossier_blocked,
           NULL::text AS pr_state, dd.payload->>'gh_pr_state' AS gh_pr_state,
           (dd.status = 'pr_open') AS candidate
    FROM dossier_drafts dd
    LEFT JOIN LATERAL (
      SELECT d.id, d.status, d.created_at, d.payload
      FROM decisions d
      WHERE d.tenant_id = ${tid}
        AND d.project = dd.project
        AND d.type = 'dossier_merge'
        AND d.payload->>'dossier_draft_id' = dd.id::text
      ORDER BY d.created_at DESC
      LIMIT 1
    ) dec ON TRUE
    LEFT JOIN LATERAL (
      SELECT CASE WHEN COUNT(DISTINCT lower(NULLIF(t.manifest_json->'source'->>'repo', ''))) = 1
                  THEN MIN(NULLIF(t.manifest_json->'source'->>'repo', '')) END AS repo
      FROM tenant_projects t
      WHERE t.tenant_id = ${tid}
        AND COALESCE(t.manifest_json->>'name', t.project) = dd.project
    ) tp ON TRUE
    WHERE dd.tenant_id = ${tid} AND dd.pr_url IS NOT NULL
      AND (dd.status = 'pr_open' OR dd.payload->>'gh_pr_state' IS NOT NULL)
      AND COALESCE(dd.payload->>'crew_version', 'discoverer/v1') <> 'onboarding-qa/v1'
      -- Non-open observations are needed to suppress stale duplicate rows.
    ORDER BY completed_at DESC NULLS LAST
  `) as OpenPrRow[];
  const time = (r: OpenPrRow) => {
    const t = r.completed_at ? new Date(r.completed_at).getTime() : NaN;
    return Number.isNaN(t) ? 0 : t;
  };
  // One GitHub PR is one count even across retry/dossier records and URL
  // aliases. Only a verified, timestamped observation may supersede an
  // older observation. On a contradictory equal-time observation, prefer
  // the non-open state conservatively. Unknown rows never erase proof.
  const latest = new Map<string, OpenPrRow>();
  const unresolved: OpenPrRow[] = [];
  for (const r of observations) {
    const key = prIdentity(r);
    const stamp = syncTime(r);
    if (!key || stamp === null || !prVerificationOf(r).verified || !observedState(r)) {
      if (r.candidate !== false) unresolved.push(r);
      continue;
    }
    const prior = latest.get(key);
    const priorStamp = prior ? syncTime(prior) : null;
    if (!prior || priorStamp === null || stamp > priorStamp ||
      (stamp === priorStamp && observedState(prior) === "open" && observedState(r) !== "open")) {
      latest.set(key, r);
    }
  }
  const selected = [...latest.values()].filter((r) => observedState(r) === "open");
  const seen = new Set(latest.keys());
  for (const r of unresolved) {
    const key = prIdentity(r);
    // Keep invalid references visible for diagnosis, but don't duplicate a
    // confirmed PR or another pending reference to the same valid identity.
    if (key && prVerificationOf(r).verified) {
      if (seen.has(key)) continue;
      seen.add(key);
    }
    selected.push(r);
  }
  return selected.sort((a, b) => time(b) - time(a));
}

function prIdentity(r: OpenPrRow): string | null {
  return canonicalPrKey(r.pr_url);
}

function syncTime(r: OpenPrRow): number | null {
  const stamp = r.payload?.last_synced_at;
  if (typeof stamp !== "string" || !stamp) return null;
  const time = new Date(stamp).getTime();
  return Number.isFinite(time) && time <= Date.now() ? time : null;
}

function observedState(r: OpenPrRow): string | null {
  const state = r.kind === "dossier" ? r.gh_pr_state : r.pr_state;
  // Owner merge/decline can settle the local draft before the old GitHub
  // open stamp is refreshed. That stamp no longer proves a live dossier
  // PR. Do not invent a terminal GitHub observation either: only an
  // independently confirmed terminal state may supersede another row.
  if (r.kind === "dossier" && r.candidate === false && state === "open") return null;
  return state && ["open", "merged", "closed", "nonexistent", "abandoned"].includes(state) ? state : null;
}

function confirmedOpen(r: OpenPrRow): boolean {
  return prIdentity(r) !== null && prVerificationOf(r).verified &&
    syncTime(r) !== null && observedState(r) === "open";
}

function prVerificationOf(r: OpenPrRow): PrVerification {
  const flag = r.payload?.["pr_url_unverified"];
  const check = verifyPrUrl(r.pr_url, r.project_repo, typeof flag === "string" ? flag : null);
  if (!check.verified) return check;
  if (!prIdentity(r)) return { verified: false, reason: "is not a valid GitHub PR URL" };
  if (!r.project_repo) return { verified: false, reason: "has no verified project repository" };
  return check;
}

/**
 * The same rows the headline's open_prs counts, newest first. Unverified
 * references (#169) are listed, marked, and left out of the count.
 */
export async function listOpenPrs(): Promise<OpenPr[]> {
  const s = sql();
  const tid = await getTenantId();
  const rows = await openPrRows(s, tid);
  const now = Date.now();
  return rows.map((r) => {
    const p = r.payload ?? {};
    const str = (k: string) => (typeof p[k] === "string" && p[k] ? (p[k] as string) : null);
    const m = /\/pull\/(\d+)/.exec(r.pr_url);
    const check = prVerificationOf(r);
    // PR 5 task 1: sync evidence. The decision record's summary is the
    // decision's own fact — the sync demoted the stored copy to a cache,
    // and it is never a PR title (see below).
    const lastSyncedAt = syncTime(r) !== null ? str("last_synced_at") : null;
    const syncConfirmed = confirmedOpen(r);
    const syncStale =
      !syncConfirmed ||
      (lastSyncedAt !== null && now - new Date(lastSyncedAt).getTime() > PR_SYNC_FRESHNESS_MS);
    // The sync may retain earlier GitHub check/review enrichment when a
    // refresh fails. Require the crew's own fresh CI stamp as well as the
    // matching reviewed/synced SHA and recorded green conclusions. This is
    // only review evidence, not proof that every merge gate still passes.
    const reviewedHead = str("reviewed_head_sha");
    const observedHead = str("gh_head_sha");
    const ciAt = Date.parse(str("ci_last_checked_at") ?? "");
    const freshReviewEvidence = r.kind === "implementation" &&
      syncConfirmed && !syncStale && check.verified && str("sync_error") === null &&
      str("review_status") === "crew_approved" &&
      reviewedHead !== null && observedHead === reviewedHead &&
      /^[a-f0-9]{40}$/i.test(reviewedHead) &&
      str("ci_conclusion") === "success" && str("gh_check_conclusion") === "success" &&
      ["approved", "commented"].includes(str("gh_review_state") ?? "") &&
      Number.isFinite(ciAt) && ciAt <= now && now - ciAt <= PR_SYNC_FRESHNESS_MS;
    return {
      project: r.project,
      prUrl: r.pr_url,
      prNumber: m ? Number(m[1]) : null,
      // The PR's own title, kept on the run record by pr_sync — and the
      // ONLY title source (PR 5 task 1). The decision-summary fallback
      // is removed: it titled PRs with a different fact (the proposal's
      // summary) whenever sync hadn't run, which is how phantom rows
      // acquired plausible titles. A null title renders "Not synced
      // yet" — honest absence instead of a substituted fact.
      title: str("pr_title"),
      branch: str("branch_name"),
      openedAt: r.completed_at ? new Date(r.completed_at).toISOString() : null,
      reviewStatus: str("review_status"),
      ci: str("ci_conclusion"),
      syncError: str("sync_error"),
      lastSyncedAt,
      syncConfirmed,
      syncStale,
      freshReviewEvidence,
      githubReview: str("gh_review_state"),
      githubChecks: str("gh_check_conclusion"),
      blockedReason: str("merge_blocked_reason") ?? str("merge_gate_reason") ?? r.dossier_blocked,
      unverifiedReason: check.verified ? null : check.reason,
      kind: r.kind === "dossier" ? "dossier" : "implementation",
      approvalState:
        r.kind === "dossier" && r.decision_status === "pending"
          ? "waiting"
          : r.kind === "dossier" && r.decision_status === "approved"
            ? "approved"
            : r.kind === "dossier" && r.decision_status === "rejected"
              ? "declined"
              : null,
      decisionId: r.kind === "dossier" ? r.decision_id : null,
    };
  });
}

/** One read-side projection on the canonical PR list. A merge request is
 * a question, not an open-PR fact, and even fresh approval/check evidence is
 * not a guarantee GitHub will accept a merge. Count recorded crew approval
 * separately so the same open PR cards and the Home summary reconcile. */
export function isRecordedCrewApproved(pr: OpenPr): boolean {
  return pr.syncConfirmed && pr.unverifiedReason === null &&
    pr.kind === "implementation" && pr.reviewStatus === "crew_approved";
}

export function openPrSummary(prs: readonly OpenPr[]) {
  const confirmed = prs.filter((pr) => pr.syncConfirmed && pr.unverifiedReason === null);
  const approved = confirmed.filter(isRecordedCrewApproved);
  return {
    confirmedOpen: confirmed.length,
    unconfirmed: prs.length - confirmed.length,
    crewApproved: approved.length,
    freshEvidence: approved.filter((pr) => pr.freshReviewEvidence).length,
  };
}

export function openPrApprovalLine(prs: readonly OpenPr[]): string {
  const { crewApproved, freshEvidence } = openPrSummary(prs);
  return `${crewApproved} crew-approved PR${crewApproved === 1 ? "" : "s"} (recorded) · ${freshEvidence} with a matching reviewed head and recent recorded green checks`;
}

// ---------- Headline counters ----------

export async function headlineCounters(prs?: readonly OpenPr[]): Promise<HeadlineCounters> {
  const s = sql();
  const tid = await getTenantId();
  // Identical confirmed-open predicate and identity collapse as the list.
  const openPrs = openPrSummary(prs ?? await listOpenPrs()).confirmedOpen;
  const rows = (await s`
    SELECT
      ${openPrs}::int AS open_prs,
      (SELECT COUNT(*)::int FROM decisions WHERE tenant_id = ${tid} AND status = 'pending'
        AND COALESCE(payload->>'summary', '') NOT LIKE '%[DRY RUN]%'
      ) AS pending_approvals,
      (SELECT COUNT(DISTINCT project || ':' || role)::int FROM activity_log
        WHERE tenant_id = ${tid} AND ts > NOW() - INTERVAL '5 minutes' AND role IS NOT NULL
      ) AS agents_active_5min,
      (SELECT COUNT(*)::int FROM decisions
        WHERE tenant_id = ${tid}
          AND status = 'approved'
          AND payload->>'proposer_role' = 'pr_followup'
      ) AS queued_fixes,
      -- #801: the PR sync's observations, read in this same statement and
      -- reduced by the shared merge read model (pr-verification.ts) that
      -- "Done without you" also reads. No cast here: a malformed time is an
      -- untrustworthy observation, never a failed page.
      (SELECT COALESCE(json_agg(json_build_object(
          'pr_url', er.pr_url, 'pr_state', er.pr_state,
          'merged_at', er.payload->>'merged_at',
          'last_synced_at', er.payload->>'last_synced_at',
          'flag', er.payload->>'pr_url_unverified',
          'project_repo', tp.repo)), '[]'::json)
        FROM engineer_runs er
        LEFT JOIN LATERAL (
          SELECT CASE WHEN COUNT(DISTINCT lower(NULLIF(t.manifest_json->'source'->>'repo', ''))) = 1
                      THEN MIN(NULLIF(t.manifest_json->'source'->>'repo', '')) END AS repo
          FROM tenant_projects t
          WHERE t.tenant_id = ${tid}
            AND COALESCE(t.manifest_json->>'name', t.project) = er.project
        ) tp ON TRUE
        WHERE er.tenant_id = ${tid} AND er.pr_url IS NOT NULL
      ) AS merge_observations
  `) as Array<HeadlineCounters & { merge_observations?: MergeObservation[] | null }>;
  const head = rows[0];
  // One per GitHub PR across URL aliases, the latest trustworthy
  // observation, no future or malformed time, and no window here: the
  // digest asks for its own period.
  const merged_at = mergeTimes(reconcileMerges(head?.merge_observations ?? []));
  return {
    open_prs: head?.open_prs ?? 0,
    pending_approvals: head?.pending_approvals ?? 0,
    agents_active_5min: head?.agents_active_5min ?? 0,
    queued_fixes: head?.queued_fixes ?? 0,
    merged_at,
  };
}

// ---------- Agile cadence ----------

export async function listAgilePanel(project?: string): Promise<AgilePanel> {
  const s = sql();
  const tid = await getTenantId();
  const projectRows = (await s`
    SELECT DISTINCT project FROM (
      SELECT project FROM decisions WHERE tenant_id = ${tid}
      UNION ALL
      SELECT project FROM activity_log WHERE tenant_id = ${tid}
      UNION ALL
      SELECT project FROM cost_log WHERE tenant_id = ${tid} -- presence, not spend (see lib/runs.ts)
    ) all_projects
    WHERE project IS NOT NULL
      AND project NOT IN ('p', '')
    ORDER BY project
  `) as Array<{ project: string }>;
  const projects = projectRows.map((r) => r.project);

  const hasAgile = (await s`
    SELECT to_regclass('public.agile_rituals') IS NOT NULL AS ok
  `) as Array<{ ok: boolean }>;
  if (!hasAgile[0]?.ok) {
    return { projects, artifacts: [], pm_answers: [] };
  }

  const artifactRows = (await s`
    SELECT payload
    FROM agile_rituals
    WHERE tenant_id = ${tid}
      AND (${project ?? null}::text IS NULL OR project = ${project ?? null})
    ORDER BY created_at DESC
    LIMIT 24
  `) as Array<{ payload: Record<string, unknown> }>;

  const artifacts: AgileArtifact[] = artifactRows.map(({ payload }) => ({
    id: String(payload.id ?? ""),
    project: String(payload.project ?? ""),
    ritual: String(payload.ritual ?? "scrum") as AgileArtifact["ritual"],
    summary: String(payload.summary ?? ""),
    blockers: Array.isArray(payload.blockers) ? payload.blockers.map(String) : [],
    next_actions: Array.isArray(payload.next_actions)
      ? payload.next_actions.map(String)
      : [],
    related_pr_urls: Array.isArray(payload.related_pr_urls)
      ? payload.related_pr_urls.map(String)
      : [],
    created_at: String(payload.created_at ?? new Date().toISOString()),
  }));

  const hasPm = (await s`
    SELECT to_regclass('public.pm_answers') IS NOT NULL AS ok
  `) as Array<{ ok: boolean }>;
  if (!hasPm[0]?.ok) {
    return { projects, artifacts, pm_answers: [] };
  }

  const answerRows = (await s`
    SELECT payload
    FROM pm_answers
    WHERE tenant_id = ${tid}
      AND (${project ?? null}::text IS NULL OR project = ${project ?? null})
    ORDER BY created_at DESC
    LIMIT 12
  `) as Array<{ payload: Record<string, unknown> }>;

  return {
    projects,
    artifacts,
    pm_answers: answerRows.map(({ payload }) => ({
      id: String(payload.id ?? ""),
      project: String(payload.project ?? ""),
      question: String(payload.question ?? ""),
      answer: String(payload.answer ?? ""),
      citations: Array.isArray(payload.citations) ? payload.citations.map(String) : [],
      escalated_to:
        typeof payload.escalated_to === "string" ? payload.escalated_to : null,
      created_at: String(payload.created_at ?? new Date().toISOString()),
    })),
  };
}

// ---------- Crew transcripts ----------

import type { CrewTranscriptMessage } from "./schemas";

function _mapTranscriptRow(payload: Record<string, unknown>): CrewTranscriptMessage {
  return {
    id: String(payload.id ?? ""),
    run_id: String(payload.run_id ?? ""),
    project: String(payload.project ?? ""),
    crew: String(payload.crew ?? ""),
    agent_role: String(payload.agent_role ?? ""),
    agent_display_name:
      payload.agent_display_name == null
        ? null
        : String(payload.agent_display_name),
    sequence:
      typeof payload.sequence === "number"
        ? payload.sequence
        : Number(payload.sequence ?? 0),
    role_in_conversation:
      (String(payload.role_in_conversation ?? "other") as
        | "pitch"
        | "rebuttal"
        | "synthesis"
        | "review"
        | "task_output"
        | "other"),
    content: String(payload.content ?? ""),
    created_at: String(payload.created_at ?? new Date().toISOString()),
  };
}

export async function listTranscriptByRun(
  runId: string,
): Promise<CrewTranscriptMessage[]> {
  const s = sql();
  const tid = await getTenantId();
  const hasTable = (await s`
    SELECT to_regclass('public.crew_transcripts') IS NOT NULL AS ok
  `) as Array<{ ok: boolean }>;
  if (!hasTable[0]?.ok) return [];
  const rows = (await s`
    SELECT payload FROM crew_transcripts
    WHERE tenant_id = ${tid}
      AND run_id = ${runId}
    ORDER BY sequence ASC
  `) as Array<{ payload: Record<string, unknown> }>;
  return rows.map(({ payload }) => _mapTranscriptRow(payload));
}

export async function listTranscriptsForProject(
  project: string,
  limit = 50,
): Promise<CrewTranscriptMessage[]> {
  const s = sql();
  const tid = await getTenantId();
  const hasTable = (await s`
    SELECT to_regclass('public.crew_transcripts') IS NOT NULL AS ok
  `) as Array<{ ok: boolean }>;
  if (!hasTable[0]?.ok) return [];
  const rows = (await s`
    SELECT payload FROM crew_transcripts
    WHERE tenant_id = ${tid}
      AND project = ${project}
    ORDER BY created_at DESC
    LIMIT ${Math.min(Math.max(limit, 1), 200)}
  `) as Array<{ payload: Record<string, unknown> }>;
  return rows.map(({ payload }) => _mapTranscriptRow(payload));
}

// ---------- Meeting room (living-org-spaces Surface A) ----------

import type { MeetingDetail, MeetingSummary, MeetingTurn, Seat } from "./schemas";
import { humanize } from "./meetings/format";
import {
  FALLBACK_SEAT_POSITIONS,
  ritualFor,
  type SeatPosition,
} from "./meetings/rituals";

/**
 * Default look-back window for "what meetings happened recently?"
 *
 * Set to 48h per operator request 2026-05-27 — keep meetings on the page
 * for two days, then archive (drop from the default list). To see older
 * runs explicitly the caller can pass a longer windowMinutes.
 */
const MEETINGS_WINDOW_MINUTES_DEFAULT = 48 * 60;

/**
 * Window inside which the most recent turn is treated as "speaking now" for
 * the round-table halo indicator. Matches the Python-side
 * RUNNING_WINDOW_SECONDS / 60 in activity.py so the front-end speaker pulse
 * and back-end "live crew" detection don't disagree.
 */
const SPEAKING_NOW_WINDOW_MS = 10 * 60 * 1000;

/**
 * Aggregate a list of crew_transcript payloads (one per turn) into the
 * round-table view: seats, latest turn, status, etc. Pure helper — does no IO.
 */
function _aggregateMeeting(args: {
  run_id: string;
  crew: string;
  project: string | null;
  decision_id: string | null;
  started_at: string;
  last_event_at: string;
  status: MeetingSummary["status"];
  turns: MeetingTurn[];
}): MeetingSummary {
  const ritual = ritualFor(args.crew);
  // Track each role's most recent turn so we can populate the chat-bubble
  // that floats above the agent's seat in the round-table.
  interface RoleMeta {
    display: string | null;
    lastTurnAt: string;
    lastTurnPreview: string | null;
    lastTurnSequence: number | null;
  }
  const seenRoles = new Map<string, RoleMeta>();
  for (const turn of args.turns) {
    const existing = seenRoles.get(turn.agent_role);
    if (!existing || turn.created_at > existing.lastTurnAt) {
      seenRoles.set(turn.agent_role, {
        display: turn.agent_display_name,
        lastTurnAt: turn.created_at,
        // Use the existing preview from the turn (already truncated by
        // _mapTurnRow). For the seat-tracking shim (roster rows without
        // content), preview is empty string — render as null.
        lastTurnPreview: turn.content_preview || turn.content_full || null,
        lastTurnSequence: turn.sequence > 0 ? turn.sequence : null,
      });
    }
  }

  // Build seats — start from the ritual's mapped roles, then fall back to
  // FALLBACK_SEAT_POSITIONS for any agent_roles that turned up in the
  // transcripts but weren't in the ritual's seat_layout.
  const seats: Seat[] = [];
  const usedPositions = new Set<SeatPosition>();
  const latestTurn = args.turns.length > 0 ? args.turns[args.turns.length - 1] : null;
  const speakingNow =
    latestTurn != null &&
    Date.now() - new Date(latestTurn.created_at).getTime() < SPEAKING_NOW_WINDOW_MS;

  for (const [role, meta] of seenRoles) {
    const mappedPos = ritual.seat_layout[role];
    let position: SeatPosition;
    if (mappedPos && !usedPositions.has(mappedPos)) {
      position = mappedPos;
    } else {
      const fallback = FALLBACK_SEAT_POSITIONS.find((p) => !usedPositions.has(p));
      position = fallback ?? "center";
    }
    usedPositions.add(position);
    seats.push({
      agent_role: role,
      agent_display_name: meta.display,
      seat_position: position,
      is_speaking_now: speakingNow && latestTurn?.agent_role === role,
      last_turn_preview: meta.lastTurnPreview,
      last_turn_sequence: meta.lastTurnSequence,
    });
  }
  // Stable order: ritual-mapped roles first (in ritual order), unknowns after.
  const ritualOrder = Object.keys(ritual.seat_layout);
  seats.sort((a, b) => {
    const ai = ritualOrder.indexOf(a.agent_role);
    const bi = ritualOrder.indexOf(b.agent_role);
    if (ai === -1 && bi === -1) return a.agent_role.localeCompare(b.agent_role);
    if (ai === -1) return 1;
    if (bi === -1) return -1;
    return ai - bi;
  });

  return {
    run_id: args.run_id,
    crew: args.crew,
    ritual_label: ritual.label,
    ritual_agenda: ritual.agenda,
    multi_agent: ritual.multi_agent,
    project: args.project,
    decision_id: args.decision_id,
    started_at: args.started_at,
    last_event_at: args.last_event_at,
    status: args.status,
    seats,
    latest_turn: latestTurn,
    total_turns: args.turns.length,
  };
}

function _mapTurnRow(payload: Record<string, unknown>): MeetingTurn {
  const full = String(payload.content ?? "");
  return {
    sequence:
      typeof payload.sequence === "number"
        ? payload.sequence
        : Number(payload.sequence ?? 0),
    agent_role: String(payload.agent_role ?? ""),
    agent_display_name:
      payload.agent_display_name == null ? null : String(payload.agent_display_name),
    role_in_conversation: (String(payload.role_in_conversation ?? "other") as
      | "pitch"
      | "rebuttal"
      | "synthesis"
      | "review"
      | "task_output"
      | "other"),
    content_preview: humanize(full).preview,
    content_full: full,
    created_at: String(payload.created_at ?? new Date().toISOString()),
  };
}

/**
 * List recent meetings — one summary per crew run in the last `windowMinutes`.
 *
 * In-progress runs (those with a `crew_started` activity_log event but no
 * `crew_finished` / `crew_failed` within the window) are surfaced first,
 * followed by completed runs in reverse-chronological order.
 */
export async function listMeetings(opts?: {
  windowMinutes?: number;
  project?: string;
}): Promise<MeetingSummary[]> {
  const windowMinutes = opts?.windowMinutes ?? MEETINGS_WINDOW_MINUTES_DEFAULT;
  const project = opts?.project ?? null;
  const s = sql();
  const tid = await getTenantId();
  const hasTable = (await s`
    SELECT to_regclass('public.crew_transcripts') IS NOT NULL AS ok
  `) as Array<{ ok: boolean }>;
  if (!hasTable[0]?.ok) return [];

  // One row per (run_id, crew, project) with the turns aggregated as JSON.
  // We also pull the matching crew_started / crew_finished events from
  // activity_log to derive status + canonical started_at.
  const rows = (await s`
    WITH run_window AS (
      SELECT
        ct.run_id,
        MIN(ct.crew) AS crew,
        MIN(ct.project) AS project,
        MIN(ct.created_at) AS first_turn_at,
        MAX(ct.created_at) AS last_turn_at,
        COUNT(*)::int AS turn_count
      FROM crew_transcripts ct
      WHERE ct.tenant_id = ${tid}
        AND ct.created_at > NOW() - (${windowMinutes}::int || ' minutes')::interval
        AND (${project}::text IS NULL OR ct.project = ${project}::text)
      GROUP BY ct.run_id
    ),
    run_lifecycle AS (
      SELECT
        run_id,
        MIN(ts) FILTER (WHERE event = 'crew_started') AS started_at,
        MAX(ts) FILTER (WHERE event IN ('crew_started','agent_spoke','crew_finished','crew_failed')) AS last_event_at,
        BOOL_OR(event = 'crew_finished') AS finished_ok,
        BOOL_OR(event = 'crew_failed') AS failed,
        MAX(decision_id) AS decision_id
      FROM activity_log
      WHERE tenant_id = ${tid}
        AND ts > NOW() - (${windowMinutes}::int || ' minutes')::interval
        AND run_id IS NOT NULL
      GROUP BY run_id
    )
    SELECT
      rw.run_id,
      rw.crew,
      rw.project,
      COALESCE(rl.started_at, rw.first_turn_at) AS started_at,
      COALESCE(rl.last_event_at, rw.last_turn_at) AS last_event_at,
      rl.finished_ok,
      rl.failed,
      rl.decision_id,
      rw.turn_count
    FROM run_window rw
    LEFT JOIN run_lifecycle rl ON rl.run_id = rw.run_id
    ORDER BY
      -- Keep the less-frequent group rituals from being evicted by the high
      -- volume of solo engineer runs: list group crews first, then live, then
      -- most recent. Without this the LIMIT drops planning/discoverer/etc.
      (CASE WHEN rw.crew IN (
        'planning', 'discoverer', 'portfolio_review', 'monthly_portfolio_review',
        'code_auditor', 'scrum', 'backlog_proposer', 'judgment'
      ) THEN 0 ELSE 1 END),
      CASE
        WHEN COALESCE(rl.finished_ok, false) OR COALESCE(rl.failed, false) THEN 1
        ELSE 0
      END,
      COALESCE(rl.last_event_at, rw.last_turn_at) DESC
    LIMIT 80
  `) as Array<{
    run_id: string;
    crew: string;
    project: string | null;
    started_at: Date;
    last_event_at: Date;
    finished_ok: boolean | null;
    failed: boolean | null;
    decision_id: string | null;
    turn_count: number;
  }>;
  if (rows.length === 0) return [];

  // Fetch the most recent turn per run for the latest-turn panel + the
  // speaker halo. Pulling all turns for the list view would be wasteful;
  // the detail endpoint is the place for that.
  const runIds = rows.map((r) => r.run_id);
  const latestTurns = (await s`
    SELECT DISTINCT ON (run_id) run_id, payload
    FROM crew_transcripts
    WHERE tenant_id = ${tid}
      AND run_id = ANY(${runIds})
    ORDER BY run_id, sequence DESC
  `) as Array<{ run_id: string; payload: Record<string, unknown> }>;
  const latestByRun = new Map(latestTurns.map((t) => [t.run_id, _mapTurnRow(t.payload)]));

  // Pull the LATEST turn per (run_id, agent_role) so each seat in the
  // round-table has a populated chat-bubble. Without this, only the
  // single most-recent speaker has bubble content; every other seat
  // shows up with `last_turn_preview = null`.
  const seatLastTurns = (await s`
    SELECT DISTINCT ON (run_id, agent_role)
      run_id,
      agent_role,
      payload
    FROM crew_transcripts
    WHERE tenant_id = ${tid}
      AND run_id = ANY(${runIds})
    ORDER BY run_id, agent_role, sequence DESC
  `) as Array<{ run_id: string; agent_role: string; payload: Record<string, unknown> }>;
  const rosterByRun = new Map<string, MeetingTurn[]>();
  for (const row of seatLastTurns) {
    const arr = rosterByRun.get(row.run_id) ?? [];
    arr.push(_mapTurnRow(row.payload));
    rosterByRun.set(row.run_id, arr);
  }

  return rows.map((row) => {
    const latest = latestByRun.get(row.run_id) ?? null;
    const seatTurns = rosterByRun.get(row.run_id) ?? [];
    // Compose the turn list the aggregator sees: every seat's last turn
    // (so each seat gets a populated bubble) PLUS the global latest turn
    // (so the speaker-halo math has a deterministic "most recent").
    const turnsForAgg: MeetingTurn[] = [...seatTurns];
    if (latest && !turnsForAgg.some((t) => t.sequence === latest.sequence)) {
      turnsForAgg.push(latest);
    }
    // Status derivation: prefer recency over crew_finished presence.
    // Some crews (notably the engineer crew on its dry-run path) write
    // transcripts but never emit crew_finished to activity_log. Without
    // this heuristic, every such run would falsely render as "live"
    // forever — the 22-engineer-runs-showing-as-live incident on
    // 2026-05-27. A run whose last activity is older than the
    // RUNNING_WINDOW (10 min) is treated as completed even if no
    // crew_finished event was recorded.
    const lastEventMs = row.last_event_at.getTime();
    const stale = Date.now() - lastEventMs >= SPEAKING_NOW_WINDOW_MS;
    const status: MeetingSummary["status"] = row.failed
      ? "failed"
      : row.finished_ok || stale
        ? "completed"
        : "in_progress";
    const summary = _aggregateMeeting({
      run_id: row.run_id,
      crew: row.crew,
      project: row.project,
      decision_id: row.decision_id,
      started_at: row.started_at.toISOString(),
      last_event_at: row.last_event_at.toISOString(),
      status,
      turns: turnsForAgg,
    });
    // Override latest_turn + total_turns from the authoritative DB counts —
    // _aggregateMeeting otherwise counts `turnsForAgg` which is just the
    // latest + roster-tracking shim.
    return {
      ...summary,
      latest_turn: latest,
      total_turns: row.turn_count,
    };
  })
  // Drop completed solo-crew runs from the default list — they are noise
  // on the demo page. Multi-agent rituals always show. A solo crew that
  // is genuinely live (in_progress) still shows so the operator sees
  // real focused work as it happens.
  .filter((m) => m.multi_agent || m.status === "in_progress");
}

/** Full meeting detail — every turn in conversation order. */
export async function getMeeting(runId: string): Promise<MeetingDetail | null> {
  const s = sql();
  const tid = await getTenantId();
  const hasTable = (await s`
    SELECT to_regclass('public.crew_transcripts') IS NOT NULL AS ok
  `) as Array<{ ok: boolean }>;
  if (!hasTable[0]?.ok) return null;

  const turnRows = (await s`
    SELECT payload
    FROM crew_transcripts
    WHERE tenant_id = ${tid}
      AND run_id = ${runId}
    ORDER BY sequence ASC
  `) as Array<{ payload: Record<string, unknown> }>;
  if (turnRows.length === 0) return null;

  const turns = turnRows.map(({ payload }) => _mapTurnRow(payload));

  // Crew + project come from the first turn (all rows for a run_id share these).
  const firstPayload = turnRows[0].payload;
  const crew = String(firstPayload.crew ?? "");
  const project = firstPayload.project == null ? null : String(firstPayload.project);

  // Lifecycle from activity_log.
  const lifecycle = (await s`
    SELECT
      MIN(ts) FILTER (WHERE event = 'crew_started') AS started_at,
      MAX(ts) FILTER (WHERE event IN ('crew_started','agent_spoke','crew_finished','crew_failed')) AS last_event_at,
      BOOL_OR(event = 'crew_finished') AS finished_ok,
      BOOL_OR(event = 'crew_failed') AS failed,
      MAX(decision_id) AS decision_id
    FROM activity_log
    WHERE tenant_id = ${tid}
      AND run_id = ${runId}
  `) as Array<{
    started_at: Date | null;
    last_event_at: Date | null;
    finished_ok: boolean | null;
    failed: boolean | null;
    decision_id: string | null;
  }>;
  const lc = lifecycle[0] ?? {
    started_at: null,
    last_event_at: null,
    finished_ok: null,
    failed: null,
    decision_id: null,
  };

  const startedAt = (lc.started_at ?? new Date(turns[0].created_at)).toISOString();
  const lastEventAt = (
    lc.last_event_at ?? new Date(turns[turns.length - 1].created_at)
  ).toISOString();

  // See the recency-based status comment in listMeetings — same logic.
  const stale = Date.now() - new Date(lastEventAt).getTime() >= SPEAKING_NOW_WINDOW_MS;
  const status: MeetingSummary["status"] = lc.failed
    ? "failed"
    : lc.finished_ok || stale
      ? "completed"
      : "in_progress";

  const summary = _aggregateMeeting({
    run_id: runId,
    crew,
    project,
    decision_id: lc.decision_id,
    started_at: startedAt,
    last_event_at: lastEventAt,
    status,
    turns,
  });

  return { ...summary, turns };
}

// ---------- Site Sentry ----------

/**
 * Per-project + per-check site-health summary for the /sentry console page.
 *
 * One row per (project, check_path) joining:
 *   - the latest sample (for current status + last status_code/latency/error),
 *   - last_ok_at / last_failed_at across all history,
 *   - rolling 24h p50 / p99 latency + uptime fraction.
 *
 * Aggregated to a project's overall ``ok`` flag (any failing check =>
 * project not ok) for the Sidebar tile.
 */
export async function listSiteHealth(): Promise<SiteHealth> {
  const s = sql();
  const tid = await getTenantId();
  const rows = (await s`
    WITH latest AS (
      SELECT DISTINCT ON (project, check_path)
        project, check_path, ts, ok, status_code, latency_ms, error, cert_expires_at
      FROM site_health_samples
      WHERE tenant_id = ${tid} AND quarantined_at IS NULL
      ORDER BY project, check_path, ts DESC
    ),
    last_ok AS (
      SELECT project, check_path, MAX(ts) AS last_ok_at
      FROM site_health_samples WHERE tenant_id = ${tid} AND ok AND quarantined_at IS NULL
      GROUP BY project, check_path
    ),
    last_failed AS (
      SELECT project, check_path, MAX(ts) AS last_failed_at
      FROM site_health_samples WHERE tenant_id = ${tid} AND NOT ok AND quarantined_at IS NULL
      GROUP BY project, check_path
    ),
    last_24h AS (
      SELECT
        project,
        check_path,
        percentile_cont(0.5) WITHIN GROUP (ORDER BY latency_ms)::int AS p50_ms,
        percentile_cont(0.99) WITHIN GROUP (ORDER BY latency_ms)::int AS p99_ms,
        COUNT(*)::int AS samples_24h,
        (SUM(CASE WHEN ok THEN 1 ELSE 0 END)::float8
          / NULLIF(COUNT(*), 0))::float8 AS uptime_24h
      FROM site_health_samples
      WHERE tenant_id = ${tid} AND ts >= NOW() - INTERVAL '24 hours' AND latency_ms IS NOT NULL
        AND quarantined_at IS NULL
      GROUP BY project, check_path
    )
    SELECT
      l.project,
      l.check_path,
      l.ok,
      l.status_code,
      l.latency_ms,
      l.error,
      l.cert_expires_at,
      l.ts AS last_check_at,
      ok_row.last_ok_at,
      fail_row.last_failed_at,
      COALESCE(w.p50_ms, 0)::int AS p50_ms_24h,
      COALESCE(w.p99_ms, 0)::int AS p99_ms_24h,
      COALESCE(w.uptime_24h, 1.0)::float8 AS uptime_24h,
      COALESCE(w.samples_24h, 0)::int AS samples_24h
    FROM latest l
    LEFT JOIN last_ok ok_row USING (project, check_path)
    LEFT JOIN last_failed fail_row USING (project, check_path)
    LEFT JOIN last_24h w USING (project, check_path)
    ORDER BY l.project, l.check_path
  `) as Array<{
    project: string;
    check_path: string;
    ok: boolean;
    status_code: number | null;
    latency_ms: number | null;
    error: string | null;
    cert_expires_at: Date | string | null;
    last_check_at: Date | string;
    last_ok_at: Date | string | null;
    last_failed_at: Date | string | null;
    p50_ms_24h: number;
    p99_ms_24h: number;
    uptime_24h: number;
    samples_24h: number;
  }>;

  const incidents = await listSiteIncidents(tid);

  const byProject = new Map<
    string,
    {
      project: string;
      ok: boolean;
      checks: SiteHealth["projects"][number]["checks"];
      cert_expires_at: string | null;
    }
  >();
  for (const r of rows) {
    let bucket = byProject.get(r.project);
    if (!bucket) {
      bucket = { project: r.project, ok: true, checks: [], cert_expires_at: null };
      byProject.set(r.project, bucket);
    }
    if (!r.ok) bucket.ok = false;
    // Cert expiry is the same across a host's checks; keep the earliest seen.
    if (r.cert_expires_at) {
      const iso = _iso(r.cert_expires_at);
      if (!bucket.cert_expires_at || iso < bucket.cert_expires_at) {
        bucket.cert_expires_at = iso;
      }
    }
    bucket.checks.push({
      check_path: r.check_path,
      name: null,
      // #794: a pass whose newest sample is older than the staleness
      // bound (lib/sentry SITE_HEALTH_STALE_AFTER_MS) is stale, not
      // verified — a days-old OK must not render as current health.
      // This stamp is only the query-time claim; every surface
      // reclassifies it at render time against its own as-of
      // (lib/sentry effectiveCheckState), so cached payloads age too.
      state: siteHealthCheckState(r.ok, _iso(r.last_check_at)),
      ok: r.ok,
      status_code: r.status_code,
      latency_ms: r.latency_ms,
      error: r.error,
      last_check_at: _iso(r.last_check_at),
      last_ok_at: r.last_ok_at ? _iso(r.last_ok_at) : null,
      last_failed_at: r.last_failed_at ? _iso(r.last_failed_at) : null,
      p50_ms_24h: r.p50_ms_24h,
      p99_ms_24h: r.p99_ms_24h,
      uptime_24h: r.uptime_24h,
      samples_24h: r.samples_24h,
      incident: incidents.get(`${r.project}|${r.check_path}`) ?? null,
    });
  }

  const projects = Array.from(byProject.values()).map((b) => {
    const certDays =
      b.cert_expires_at !== null ? _daysUntil(b.cert_expires_at) : null;
    return {
      project: b.project,
      ok: b.ok,
      checks: b.checks,
      cert_expires_at: b.cert_expires_at,
      cert_days_until: certDays,
      cert_severity: certDays !== null ? _renewalSeverity(certDays) : null,
    };
  });

  const renewals = await listRenewals(tid);
  // #309: the manifest's declared checks are the denominator — a declared
  // check with no sample joins its project as unverified, never invisible.
  const declared = await listDeclaredChecks(tid);
  return mergeDeclaredChecks({ projects, renewals }, declared);
}

/**
 * The tenant's site incidents (#532), keyed `project|check_path`.
 *
 * Read separately from the samples query and allowed to fail quietly:
 * the table lands with migration 0050, and a Sentry page that renders
 * without incident badges beats one that errors before the migration
 * is applied. Only open and resolved cycles surface — "tracking" rows
 * (a single failed probe) are not incidents yet.
 */
async function listSiteIncidents(
  tid: string,
): Promise<Map<string, NonNullable<SiteHealth["projects"][number]["checks"][number]["incident"]>>> {
  const out = new Map<
    string,
    NonNullable<SiteHealth["projects"][number]["checks"][number]["incident"]>
  >();
  try {
    const s = sql();
    const rows = (await s`
      SELECT project, check_path, status, opened_at, resolved_at, decision_id
      FROM site_incidents
      WHERE tenant_id = ${tid} AND status IN ('open', 'resolved')
    `) as Array<{
      project: string;
      check_path: string;
      status: "open" | "resolved";
      opened_at: Date | string | null;
      resolved_at: Date | string | null;
      decision_id: string | null;
    }>;
    for (const r of rows) {
      if (!r.opened_at) continue;
      out.set(`${r.project}|${r.check_path}`, {
        state: r.status,
        opened_at: _iso(r.opened_at),
        resolved_at: r.resolved_at ? _iso(r.resolved_at) : null,
        decision_id: r.decision_id,
      });
    }
  } catch {
    // No incident table yet (or unreadable): the page renders as before.
  }
  return out;
}

/** Each tenant project's declared Sentry checks, read from its manifest. */
async function listDeclaredChecks(tid: string): Promise<DeclaredProjectChecks[]> {
  const s = sql();
  const rows = (await s`
    SELECT
      COALESCE(tp.manifest_json->>'name', tp.project) AS project,
      (tp.manifest_json->'deploy'->>'production_url_source' = 'deployment'
       AND tp.manifest_json->'deploy'->>'production_url' IS NOT NULL) AS monitored,
      tp.manifest_json->'deploy'->'health_checks' AS health_checks
    FROM tenant_projects tp
    WHERE tp.tenant_id = ${tid}::uuid
  `) as Array<{ project: string; monitored: boolean | null; health_checks: unknown }>;
  return rows.map((r) => ({
    project: r.project,
    monitored: r.monitored === true,
    checks: declaredChecksFrom(r.health_checks),
  }));
}

function declaredChecksFrom(raw: unknown): DeclaredCheck[] {
  const parsed = typeof raw === "string" ? safeJsonParse(raw) : raw;
  if (!Array.isArray(parsed)) return [];
  const out: DeclaredCheck[] = [];
  for (const item of parsed) {
    if (!item || typeof item !== "object") continue;
    const { path, name } = item as { path?: unknown; name?: unknown };
    if (typeof path !== "string" || !path) continue;
    out.push({ path, name: typeof name === "string" && name ? name : null });
  }
  return out;
}

function safeJsonParse(text: string): unknown {
  try {
    return JSON.parse(text);
  } catch {
    return null;
  }
}

// Renewal severity thresholds mirror the Python collector (site_sentry.py).
const _RENEWAL_RED_DAYS = 7;
const _RENEWAL_AMBER_DAYS = 30;

function _renewalSeverity(daysUntil: number): "ok" | "amber" | "red" | "overdue" {
  if (daysUntil < 0) return "overdue";
  if (daysUntil <= _RENEWAL_RED_DAYS) return "red";
  if (daysUntil <= _RENEWAL_AMBER_DAYS) return "amber";
  return "ok";
}

function _daysUntil(iso: string): number {
  const MS_PER_DAY = 86_400_000;
  return Math.floor((new Date(iso).getTime() - Date.now()) / MS_PER_DAY);
}

async function listRenewals(tid: string): Promise<SiteHealth["renewals"]> {
  const s = sql();
  const rows = (await s`
    SELECT project, kind, name, due, url, note
    FROM renewal_reminders
    WHERE tenant_id = ${tid}
    ORDER BY due ASC
  `) as Array<{
    project: string;
    kind: "license" | "secret_rotation";
    name: string;
    due: Date | string;
    url: string | null;
    note: string | null;
  }>;
  return rows.map((r) => {
    const dueIso = _iso(r.due);
    const days = _daysUntil(dueIso);
    return {
      project: r.project,
      kind: r.kind,
      name: r.name,
      due: dueIso.slice(0, 10), // YYYY-MM-DD
      url: r.url,
      note: r.note,
      days_until: days,
      severity: _renewalSeverity(days),
    };
  });
}

function _iso(v: Date | string): string {
  return v instanceof Date ? v.toISOString() : String(v);
}

/**
 * An engineer's review learning (engineer-learning D3): the review records of
 * each of the member's seats ("engineer@app", "engineer@app#1"), oldest
 * first. The guidance and counts are computed by lib/review-learning.ts.
 */
export async function listSeatReviews(agentId: string): Promise<ReviewRow[]> {
  const s = sql();
  const tid = await getTenantId();
  const rows = (await s`
    SELECT agent_id, source_id, COALESCE(payload->'themes', '[]'::jsonb) AS themes, created_at
    FROM agent_learning
    WHERE tenant_id = ${tid}::uuid
      AND source_type = 'review'
      AND regexp_replace(agent_id, '#[0-9]+$', '') = ${agentId}
    ORDER BY created_at ASC
    LIMIT 500
  `) as Array<{ agent_id: string; source_id: string; themes: unknown; created_at: Date }>;
  return rows.map((r) => ({
    agent_id: r.agent_id,
    source_id: r.source_id,
    themes: Array.isArray(r.themes) ? r.themes.filter((t): t is string => typeof t === "string") : [],
    created_at: r.created_at.toISOString(),
  }));
}
