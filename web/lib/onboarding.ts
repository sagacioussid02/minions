/**
 * Onboarding wizard state (P6 of public-saas-onboarding; onboarding-v2).
 *
 * Backed by the `tenant_onboarding` table. The wizard is checkpointable:
 * `step` records the furthest screen reached, `payload` accumulates answers.
 * A tenant with no row is treated as "repos" (start of the wizard); the
 * founder is seeded `complete` so they never enter it.
 *
 * onboarding-v2 D1/D2: the steps are repos → projects → storage → team →
 * permissions → about. A step is only shown once the task that builds it is
 * in (`ENABLED_STEPS`; team since team-presets task 6); its rank is fixed from the start so rows written
 * today keep their place. Rows from before v2 say `manifest` or `dossier`;
 * they are read as `projects` and `about` (no data migration).
 */

import { sql } from "./db";
import { writerStamp } from "./writer-stamp";

export const ONBOARDING_STEPS = [
  "repos",
  "projects",
  "storage",
  "team",
  "permissions",
  "about",
] as const;
export type WizardStep = (typeof ONBOARDING_STEPS)[number];
export type OnboardingStep = WizardStep | "complete";

/**
 * Wizard progress is monotonic (#392): a step only ever moves forward.
 * The GitHub App's Setup URL fires on every installation *update*
 * (`setup_on_update`), so an onboarded tenant who adds a repo to the
 * installation lands back on /onboard — recording that visit must never
 * send a `complete` tenant back to "repos" and lock them out of HQ.
 */
export const STEP_RANK: Record<OnboardingStep, number> = {
  repos: 0,
  projects: 1,
  storage: 2,
  team: 3,
  permissions: 4,
  about: 5,
  complete: 9,
};

/** Step names written before onboarding-v2. */
export const LEGACY_STEPS: Record<string, OnboardingStep> = {
  manifest: "projects",
  dossier: "about",
};

/** The steps shown today. Team is on since `team-presets` task 6. */
export const ENABLED_STEPS: readonly WizardStep[] = [
  "repos",
  "projects",
  "storage",
  "team",
  "permissions",
  "about",
];

/**
 * Rank of every value the `step` column may hold, legacy names included.
 * The SQL guard in `saveOnboardingStep` reads this same table (passed as a
 * parameter), so the two can never drift.
 */
export const SQL_RANKS: Record<string, number> = {
  ...STEP_RANK,
  ...Object.fromEntries(Object.entries(LEGACY_STEPS).map(([k, v]) => [k, STEP_RANK[v]])),
};

export function normalizeStep(raw: unknown): OnboardingStep {
  const s = String(raw ?? "");
  if (s in STEP_RANK) return s as OnboardingStep;
  return LEGACY_STEPS[s] ?? "repos";
}

export function furthestStep(current: OnboardingStep, next: OnboardingStep): OnboardingStep {
  return STEP_RANK[next] >= STEP_RANK[current] ? next : current;
}

/** The first shown step after `current`, or `complete` after the last. */
export function nextStep(current: OnboardingStep): OnboardingStep {
  const after = ENABLED_STEPS.find((s) => STEP_RANK[s] > STEP_RANK[current]);
  return after ?? "complete";
}

/**
 * The step to show: an earlier, shown step the owner asked to look at
 * (`?view=`), else the furthest one. Viewing never changes `step`.
 */
export function viewStep(furthest: OnboardingStep, requested: unknown): OnboardingStep {
  const r = String(requested ?? "") as WizardStep;
  if (
    furthest !== "complete" &&
    ENABLED_STEPS.includes(r) &&
    STEP_RANK[r] <= STEP_RANK[furthest]
  ) {
    return r;
  }
  return furthest;
}

