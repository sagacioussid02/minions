/**
 * Onboarding wizard state (P6 of public-saas-onboarding).
 *
 * Backed by the `tenant_onboarding` table. The wizard is checkpointable:
 * `step` records the furthest screen reached, `payload` accumulates answers.
 * A tenant with no row is treated as "repos" (start of the wizard); the
 * founder is seeded `complete` so they never enter it.
 */

import { sql } from "./db";

export const ONBOARDING_STEPS = ["repos", "manifest", "dossier"] as const;
export type OnboardingStep = (typeof ONBOARDING_STEPS)[number] | "complete";

/**
 * Wizard progress is monotonic (#392): a step only ever moves forward.
 * The GitHub App's Setup URL fires on every installation *update*
 * (`setup_on_update`), so an onboarded tenant who adds a repo to the
 * installation lands back on /onboard — recording that visit must never
 * send a `complete` tenant back to "repos" and lock them out of HQ.
 */
const STEP_RANK: Record<OnboardingStep, number> = {
  repos: 0,
  manifest: 1,
  dossier: 2,
  complete: 3,
};

export function furthestStep(
  current: OnboardingStep,
  next: OnboardingStep,
): OnboardingStep {
  return STEP_RANK[next] >= STEP_RANK[current] ? next : current;
}

type OnboardingRow = {
  step: OnboardingStep;
  payload: Record<string, unknown>;
};

/** Current step for a tenant. No row → "repos" (wizard not started). */
export async function getOnboarding(tenantId: string): Promise<OnboardingRow> {
  const db = sql();
  const rows = (await db`
    SELECT step, payload FROM tenant_onboarding WHERE tenant_id = ${tenantId} LIMIT 1
  `) as OnboardingRow[];
  return rows[0] ?? { step: "repos", payload: {} };
}

export async function isOnboardingComplete(tenantId: string): Promise<boolean> {
  return (await getOnboarding(tenantId)).step === "complete";
}

/**
 * Upsert the tenant's step + merge payload. Payload is shallow-merged so each
 * step can save its slice without clobbering earlier answers. The step is
 * monotonic (see furthestStep): the CASE below mirrors STEP_RANK so no
 * caller — wizard route, save-step API, or the Setup-URL return — can move
 * a tenant backwards, while the payload still merges.
 */
export async function saveOnboardingStep(
  tenantId: string,
  step: OnboardingStep,
  payload: Record<string, unknown> = {},
): Promise<void> {
  const db = sql();
  await db`
    INSERT INTO tenant_onboarding (tenant_id, step, payload, updated_at)
    VALUES (${tenantId}, ${step}, ${JSON.stringify(payload)}::jsonb, NOW())
    ON CONFLICT (tenant_id) DO UPDATE SET
      step = CASE
        WHEN (CASE EXCLUDED.step
                WHEN 'repos' THEN 0
                WHEN 'manifest' THEN 1
                WHEN 'dossier' THEN 2
                WHEN 'complete' THEN 3
                ELSE 0 END)
             >= (CASE tenant_onboarding.step
                WHEN 'repos' THEN 0
                WHEN 'manifest' THEN 1
                WHEN 'dossier' THEN 2
                WHEN 'complete' THEN 3
                ELSE 0 END)
        THEN EXCLUDED.step
        ELSE tenant_onboarding.step
      END,
      payload = tenant_onboarding.payload || EXCLUDED.payload,
      updated_at = NOW()
  `;
}
