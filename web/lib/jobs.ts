/**
 * Web side of the tenant job queue (epic #212, WS4). Contract:
 * openspec/changes/tenant-control-plane/design.md, C1 and C6.
 *
 * Approvals and onboarding insert jobs into Postgres in the same request.
 * The row is the durable record of intent: once inserted, the work happens
 * even if every dispatch after it fails. After the insert, a best-effort
 * "wake" dispatch of dispatcher.yml starts a worker now instead of at the
 * next 5-minute tick (A18).
 *
 * The dedupe keys below must match src/minions/jobs/models.py character for
 * character; web/scripts/jobs-enqueue-test.cjs pins both.
 */
import { dispatchTenantWorkflow } from "./actions-dispatch";
import { writerStamp } from "./writer-stamp";

export type JobKind =
  | "weekly_planning"
  | "scrum"
  | "execute_approved"
  | "pr_sync"
  | "site_sentry"
  | "dossier_analysis"
  | "pr_review";

export function ritualKey(tenantId: string, project: string, kind: "weekly_planning" | "scrum"): string {
  return `${tenantId}:${project}:${kind}`;
}

export function executeKey(tenantId: string, decisionId: string): string {
  return `${tenantId}:execute_approved:${decisionId}`;
}

/** One deploy check per deployed commit (#262 D3); pins site_sentry_deploy_key. */
export function siteSentryDeployKey(tenantId: string, project: string, sha: string): string {
  return `site_sentry_deploy:${tenantId}:${project}:${sha}`;
}

/** The scheduler's recurring Sentry job per project (#262). */
export function siteSentryKey(tenantId: string, project: string): string {
  return `${tenantId}:${project}:site_sentry`;
}

/** The tenant's PR review sweep (pins pr_review_key); it also acts on dossier asks. */
export function prReviewKey(tenantId: string): string {
  return `${tenantId}:pr_review`;
}

/** One analysis per project; onboarding's own key is separate (dossier-at-onboarding D1). */
export function dossierAnalysisKey(
  tenantId: string,
  project: string,
  opts: { onboarding?: boolean } = {},
): string {
  const key = `${tenantId}:${project}:dossier_analysis`;
  return opts.onboarding ? `${key}:onboarding` : key;
}

type Sql = (strings: TemplateStringsArray, ...values: unknown[]) => Promise<unknown>;

export type EnqueueInput = {
  tenantId: string;
  kind: JobKind;
  project: string | null;
  dedupeKey: string;
  payload?: Record<string, unknown>;
  /** Run this many seconds from now instead of at once. */
  delaySeconds?: number;
  /** Defaults to the table's 3. */
  maxAttempts?: number;
};

export type EnqueueResult = { id: string; created: boolean };

/**
 * Insert a job due now, or return the active job that already has this
 * dedupe key (a double-click, or onboarding submitted twice). Throws on a
 * database error: callers must report that, never swallow it.
 */
export async function enqueueJob(
  db: Sql,
  input: EnqueueInput,
  attempt = 1,
): Promise<EnqueueResult> {
  const stamp = writerStamp();
  const inserted = (await db`
    INSERT INTO jobs (tenant_id, project, kind, dedupe_key, payload, run_at, max_attempts,
                      writer_fleet, writer_commit, writer_db)
    VALUES (
      ${input.tenantId}::uuid, ${input.project}, ${input.kind},
      ${input.dedupeKey}, ${JSON.stringify(input.payload ?? {})}::jsonb,
      NOW() + make_interval(secs => ${input.delaySeconds ?? 0}::int),
      ${input.maxAttempts ?? 3}::int,
      ${stamp.writer_fleet}, ${stamp.writer_commit}, ${stamp.writer_db}
    )
    ON CONFLICT (dedupe_key)
      WHERE dedupe_key IS NOT NULL AND status IN ('pending', 'running')
      DO NOTHING
    RETURNING id::text
  `) as Array<{ id: string }>;
  if (inserted.length > 0) return { id: inserted[0].id, created: true };

  const existing = (await db`
    SELECT id::text FROM jobs
    WHERE tenant_id = ${input.tenantId}::uuid
      AND dedupe_key = ${input.dedupeKey}
      AND status IN ('pending', 'running')
  `) as Array<{ id: string }>;
  if (existing.length > 0) return { id: existing[0].id, created: false };
  // The active job finished between the two statements: queue a fresh one.
  if (attempt >= 3) throw new Error(`could not enqueue job ${input.dedupeKey}`);
  return enqueueJob(db, input, attempt + 1);
}

/** Old behaviour: dispatch the pre-queue workflows instead of the wake. */
export function dispatchViaActions(): boolean {
  return process.env.MINIONS_DISPATCH_VIA_ACTIONS === "1";
}

/**
 * Ask Actions to start a worker now. Best-effort: a failure is logged by
 * dispatchTenantWorkflow and otherwise ignored, because the queued job runs
 * at the next dispatcher tick either way.
 */
export async function wakeWorker(): Promise<boolean> {
  return dispatchTenantWorkflow("dispatcher.yml", {});
}