/** Saved answers of one project for one step (onboarding-v2 D2). */
export function projectAnswers<T = Record<string, unknown>>(
  payload: Record<string, unknown>,
  slug: string,
  step: WizardStep,
): T | undefined {
  const projects = payload.projects as Record<string, Record<string, unknown>> | undefined;
  return projects?.[slug]?.[step] as T | undefined;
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
  `) as { step: string; payload: Record<string, unknown> }[];
  const row = rows[0];
  return row ? { step: normalizeStep(row.step), payload: row.payload ?? {} } : { step: "repos", payload: {} };
}

export async function isOnboardingComplete(tenantId: string): Promise<boolean> {
  return (await getOnboarding(tenantId)).step === "complete";
}

/**
 * Upsert the tenant's step + merge payload. Payload is shallow-merged so each
 * step can save its slice without clobbering earlier answers. The step is
 * monotonic (see furthestStep): the rank comparison reads `SQL_RANKS`, so no
 * caller — wizard route, save-step API, or the Setup-URL return — can move a
 * tenant backwards, while the payload still merges.
 */
export async function saveOnboardingStep(
  tenantId: string,
  step: OnboardingStep,
  payload: Record<string, unknown> = {},
): Promise<void> {
  const db = sql();
  const ranks = JSON.stringify(SQL_RANKS);
  const stamp = writerStamp();
  await db`
    INSERT INTO tenant_onboarding (tenant_id, step, payload, updated_at, writer_fleet, writer_commit, writer_db)
    VALUES (${tenantId}, ${step}, ${JSON.stringify(payload)}::jsonb, NOW(),
            ${stamp.writer_fleet}, ${stamp.writer_commit}, ${stamp.writer_db})
    ON CONFLICT (tenant_id) DO UPDATE SET
      writer_fleet = EXCLUDED.writer_fleet,
      writer_commit = EXCLUDED.writer_commit,
      writer_db = EXCLUDED.writer_db,
      step = CASE
        WHEN COALESCE((${ranks}::jsonb ->> EXCLUDED.step)::int, 0)
             >= COALESCE((${ranks}::jsonb ->> tenant_onboarding.step)::int, 0)
        THEN EXCLUDED.step
        ELSE tenant_onboarding.step
      END,
      payload = tenant_onboarding.payload || EXCLUDED.payload,
      updated_at = NOW()
  `;
}

/**
 * Save one project's answers for one step at `payload.projects.<slug>.<step>`
 * (onboarding-v2 D2), leaving every other project's answers untouched.
 */
export async function saveProjectAnswers(
  tenantId: string,
  slug: string,
  step: WizardStep | "completion" | "goal_recovery",
  answers: Record<string, unknown>,
): Promise<void> {
  const db = sql();
  const slice = JSON.stringify({ [step]: answers });
  const stamp = writerStamp();
  await db`
    INSERT INTO tenant_onboarding (tenant_id, step, payload, updated_at, writer_fleet, writer_commit, writer_db)
    VALUES (${tenantId}, 'repos',
            jsonb_build_object('projects', jsonb_build_object(${slug}::text, ${slice}::jsonb)),
            NOW(), ${stamp.writer_fleet}, ${stamp.writer_commit}, ${stamp.writer_db})
    ON CONFLICT (tenant_id) DO UPDATE SET
      writer_fleet = EXCLUDED.writer_fleet,
      writer_commit = EXCLUDED.writer_commit,
      writer_db = EXCLUDED.writer_db,
      payload = jsonb_set(
        tenant_onboarding.payload,
        '{projects}',
        COALESCE(tenant_onboarding.payload->'projects', '{}'::jsonb)
          || jsonb_build_object(
               ${slug}::text,
               COALESCE(tenant_onboarding.payload->'projects'->${slug}, '{}'::jsonb)
                 || ${slice}::jsonb
             )
      ),
      updated_at = NOW()
  `;
}

/** Capture the exact draft this manual save can resolve. */
export async function onboardingGoalWarningRevision(tenantId: string, slug: string): Promise<string | null> {
  const { payload } = await getOnboarding(tenantId);
  const projects = payload.projects as Record<string, { goal_recovery?: { revision?: string } }> | undefined;
  return projects?.[slug]?.goal_recovery?.revision ?? null;
}

export async function clearOnboardingGoalWarning(tenantId: string, slug: string, revision: string): Promise<void> {
  const db = sql();
  await db`
    UPDATE tenant_onboarding
    SET payload = payload #- ARRAY['projects', ${slug}::text, 'goal_recovery']
    WHERE tenant_id = ${tenantId}
      AND payload->'projects'->${slug}->'goal_recovery'->>'revision' = ${revision}
  `;
}
