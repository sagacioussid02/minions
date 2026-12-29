/**
 * Operator write paths. Each function mutates Postgres directly through
 * the same connection the read queries use. Called only from POST route
 * handlers — never from React components.
 */

import { sql } from "./db";
import { getTenantId } from "./tenant";
import { writerStamp } from "./writer-stamp";

/**
 * Approve a pending decision owned by the caller's tenant. Returns false
 * when no row changed: the id is unknown, belongs to another tenant, or the
 * decision is no longer pending (a rejected or executed decision must not
 * be re-opened from the console).
 */
export async function approveDecision(
  decisionId: string,
  reason?: string,
): Promise<boolean> {
  const s = sql();
  const tid = await getTenantId();
  const stamp = writerStamp();
  const rows = (await s`
    UPDATE decisions
    SET status = 'approved', resolved_at = NOW(),
      payload = jsonb_set(jsonb_set(payload, '{status}', '"approved"'::jsonb),
        '{resolved_reason}', to_jsonb(${reason ?? "approved via operator console"}::text)),
      writer_fleet = ${stamp.writer_fleet}, writer_commit = ${stamp.writer_commit},
      writer_db = ${stamp.writer_db}
    WHERE id = ${decisionId}::uuid
      AND tenant_id = ${tid}
      AND status = 'pending'
    RETURNING id
  `) as Array<{ id: string }>;
  return rows.length > 0;
}

/**
 * Reject a pending decision owned by the caller's tenant. Returns false
 * when no row changed: the id is unknown, belongs to another tenant, or the
 * decision is no longer pending (a rejected or executed decision must not
 * be re-opened from the console).
 */
export async function rejectDecision(
  decisionId: string,
  reason?: string,
): Promise<boolean> {
  const s = sql();
  const tid = await getTenantId();
  const stamp = writerStamp();
  const rows = (await s`
    UPDATE decisions
    SET status = 'rejected', resolved_at = NOW(),
      payload = jsonb_set(jsonb_set(payload, '{status}', '"rejected"'::jsonb),
        '{resolved_reason}', to_jsonb(${reason ?? "rejected via operator console"}::text)),
      writer_fleet = ${stamp.writer_fleet}, writer_commit = ${stamp.writer_commit},
      writer_db = ${stamp.writer_db}
    WHERE id = ${decisionId}::uuid
      AND tenant_id = ${tid}
      AND status = 'pending'
    RETURNING id
  `) as Array<{ id: string }>;
  return rows.length > 0;
}

/**
 * Record whether the engineer run for a just-approved tenant decision was
 * dispatched (issue #197). A failed dispatch used to show a warning once
 * and then nothing. The card now reads this state until the run happens,
 * and the hourly tenant sweep picks the decision up either way. The
 * Python Decision model keeps unknown payload keys, so later re-saves
 * preserve it.
 */
export async function recordEngineerDispatch(
  decisionId: string,
  dispatched: boolean,
): Promise<void> {
  const s = sql();
  const tid = await getTenantId();
  await s`
    UPDATE decisions
    SET payload = jsonb_set(
      payload,
      '{engineer_dispatch}',
      jsonb_build_object(
        'status', ${dispatched ? "dispatched" : "failed"}::text,
        'at', to_jsonb(NOW())
      )
    )
    WHERE id = ${decisionId}::uuid
      AND tenant_id = ${tid}
  `;
}

/**
 * Pre-flight check for the auto-merge button: load the Decision row from
 * Postgres and confirm the same conditions the SprintCard computed
 * client-side. Mirrors `can_auto_merge` so a malicious or stale POST can't
 * bypass it.
 */
