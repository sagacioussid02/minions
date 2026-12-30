/**
 * HQ reads of the tenant job queue (epic #212, WS5). Contract:
 * openspec/changes/tenant-control-plane/design.md, C7.
 *
 * For every tenant, founder included (PR 5 task 3), "next planning /
 * next scrum" comes from the queue, never from the cron JSON: the
 * scheduler keeps the next occurrence queued with its real run_at.
 *
 * Every query filters by tenant_id; the web connects as the table owner with
 * no tenant GUC, so RLS doesn't do it for us.
 */
import { describeTime } from "./cron-schedule";
import { presentError } from "./error-presentation";

type Sql = (strings: TemplateStringsArray, ...values: unknown[]) => Promise<unknown>;

export type RitualKind = "weekly_planning" | "scrum";

export type RitualState =
  | { project: string; state: "scheduled"; runAt: string }
  | { project: string; state: "running"; runAt: string }
  | { project: string; state: "waiting"; sprint: number }
  | { project: string; state: "in_flight"; sprint: number }
  | { project: string; state: "analysis" }
  | { project: string; state: "launch_brief" }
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
  /**
   * For a dead job: when the same kind and project first succeeded after
   * it, or null if nothing has succeeded since (#266). A failure with a
   * recovery time is history, not a current failure.
   */
  recovered_at?: string | null;
};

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
      ) AS in_flight_sprint,
      EXISTS (
        SELECT 1 FROM jobs a
        WHERE a.tenant_id = tp.tenant_id AND a.project = tp.project
          AND a.kind = 'dossier_analysis' AND a.status IN ('pending', 'running')
      ) AND NOT COALESCE((
        SELECT COALESCE(a.outcome, '') NOT LIKE 'dossier analysis dry_run:%'
        FROM jobs a
        WHERE a.tenant_id = tp.tenant_id AND a.project = tp.project
          AND a.kind = 'dossier_analysis' AND a.status IN ('succeeded', 'dead')
        ORDER BY a.run_at DESC, a.created_at DESC
        LIMIT 1
      ), FALSE) AS analysis_pending,
      NOT EXISTS (
        -- #533: the project has never proposed a sprint (the scheduler's
        -- EVER_PROPOSED_SQL, mirrored so the two agree). Only a project
        -- that has never proposed waits for initial analysis.
        SELECT 1 FROM decisions d
        WHERE d.tenant_id = tp.tenant_id
          AND d.project = COALESCE(tp.manifest_json->>'name', tp.project)
          AND (d.sprint_number IS NOT NULL
               OR d.payload->>'sprint_number' IS NOT NULL
               OR d.structured_plan IS NOT NULL)
          AND COALESCE(d.payload->>'summary', '') NOT LIKE '%[DRY RUN]%'
         ) AS never_proposed,
      CASE WHEN ${kind}::text = 'weekly_planning' THEN
      (tp.manifest_json->>'stage' = 'fresh'
        AND tp.manifest_json->>'launch_eligible' = 'true'
        AND BTRIM(COALESCE(tp.manifest_json #>> '{launch_brief,goal}', '')) = ''
        AND BTRIM(COALESCE(tp.manifest_json #>> '{launch_brief,poc_means}', '')) = ''
        AND (
          SELECT a.status = 'succeeded'
            AND a.outcome IN (
              'skipped: fresh project needs a launch brief before the crew can plan',
              'skipped: fresh project needs a launch brief before the crew can plan (repository evidence checked)'
            )
          FROM jobs a
          WHERE a.tenant_id = tp.tenant_id AND a.project = tp.project
            AND a.kind = 'weekly_planning' AND a.status IN ('succeeded', 'dead')
          ORDER BY a.finished_at DESC NULLS LAST, a.created_at DESC, a.id DESC
          LIMIT 1
        )
      ) ELSE FALSE END AS launch_brief_missing
    FROM tenant_projects tp
    LEFT JOIN LATERAL (
      SELECT status, run_at FROM jobs
      WHERE jobs.tenant_id = tp.tenant_id AND jobs.project = tp.project
        AND jobs.kind = ${kind} AND jobs.status IN ('pending', 'running')
      ORDER BY run_at, created_at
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
    analysis_pending: boolean | null;
    never_proposed: boolean | null;
    launch_brief_missing: boolean | null;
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
    analysis_pending?: boolean | null;
    never_proposed?: boolean | null;
    launch_brief_missing?: boolean | null;
  },
  kind: RitualKind,
): RitualState {
  // A stale planning occurrence cannot run ahead of the active initial analysis.
  if (kind === "weekly_planning" && r.analysis_pending && r.never_proposed) {
    return { project: r.project, state: "analysis" };
  }
  // A stale queue row must not hide a pending proposal (A11).
  if (kind === "weekly_planning" && r.pending_sprint !== null) {
    return { project: r.project, state: "waiting", sprint: Number(r.pending_sprint) };
  }
  if (r.status === "running") return { project: r.project, state: "running", runAt: toIso(r.run_at) };
  if (kind === "weekly_planning" && r.never_proposed && r.launch_brief_missing) {
    return { project: r.project, state: "launch_brief" };
  }
  if (r.status === "pending") return { project: r.project, state: "scheduled", runAt: toIso(r.run_at) };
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
    case "analysis":
      return "waiting for the initial repo analysis to finish";
    case "launch_brief":
      return "waiting for you to add a launch brief";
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
 * All active jobs plus the recent history window, with unrecovered dead
 * jobs pinned. Old queued/running work must not disappear behind frequent
 * short-lived jobs.
 */
export async function recentJobs(db: Sql, tenantId: string, limit = 20): Promise<JobRow[]> {
  const recent = (await db`
    WITH recent_ids AS (
      SELECT j.id FROM jobs j
      WHERE j.tenant_id = ${tenantId}::uuid
        -- Keep routine site checks out of the history (#262): a site check
        -- shows only once it has failed (#800, see SITE_CHECK_SHOWN).
        AND NOT (j.kind = 'site_sentry' AND j.last_error IS NULL AND j.status <> 'dead'
                 AND COALESCE(j.payload->>'sha', '') = ''
                 AND COALESCE(j.dedupe_key, '') NOT LIKE 'site_sentry_deploy:%')
      -- Batch jobs can share created_at; keep the stable id tiebreak.
      ORDER BY j.created_at DESC, j.id DESC
      LIMIT ${limit}
    )
    SELECT j.id::text, j.kind, j.project, j.status, j.run_at, j.attempts, j.max_attempts,
           j.outcome, j.last_error, j.created_at, j.finished_at,
           -- #266: a dead job that the same kind and project has since
           -- recovered from carries the time of that first success, so the
           -- list can show it as history instead of a live failure. Read from
           -- the table, not the page, so the success counts even when it is
           -- off the list (e.g. a site check's hidden successes).
           CASE WHEN j.status = 'dead' THEN (
             SELECT MIN(s.finished_at) FROM jobs s
             WHERE s.tenant_id = j.tenant_id
               AND s.kind = j.kind
               AND s.project IS NOT DISTINCT FROM j.project
               AND s.status = 'succeeded'
               AND s.finished_at > j.finished_at
           ) END AS recovered_at
    FROM jobs j
    WHERE j.tenant_id = ${tenantId}::uuid
      -- Active work is always visible; only history is windowed. A clean
      -- site check in flight is not shown, as it is not counted (#800).
      AND ((j.status IN ('pending', 'running')
            AND NOT (j.kind = 'site_sentry' AND j.last_error IS NULL
                     AND COALESCE(j.payload->>'sha', '') = ''
                     AND COALESCE(j.dedupe_key, '') NOT LIKE 'site_sentry_deploy:%'))
        OR j.id IN (SELECT id FROM recent_ids))
    ORDER BY j.created_at DESC, j.id DESC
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
    ORDER BY d.finished_at DESC, d.id DESC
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
    recovered_at: r.recovered_at ? toIso(r.recovered_at) : null,
  };
}

/**
 * The marker weekly planning writes into a submitted proposal's outcome when
 * the owner's email failed (src/minions/scheduled/weekly_planning.py). The
 * job still succeeded — the proposal exists — but nobody was told.
 */
export const EMAIL_FAILED_MARKER = "owner notification FAILED";

/** A succeeded job whose owner email failed (the proposal was filed unseen). */
export function emailFailed(j: Pick<JobRow, "status" | "outcome">): boolean {
  return j.status === "succeeded" && (j.outcome ?? "").includes(EMAIL_FAILED_MARKER);
}

/**
 * The status a job is filtered and counted under: a pending job with an
 * error is "retrying", and a dead job that has since recovered is
 * "recovered" (#266) — so the Failed count is only current failures.
 */
export function jobStatusKey(j: JobRow): string {
  if (j.status === "pending" && j.last_error) return "retrying";
  if (j.status === "dead" && j.recovered_at) return "recovered";
  if (emailFailed(j)) return "email_failed";
  return j.status;
}

/** Pinned dead jobs first, then the rest of the recent list without repeats. */
export function orderJobs(pinnedDead: JobRow[], recent: JobRow[]): JobRow[] {
  const pinnedIds = new Set(pinnedDead.map((j) => j.id));
  return [
    ...pinnedDead.map((j) => ({ ...j, pinned: true })),
    ...recent.filter((j) => !pinnedIds.has(j.id)),
  ];
}

/** When a job's row is dated: finish time for finished jobs, else run_at. */
export function jobTime(j: JobRow): number {
  return new Date(
    j.status === "succeeded" || j.status === "dead" ? (j.finished_at ?? j.run_at) : j.run_at,
  ).getTime();
}

/** The text two runs must share to count as "the same thing happening". */
export function jobSignature(j: JobRow): string {
  return jobNote(j)?.text ?? "";
}

export type JobGroup = {
  key: string;
  kind: string;
  project: string | null;
  status: JobRow["status"];
  signature: string;
  count: number;
  latest: JobRow;
  members: JobRow[];
  pinned: boolean;
};

/**
 * Collapse repeated runs of the same job with the same outcome (#245):
 * 25 identical dead scrums become one group with a count, so the list
 * shows distinct states instead of a wall of duplicates. Pinned groups
 * (an unrecovered failure) sort first, then most recent activity.
 */
export function groupJobs(jobs: JobRow[]): JobGroup[] {
  const map = new Map<string, JobGroup>();
  for (const j of jobs) {
    const signature = jobSignature(j);
    // Group on the status key, so recovered failures never share a group
    // (or a badge) with a failure that is still current (#266).
    const key = [j.kind, j.project ?? "", jobStatusKey(j), signature].join("|");
    const g = map.get(key);
    if (g) {
      g.count += 1;
      g.members.push(j);
      if (jobTime(j) > jobTime(g.latest)) g.latest = j;
      g.pinned = g.pinned || j.pinned;
    } else {
      map.set(key, {
        key,
        kind: j.kind,
        project: j.project,
        status: j.status,
        signature,
        count: 1,
        latest: j,
        members: [j],
        pinned: j.pinned,
      });
    }
  }
  const groups = [...map.values()];
  for (const g of groups) g.members.sort((a, b) => jobTime(b) - jobTime(a));
  return groups.sort((a, b) => Number(b.pinned) - Number(a.pinned) || jobTime(b.latest) - jobTime(a.latest));
}

/** The next thing that will happen: the earliest queued or running job. */
export function nextRun(jobs: JobRow[]): JobRow | null {
  const upcoming = jobs
    .filter((j) => j.status === "pending" || j.status === "running")
    .sort((a, b) => new Date(a.run_at).getTime() - new Date(b.run_at).getTime());
  return upcoming[0] ?? null;
}

/** Header counts for the jobs list, keyed like JobsPanel's filter. */
export function jobStatusCounts(jobs: JobRow[]): Record<string, number> {
  const counts: Record<string, number> = { all: jobs.length };
  for (const j of jobs) {
    const key = jobStatusKey(j);
    counts[key] = (counts[key] ?? 0) + 1;
  }
  return counts;
}

/**
 * Header counts over the tenant's WHOLE queue (RCA-2 R6), keyed like
 * jobStatusCounts. The panel's list is a stitched window (pinned dead ∪ active ∪
 * latest 20) read by two statements at two instants; counting that
 * window labelled window counts as queue totals, and the counts flapped
 * between loads of an unchanged queue. One aggregate statement = every
 * count taken at the same instant, over every job in the queue. The
 * population matches recentJobs' (succeeded site checks stay out, as
 * they do from the list), and each row is keyed by the same rule
 * jobStatusKey applies (retrying / recovered / email_failed split out).
 */
export async function jobQueueCounts(
  db: Sql,
  tenantId: string,
): Promise<Record<string, number>> {
  const emailPattern = `%${EMAIL_FAILED_MARKER}%`;
  const rows = (await db`
    WITH keyed AS (
      SELECT
        CASE
          WHEN j.status = 'pending' AND j.last_error IS NOT NULL THEN 'retrying'
          WHEN j.status = 'dead' AND rec.first_success IS NOT NULL THEN 'recovered'
          WHEN j.status = 'succeeded' AND COALESCE(j.outcome, '') LIKE ${emailPattern} THEN 'email_failed'
          ELSE j.status
        END AS key
      FROM jobs j
      LEFT JOIN LATERAL (
        -- The #266 recovery fact, as recentJobs computes it per row.
        SELECT MIN(s.finished_at) AS first_success
        FROM jobs s
        WHERE s.tenant_id = j.tenant_id
          AND s.kind = j.kind
          AND s.project IS NOT DISTINCT FROM j.project
          AND s.status = 'succeeded'
          AND s.finished_at > j.finished_at
      ) rec ON j.status = 'dead'
      WHERE j.tenant_id = ${tenantId}::uuid
        -- SITE_CHECK_SHOWN (#800): a routine site check is counted only once
        -- the job itself has failed (an error, or dead). A deploy check (one
        -- per deployed commit, carrying its sha) is deploy work and always
        -- counts. A site that is down is a health result, not a job failure:
        -- it shows on the Sentry page, not here. last_error is kept when a retry
        -- later succeeds, so a counted row never leaves the count. Before,
        -- only succeeded site checks were left out, so each in-flight check
        -- was counted and then dropped when it passed, and All moved down
        -- and up between loads with no change in the crew's work.
        AND NOT (j.kind = 'site_sentry' AND j.last_error IS NULL AND j.status <> 'dead'
                 AND COALESCE(j.payload->>'sha', '') = ''
                 AND COALESCE(j.dedupe_key, '') NOT LIKE 'site_sentry_deploy:%')
    )
    SELECT key, COUNT(*)::int AS n FROM keyed GROUP BY key
  `) as Array<{ key: string; n: number }>;
  const counts: Record<string, number> = { all: 0 };
  for (const r of rows) {
    counts[r.key] = Number(r.n);
    counts.all = (counts.all ?? 0) + Number(r.n);
  }
  return counts;
}

/**
 * The note shown under a job: its outcome, or its error presented for
 * humans (#244) — `text` is the headline, `detail` the raw error for an
 * expandable view, `truncated` says the headline is a rewrite/shortening
 * of the raw text.
 */
export function jobNote(
  j: JobRow,
): { text: string; detail: string | null; truncated: boolean; isError: boolean } | null {
  if ((j.status === "dead" || j.status === "pending") && j.last_error) {
    const presented = presentError(j.last_error);
    return {
      text: presented.headline,
      detail: presented.detail,
      truncated: presented.rewritten,
      isError: true,
    };
  }
  if (emailFailed(j)) {
    const outcome = j.outcome ?? "";
    const filed = outcome.split(";")[0].trim();
    return {
      text: `${filed || "Done"}, but the owner email failed: nobody was told. It's waiting in HQ.`,
      detail: outcome.slice(outcome.indexOf(EMAIL_FAILED_MARKER)),
      truncated: true,
      isError: true,
    };
  }
  if (j.outcome) return { text: j.outcome, detail: null, truncated: false, isError: false };
  return null;
}

