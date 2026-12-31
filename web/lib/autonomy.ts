/**
 * Autonomy consent (openspec always-busy-crew, task 8): the owner's own
 * opt-in for the crew to merge on its own, per project.
 *
 * It is separate from approving a sprint, off by default, lasts 30 days and
 * then asks again, and can be paused in one click. The rules live in
 * src/minions/autonomy/consent.py; this file reads the same manifest keys and
 * writes the owner's choices. It never decides whether the crew may merge:
 * the worker does, from these same keys plus switches the web app cannot see.
 */

import type { sql as SqlFn } from "./db";
import { saveConsent } from "./settings";

export const CONSENT_DAYS = 30;
export const CONSENT_SCOPE = "low and medium risk changes in this project";

export type ConsentState = "none" | "active" | "expired" | "paused";

export type AutonomyRow = {
  project: string; // slug
  name: string;
  consented_at: string | null;
  expires_at: string | null;
  paused: boolean;
  notifier_verified_at: string | null;
  test_requested_at: string | null;
  test_attempted_at: string | null;
  /** Set when CI went red after a crew merge; only the owner lifts it. */
  frozen_at?: string | null;
  frozen_reason?: string | null;
};

/** Same rule as consent_state() in Python. */
export function consentState(row: AutonomyRow, nowMs: number): ConsentState {
  if (!row.consented_at) return "none";
  if (row.paused) return "paused";
  const exp = row.expires_at ? Date.parse(row.expires_at) : NaN;
  if (!Number.isFinite(exp) || exp <= nowMs) return "expired";
  return "active";
}

export const CONSENT_LINE: Record<ConsentState, string> = {
  none: "Autonomy is off. The crew reviews and reports, and never merges on its own.",
  active: `The crew may merge ${CONSENT_SCOPE}, for ${CONSENT_DAYS} days. You are told about each one.`,
  expired: "Consent ran out. The crew is back to review-only until you renew it.",
  paused: "Paused. The crew still reviews and reports, and does not merge.",
};

/** A test was asked for and has not been tried since. */
export function testPending(row: AutonomyRow): boolean {
  if (!row.test_requested_at) return false;
  if (!row.test_attempted_at) return true;
  return Date.parse(row.test_attempted_at) < Date.parse(row.test_requested_at);
}

export type AutonomyAction =
  | "grant"
  | "withdraw"
  | "pause"
  | "resume"
  | "test_notifier"
  | "lift_freeze";
const ACTIONS: readonly AutonomyAction[] = [
  "grant",
  "withdraw",
  "pause",
  "resume",
  "test_notifier",
  "lift_freeze",
];

export type AutonomyInput = { project: string; action: AutonomyAction };

export function parseAutonomyInput(raw: unknown): AutonomyInput | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  if (typeof r.project !== "string" || !r.project.trim()) return null;
  if (typeof r.action !== "string" || !(ACTIONS as readonly string[]).includes(r.action)) return null;
  return { project: r.project, action: r.action as AutonomyAction };
}

type Sql = ReturnType<typeof SqlFn>;

export async function loadAutonomy(db: Sql, tenantId: string): Promise<AutonomyRow[] | null> {
  try {
    const rows = (await db`
      SELECT tp.project,
             COALESCE(manifest_json->>'name', tp.project) AS name,
             -- Consent lives in the project's settings once saved
             -- (project-settings D4); before that, in the manifest.
             CASE WHEN ps.version IS NOT NULL
                  THEN ps.settings->'permissions'->'consent'->>'consented_at'
                  ELSE manifest_json->>'autonomy_consented_at' END AS consented_at,
             CASE WHEN ps.version IS NOT NULL
                  THEN ps.settings->'permissions'->'consent'->>'expires_at'
                  ELSE manifest_json->>'autonomy_expires_at' END AS expires_at,
             CASE WHEN ps.version IS NOT NULL
                  THEN ps.settings->'permissions'->'consent'->>'paused'
                  ELSE manifest_json->>'autonomy_paused' END AS paused,
             manifest_json->>'notifier_verified_at' AS verified,
             manifest_json->>'notifier_test_requested_at' AS requested,
             manifest_json->>'notifier_test_attempted_at' AS attempted,
             manifest_json->>'autonomy_frozen_at' AS frozen_at,
             manifest_json->>'autonomy_frozen_reason' AS frozen_reason
      FROM tenant_projects tp
      LEFT JOIN project_settings ps
        ON ps.tenant_id = ${tenantId}::uuid
       AND ps.project = COALESCE(tp.manifest_json->>'name', tp.project)
      WHERE tp.tenant_id = ${tenantId}
      ORDER BY tp.created_at
    `) as {
      project: string;
      name: string;
      consented_at: string | null;
      expires_at: string | null;
      paused: string | null;
      verified: string | null;
      requested: string | null;
      attempted: string | null;
      frozen_at: string | null;
      frozen_reason: string | null;
    }[];
    return rows.map((r) => ({
      project: r.project,
      name: r.name,
      consented_at: r.consented_at,
      expires_at: r.expires_at,
      paused: r.paused === "true",
      notifier_verified_at: r.verified,
      test_requested_at: r.requested,
      test_attempted_at: r.attempted,
      frozen_at: r.frozen_at,
      frozen_reason: r.frozen_reason,
    }));
  } catch (err) {
    console.error("[autonomy]", err);
    return null; // unavailable: the card says nothing rather than guess
  }
}

