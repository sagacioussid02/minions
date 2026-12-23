/**
 * Sync a tenant PR's open/merged/closed state from a GitHub App
 * `pull_request` webhook into `engineer_runs` (issue #198).
 *
 * Without this, HQ learned that a crew PR merged only when a Python sweep
 * re-read it from GitHub. The sprint card kept asking the owner to merge
 * a PR that was already merged. The hourly tenant sweep runs the same sync
 * as a backstop in case a delivery is missed.
 */

export type PullRequestEvent = {
  action?: string;
  installation?: { id?: number };
  pull_request?: {
    html_url?: string;
    state?: string;
    merged?: boolean;
    merged_at?: string | null;
  };
};

export type PrStateUpdate = {
  installationId: number;
  prUrl: string;
  prState: "open" | "merged" | "closed";
  mergedAt: string | null;
};

// Only transitions that change open/merged/closed. Edits, label changes,
// review requests and pushes leave the state as it was.
const STATE_ACTIONS = new Set(["closed", "reopened"]);

/** The state change a `pull_request` event carries, or null when it carries none. */
export function prStateUpdateFromEvent(event: PullRequestEvent): PrStateUpdate | null {
  if (!event.action || !STATE_ACTIONS.has(event.action)) return null;
  const pr = event.pull_request;
  const installationId = event.installation?.id;
  if (!pr?.html_url || typeof installationId !== "number") return null;
  const merged = pr.merged === true;
  const prState = merged ? "merged" : pr.state === "closed" ? "closed" : "open";
  return {
    installationId,
    prUrl: pr.html_url,
    prState,
    mergedAt: merged ? (pr.merged_at ?? null) : null,
  };
}

type Sql = (strings: TemplateStringsArray, ...values: unknown[]) => Promise<unknown>;

/**
 * Write the state onto every engineer run that tracks this PR, limited to
 * the tenants that own the sending installation. The payload copy is kept
 * in step with the column because the Python stores read the payload.
 * Returns the number of runs updated.
 */
export async function applyPrStateUpdate(db: Sql, update: PrStateUpdate): Promise<number> {
  const rows = (await db`
    UPDATE engineer_runs er
    SET
      pr_state = ${update.prState},
      payload = er.payload || jsonb_build_object(
        'pr_state', ${update.prState}::text,
        'merged_at', ${update.mergedAt}::timestamptz,
        'last_synced_at', NOW()
      )
    WHERE er.pr_url = ${update.prUrl}
      AND er.tenant_id IN (
        SELECT gi.tenant_id
        FROM tenant_github_installations gi
        WHERE gi.installation_id = ${update.installationId}
      )
    RETURNING er.decision_id
  `) as Array<{ decision_id: string }>;
  return rows.length;
}

/**
 * A review event is a hint, never a fact (review of #602).
 *
 * One delivery cannot say what a PR's review state is: deliveries arrive
 * late, twice or out of order, a reviewer reverses themselves, another
 * reviewer may still be asking for changes, a review can be dismissed, and
 * a new head moves the question. So a delivery writes no review state. It
 * records that a review event arrived (`gh_review_event_at`, display only:
 * "a new review is being read") and pulls the tenant's PR sync forward. The
 * sync reads the whole review list from GitHub and replays it in order
 * (src/minions/review_state.py), and only that writes `gh_review_state`,
 * which is what the repair queue acts on.
 */
export type PullRequestReviewEvent = {
  action?: string;
  installation?: { id?: number };
  pull_request?: { html_url?: string };
};

export type ReviewHint = { installationId: number; prUrl: string };

const REVIEW_ACTIONS = new Set(["submitted", "dismissed", "edited"]);

export function reviewHintFromEvent(event: PullRequestReviewEvent): ReviewHint | null {
  if (!event.action || !REVIEW_ACTIONS.has(event.action)) return null;
  const prUrl = event.pull_request?.html_url;
  const installationId = event.installation?.id;
  if (!prUrl || typeof installationId !== "number") return null;
  return { installationId, prUrl };
}

/** Pins src/minions/jobs/models.py pr_sync_key. */
export function prSyncKey(tenantId: string): string {
  return `${tenantId}:pr_sync`;
}

/**
 * Stamp the hint on the runs tracking the PR and bring each owning tenant's
 * PR sync forward to now. Idempotent: a replayed delivery re-stamps the hint
 * and finds the sync already due. Returns the tenants whose sync was asked for.
 */
export type WriterStamp = { writer_fleet: string | null; writer_commit: string | null; writer_db: string | null };

export async function applyReviewHint(
  db: Sql,
  hint: ReviewHint,
  stamp: WriterStamp = { writer_fleet: null, writer_commit: null, writer_db: null },
): Promise<string[]> {
  const rows = (await db`
    UPDATE engineer_runs er
    SET payload = er.payload || jsonb_build_object('gh_review_event_at', NOW())
    WHERE er.pr_url = ${hint.prUrl}
      AND er.tenant_id IN (
        SELECT gi.tenant_id
        FROM tenant_github_installations gi
        WHERE gi.installation_id = ${hint.installationId}
      )
    RETURNING er.tenant_id::text AS tenant_id
  `) as Array<{ tenant_id: string }>;
  const tenants = [...new Set(rows.map((r) => r.tenant_id))];
  for (const tenantId of tenants) {
    await db`
      INSERT INTO jobs (tenant_id, project, kind, dedupe_key, payload, run_at,
                        writer_fleet, writer_commit, writer_db)
      VALUES (${tenantId}::uuid, NULL, 'pr_sync', ${prSyncKey(tenantId)}, '{}'::jsonb, NOW(),
              ${stamp.writer_fleet}, ${stamp.writer_commit}, ${stamp.writer_db})
      ON CONFLICT (dedupe_key)
        WHERE dedupe_key IS NOT NULL AND status IN ('pending', 'running')
        DO UPDATE SET run_at = LEAST(jobs.run_at, NOW())
    `;
  }
  return tenants;
}
