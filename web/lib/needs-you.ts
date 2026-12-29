/**
 * Data for Home's "Needs you" strip (#243): everything actionable, above the
 * fold. Pending approvals, the latest failure, the next scheduled run, and
 * spend against the weekly cap. Every query is filtered by tenant_id.
 */
import { CRON_SCHEDULES, describeScheduleFor, describeTime } from "./cron-schedule";
import { formatLocalDate } from "./time-format";
import { loadPlatformNotes, type PlatformNote } from "./incidents";
import type { ActivityEvent } from "./schemas";
import { FAILURE_EVENT_KINDS } from "./failure-events";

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
  /**
   * #410: failed-owner-email events in the window that the latest-failure rule
   * leaves out because the proposal has since been decided. Counted so the
   * tile can say they happened instead of reading "No failures".
   */
  settledFailures?: number;
  nextRun: NextRun;
  /** Platform incidents touching this tenant's projects (self-healing-ops D8). */
  platform: PlatformNote[];
  /** Questions waiting on the owner and their deadlines (question-deadlines D7). */
  questions: QuestionsWaiting;
  /** The latest proposal's owner email failed: nobody was told (#226). */
  emailFailing?: EmailFailing | null;
};

export type EmailFailing = {
  summary: string;
  /** When that proposal was filed (ISO). */
  at: string;
  /** The raw send error — the founder only: it names our own mail settings. */
  detail: string | null;
};

/**
 * Home's line while owner emails are failing. Shown until a proposal's email
 * gets through, not for 48 hours like "Latest failure": a mail outage that
 * outlives the failure window must not go quiet.
 */
export function emailFailingLine(e: EmailFailing): string {
  const when = formatLocalDate(e.at);
  return (
    `Emails aren't reaching you: the email about “${e.summary}” (${when}) failed to send. ` +
    "Proposals and questions still wait for you here, on Decisions."
  );
}

/**
 * Where "Questions for you" lives (#287): the platform operator answers on
 * the Operator page; a tenant owner on the Decisions page.
 */
export function questionsInboxHref(isFounder: boolean): string {
  return isFounder ? "/admin#questions" : "/hq/decisions#questions";
}

export type QuestionsWaiting = {
  total: number;
  /** When the PO decides the next one, unless the owner answers (ISO). */
  nextDecide: string | null;
  /** High-risk ones only the owner can decide, and when the next is dropped. */
  highRisk: number;
  nextDrop: string | null;
  /**
   * Crew-approved, green PRs waiting for the owner to merge (beta design
   * rule 4). Counted apart: they have no deadline and are never dropped, so
   * they are not "high-risk questions".
   */
  readyToMerge?: number;
};

const NO_QUESTIONS: QuestionsWaiting = {
  total: 0,
  nextDecide: null,
  highRisk: 0,
  nextDrop: null,
  readyToMerge: 0,
};