const SUMMARY: Record<Exclude<AutonomyAction, "test_notifier">, string> = {
  grant: `Autonomy consent granted: ${CONSENT_SCOPE}, ${CONSENT_DAYS} days.`,
  withdraw: "Autonomy consent withdrawn.",
  pause: "Autonomy paused.",
  resume: "Autonomy resumed.",
  lift_freeze: "Autonomy freeze lifted by the owner.",
};

/**
 * Save the owner's choice. Only the tenant's own project is touched. Returns
 * whether a row changed; each consent change is also written to the feed with
 * who and when.
 */
export async function saveAutonomy(
  db: Sql,
  tenantId: string,
  input: AutonomyInput,
  by: string | null = null,
): Promise<boolean> {
  let rows: { name: string | null }[] = [];
  const key = { tenant: tenantId, project: input.project };
  if (input.action === "grant") {
    rows = (await db`
      UPDATE tenant_projects SET manifest_json = manifest_json || jsonb_build_object(
        'autonomy_consented_at', to_jsonb(NOW()),
        'autonomy_expires_at', to_jsonb(NOW() + make_interval(days => ${CONSENT_DAYS})),
        'autonomy_paused', false)
      WHERE tenant_id = ${key.tenant} AND project = ${key.project}
      RETURNING manifest_json->>'name' AS name
    `) as { name: string | null }[];
  } else if (input.action === "withdraw") {
    rows = (await db`
      UPDATE tenant_projects SET manifest_json = manifest_json || jsonb_build_object(
        'autonomy_consented_at', NULL::text, 'autonomy_expires_at', NULL::text,
        'autonomy_paused', false)
      WHERE tenant_id = ${key.tenant} AND project = ${key.project}
      RETURNING manifest_json->>'name' AS name
    `) as { name: string | null }[];
  } else if (input.action === "pause") {
    rows = (await db`
      UPDATE tenant_projects SET manifest_json = manifest_json || '{"autonomy_paused": true}'::jsonb
      WHERE tenant_id = ${key.tenant} AND project = ${key.project}
        AND manifest_json->>'autonomy_consented_at' IS NOT NULL
      RETURNING manifest_json->>'name' AS name
    `) as { name: string | null }[];
  } else if (input.action === "resume") {
    rows = (await db`
      UPDATE tenant_projects SET manifest_json = manifest_json || '{"autonomy_paused": false}'::jsonb
      WHERE tenant_id = ${key.tenant} AND project = ${key.project}
      RETURNING manifest_json->>'name' AS name
    `) as { name: string | null }[];
  } else if (input.action === "lift_freeze") {
    rows = (await db`
      UPDATE tenant_projects SET manifest_json = manifest_json || jsonb_build_object(
        'autonomy_frozen_at', NULL::text, 'autonomy_frozen_reason', NULL::text)
      WHERE tenant_id = ${key.tenant} AND project = ${key.project}
        AND manifest_json->>'autonomy_frozen_at' IS NOT NULL
      RETURNING manifest_json->>'name' AS name
    `) as { name: string | null }[];
  } else {
    // The worker sends the test on its next review job and records the result.
    rows = (await db`
      UPDATE tenant_projects SET manifest_json = manifest_json
        || jsonb_build_object('notifier_test_requested_at', to_jsonb(NOW()))
      WHERE tenant_id = ${key.tenant} AND project = ${key.project}
      RETURNING manifest_json->>'name' AS name
    `) as { name: string | null }[];
  }
  if (rows.length === 0) return false;
  if (input.action !== "test_notifier") {
    const name = rows[0].name ?? input.project;
    if (input.action !== "lift_freeze") {
      // The settings are where consent is read from (project-settings D4).
      // The manifest keys above stay written until every reader has moved.
      await saveConsent(db, tenantId, name, input.action, by ?? "owner");
    }
    const payload = { action: input.action, by, summary: SUMMARY[input.action] };
    await db`
      INSERT INTO activity_log (ts, event, project, decision_id, crew, run_id, error, payload, tenant_id)
      VALUES (
        NOW(), 'autonomy_consent_changed', ${name}, '', 'autonomy',
        ${"autonomy-consent-" + tenantId + "-" + name + "-" + Date.now()}, NULL,
        ${JSON.stringify(payload)}::jsonb, ${tenantId}
      )
    `;
  }
  return true;
}
