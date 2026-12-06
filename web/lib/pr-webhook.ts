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