// Events that mean something went wrong and may need the owner: the one
// definition every HQ surface shares (first-user test M3, lib/failure-events.ts).
export const FAILURE_EVENTS = FAILURE_EVENT_KINDS;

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
      -- #415: a job failure stops being the latest failure once a later job of
      -- the same kind and project has succeeded (the Jobs panel already treats
      -- it as recovered); a failure with no kind to match stays.
      AND NOT (
        al.event IN ('job_dead', 'job_retrying')
        AND al.payload->>'kind' IS NOT NULL
        AND EXISTS (
          SELECT 1 FROM jobs s
          WHERE s.tenant_id = ${tenantId}::uuid
            AND s.kind = al.payload->>'kind'
            AND s.project IS NOT DISTINCT FROM al.project
            AND s.status = 'succeeded'
            AND s.finished_at > al.ts
        )
      )
      -- #312: a proposal's failed email stops being news once the owner has
      -- decided it (they found it in HQ). The email-failing line above the
      -- tiles still says so while sends keep failing.
      AND NOT (
        al.event = 'notification_failed'
        AND al.decision_id IS NOT NULL
        AND EXISTS (
          SELECT 1 FROM decisions d
          WHERE d.tenant_id = ${tenantId}::uuid
            AND d.id::text = al.decision_id
            AND d.status <> 'pending'
        )
      )
    ORDER BY al.ts DESC
    LIMIT 1
  `) as Array<Omit<ActivityEvent, "id" | "ts"> & { id: number | bigint; ts: Date | string }>;

  const settledRows = (await db`
    SELECT count(*)::int AS n
    FROM activity_log al
    WHERE al.tenant_id = ${tenantId}::uuid
      AND al.event = 'notification_failed'
      AND al.ts > NOW() - INTERVAL '48 hours'
      AND al.decision_id IS NOT NULL
      AND EXISTS (
        SELECT 1 FROM decisions d
        WHERE d.tenant_id = ${tenantId}::uuid
          AND d.id::text = al.decision_id
          AND d.status <> 'pending'
      )
  `.catch(() => [])) as Array<{ n: number }>;
  const settledFailures = Number(settledRows[0]?.n ?? 0);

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

  const questionRows = (await db`
    SELECT count(*) FILTER (WHERE COALESCE(payload->>'kind', '') <> 'merge_pr')::int AS total,
           min((payload->>'decide_at')::timestamptz)
             FILTER (WHERE COALESCE(payload->>'authority', 'po') <> 'owner') AS next_decide,
           count(*) FILTER (WHERE payload->>'authority' = 'owner'
             AND COALESCE(payload->>'kind', '') <> 'merge_pr')::int AS high_risk,
           min((payload->>'decide_at')::timestamptz)
             FILTER (WHERE payload->>'authority' = 'owner'
               AND COALESCE(payload->>'kind', '') <> 'merge_pr') AS next_drop,
           count(*) FILTER (WHERE payload->>'kind' = 'merge_pr')::int AS ready_to_merge
    FROM questions
    WHERE tenant_id = ${tenantId}::uuid AND status IN ('open', 'escalated', 'asked')
      AND NOT (COALESCE(payload->>'target_role', '') = 'principal_engineer'
        AND payload->>'escalated_at' IS NULL
        AND COALESCE(payload->>'authority', '') NOT IN ('cto', 'owner'))
  `.catch(() => [])) as Array<{
    total: number;
    next_decide: Date | string | null;
    high_risk: number;
    next_drop: Date | string | null;
    ready_to_merge: number;
  }>;
  const qr = questionRows[0];
  const iso = (v: Date | string | null) => (v == null ? null : new Date(v).toISOString());
  const questions: QuestionsWaiting = qr
    ? {
        total: Number(qr.total),
        nextDecide: iso(qr.next_decide),
        highRisk: Number(qr.high_risk),
        nextDrop: iso(qr.next_drop),
        readyToMerge: Number(qr.ready_to_merge ?? 0),
      }
    : NO_QUESTIONS;

  // The latest proposal says whether owner email is working right now: its
  // notification_error is set only when its email failed (#226).
  const latestProposal = (await db`
    SELECT COALESCE(payload->>'summary', '(no summary)') AS summary, created_at,
           payload->>'notification_error' AS notification_error
    FROM decisions
    WHERE tenant_id = ${tenantId}::uuid AND sprint_number IS NOT NULL
      AND COALESCE(payload->>'summary', '') NOT LIKE '%[DRY RUN]%'
    ORDER BY created_at DESC
    LIMIT 1
  `.catch(() => [])) as Array<{ summary: string; created_at: Date | string; notification_error: string | null }>;
  const lp = latestProposal[0];
  const emailFailing: EmailFailing | null = lp?.notification_error
    ? {
        summary: lp.summary,
        at: new Date(lp.created_at).toISOString(),
        detail: isFounder ? lp.notification_error : null,
      }
    : null;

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
    settledFailures,
    nextRun,
    platform,
    questions,
    emailFailing,
  };
}

function day(isoDate: string): string {
  return formatLocalDate(isoDate, { weekday: true });
}

/** "3 questions · the PO decides the next one Mon, Dec 14 · 1 high-risk drops Tue, Dec 15" */
export function questionsLine(q: QuestionsWaiting, now: Date = new Date()): string | null {
  const ready = q.readyToMerge ?? 0;
  if (q.total === 0 && ready === 0) return null;
  const parts: string[] = [];
  if (ready > 0) parts.push(`${ready} PR${ready === 1 ? "" : "s"} ready for you to merge`);
  if (q.total === 0) return parts.join(" · ");
  parts.push(`${q.total} question${q.total === 1 ? "" : "s"}`);
  if (q.nextDecide) {
    parts.push(
      new Date(q.nextDecide).getTime() <= now.getTime()
        ? "the PO is deciding one now"
        : `the PO decides the next one ${day(q.nextDecide)}`,
    );
  }
  if (q.highRisk > 0) {
    parts.push(
      q.nextDrop
        ? `${q.highRisk} high-risk drop${q.highRisk === 1 ? "s" : ""} ${day(q.nextDrop)}`
        : `${q.highRisk} high-risk`,
    );
  }
  return parts.join(" · ");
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