export async function loadMergeContext(decisionId: string): Promise<{
  ok: boolean;
  reason?: string;
  project?: string;
  pr_number?: number;
  pr_url?: string;
}> {
  const s = sql();
  const tid = await getTenantId();
  const rows = (await s`
    SELECT
      d.project,
      d.status,
      d.risk,
      er.pr_url,
      (er.payload->>'pr_number')::int AS pr_number,
      er.payload->>'ci_conclusion' AS ci_conclusion,
      er.payload->>'gh_review_state' AS gh_review_state,
      er.payload->>'review_status' AS review_status,
      er.pr_state
    FROM decisions d
    LEFT JOIN engineer_runs er ON er.decision_id = d.id::text AND er.tenant_id = ${tid}
    WHERE d.id = ${decisionId}::uuid
      AND d.tenant_id = ${tid}
    LIMIT 1
  `) as Array<{
    project: string;
    status: string;
    risk: string;
    pr_url: string | null;
    pr_number: number | null;
    ci_conclusion: string | null;
    gh_review_state: string | null;
    review_status: string | null;
    pr_state: string | null;
  }>;
  if (rows.length === 0) return { ok: false, reason: "decision not found" };
  const r = rows[0];
  if (r.status !== "executed") return { ok: false, reason: `status is ${r.status}, not executed` };
  if (r.risk !== "low") return { ok: false, reason: `risk is ${r.risk}, not low` };
  if (r.ci_conclusion !== "success")
    return { ok: false, reason: `ci is ${r.ci_conclusion ?? "unknown"}, not success` };
  // Review of #602: a standing request for changes blocks the merge here too.
  if (r.gh_review_state === "changes_requested")
    return { ok: false, reason: "a reviewer on GitHub has requested changes" };
  if (r.review_status === "changes_requested")
    return { ok: false, reason: "a crew reviewer has requested changes" };
  if (!r.pr_number || !r.pr_url) return { ok: false, reason: "no associated PR" };
  if (r.pr_state === "merged") return { ok: false, reason: "already merged" };
  return {
    ok: true,
    project: r.project,
    pr_number: r.pr_number,
    pr_url: r.pr_url,
  };
}

/**
 * Merge a PR via GitHub's API. The Python agent client deliberately has
 * NO merge method; the operator console is allowed to merge because the
 * decision to do so is a human action, gated by `loadMergeContext`.
 *
 * Returns the GitHub merge response or throws.
 */
export async function mergePullRequest(args: {
  prUrl: string;
  prNumber: number;
}): Promise<{ sha: string; merged: boolean }> {
  const token = process.env.MINIONS_GH_PAT;
  if (!token) {
    throw new Error("MINIONS_GH_PAT is not set in web/.env.local; cannot merge");
  }
  // Parse owner/repo from the PR URL: https://github.com/owner/repo/pull/N
  const m = /github\.com\/([^/]+)\/([^/]+)\/pull\//.exec(args.prUrl);
  if (!m) throw new Error(`unparseable PR URL: ${args.prUrl}`);
  const [, owner, repo] = m;

  const res = await fetch(
    `https://api.github.com/repos/${owner}/${repo}/pulls/${args.prNumber}/merge`,
    {
      method: "PUT",
      headers: {
        Authorization: `Bearer ${token}`,
        Accept: "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "Content-Type": "application/json",
      },
      body: JSON.stringify({ merge_method: "squash" }),
    },
  );
  if (!res.ok) {
    const text = await res.text();
    throw new Error(`GitHub merge ${res.status}: ${summarizeGitHubError(text)}`);
  }
  const body = (await res.json()) as { sha: string; merged: boolean };

  // Persist the merged state locally so the board reflects it without
  // waiting for the daily PR sync to run.
  const s = sql();
  const tid = await getTenantId();
  await s`
    UPDATE engineer_runs
    SET pr_state = 'merged',
        payload = jsonb_set(payload, '{pr_state}', '"merged"'::jsonb)
    WHERE pr_url = ${args.prUrl}
      AND tenant_id = ${tid}
  `;
  return body;
}

function summarizeGitHubError(text: string): string {
  try {
    const body = JSON.parse(text) as { message?: string; errors?: unknown };
    if (body.message) return body.message;
  } catch {
    // Fall through to the raw text preview.
  }
  return text.slice(0, 200);
}
