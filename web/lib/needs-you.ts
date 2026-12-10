/**
 * Data for Home's "Needs you" strip (#243): everything actionable, above the
 * fold. Pending approvals, the latest failure, the next scheduled run, and
 * spend against the weekly cap. Every query is filtered by tenant_id.
 */
import { CRON_SCHEDULES, describeScheduleFor, describeTime } from "./cron-schedule";
import { loadPlatformNotes, type PlatformNote } from "./incidents";
import type { ActivityEvent } from "./schemas";

type Sql = (strings: TemplateStringsArray, ...values: unknown[]) => Promise<unknown>;

export type PendingApproval = {
  decision_id: string;
  project: string;
  summary: string;
  sprint_number: number | null;
};

export type NextRun = { label: string; when: string } | null;

export type NeedsYou = {
  pending: PendingApproval[];
  pendingTotal: number;
  latestFailure: ActivityEvent | null;
  nextRun: NextRun;
  /** Platform incidents touching this tenant's projects (self-healing-ops D8). */
  platform: PlatformNote[];
};

// Events that mean something went wrong and may need the owner.
export const FAILURE_EVENTS = [
  "job_dead",
  "job_retrying",
  "crew_failed",
  "notification_failed",
  "llm_fallback",
  "ritual_missed",
] as const;

const KIND_LABEL: Record<string, string> = {
  weekly_planning: "Sprint planning",
  scrum: "Scrum",
  execute_approved: "Engineer run",
  pr_sync: "PR sync",
  site_sentry: "Site check",
};

export async function loadNeedsYou(
  db: Sql,
  tenantId: string,
  isFounder: boolean,
  now: Date = new Date(),
): Promise<NeedsYou> {
  const pendingRows = (await db`
    SELECT id::text AS decision_id, project,
           COALESCE(payload->>'summary', '(no summary)') AS summary,
           sprint_number
    FROM decisions
    WHERE tenant_id = ${tenantId}::uuid AND status = 'pending'
      AND COALESCE(payload->>'summary', '') NOT LIKE '%[DRY RUN]%'
    ORDER BY created_at DESC
  `) as PendingApproval[];

  const failureRows = (await db`
    SELECT al.id::int8 AS id, al.ts, al.event, al.project, al.role, al.decision_id,
           NULL::text AS decision_summary, al.crew, al.run_id, al.error, al.payload
    FROM activity_log al
    WHERE al.tenant_id = ${tenantId}::uuid
      AND al.event = ANY(${FAILURE_EVENTS as unknown as string[]})
      AND al.ts > NOW() - INTERVAL '48 hours'
    ORDER BY al.ts DESC
    LIMIT 1
  `) as Array<Omit<ActivityEvent, "id" | "ts"> & { id: number | bigint; ts: Date | string }>;

  let nextRun: NextRun = null;
  if (isFounder) {
    // The founder's rituals run from the org repo's crons (out of queue scope).
    nextRun = { label: "Sprint planning", when: describeScheduleFor(CRON_SCHEDULES.weekly, true, now) };
  } else {
    const jobRows = (await db`
      SELECT kind, project, run_at
      FROM jobs
      WHERE tenant_id = ${tenantId}::uuid AND status = 'pending'
        -- Site checks run every 10 minutes; "next run" means the crew's
        -- next ritual, not the next background probe (#262).
        AND kind <> 'site_sentry'
      ORDER BY run_at
      LIMIT 1
    `) as Array<{ kind: string; project: string | null; run_at: Date | string }>;
    nextRun = nextRunFromJob(jobRows[0] ?? null, now);
  }

  // A missing incidents table (an older database) must not break Home.
  const platform = await loadPlatformNotes(db, tenantId, now).catch(() => [] as PlatformNote[]);

  const failure = failureRows[0];
  return {
    pending: pendingRows.slice(0, 3),
    pendingTotal: pendingRows.length,
    latestFailure: failure
      ? {
          ...failure,
          id: Number(failure.id),
          ts: failure.ts instanceof Date ? failure.ts.toISOString() : String(failure.ts),
        }
      : null,
    nextRun,
    platform,
  };
}

export function nextRunFromJob(
  job: { kind: string; project: string | null; run_at: Date | string } | null,
  now: Date = new Date(),
): NextRun {
  if (!job) return null;
  const at = job.run_at instanceof Date ? job.run_at : new Date(job.run_at);
  const kind = KIND_LABEL[job.kind] ?? job.kind;
  return {
    label: job.project ? `${kind} · ${job.project}` : kind,
    when: at.getTime() <= now.getTime() ? "due now" : describeTime(at, now),
  };
}

/** Where to go to act on a failure. */
export function failureHref(event: ActivityEvent): string {
  if (event.event.startsWith("job_")) return "/hq/crew#jobs";
  if (event.event === "notification_failed") return "/hq/sprint";
  return "/hq#activity";
}
