/**
 * Tenant resolution for the web side (P3 of public-saas-onboarding).
 *
 * `getTenantId()` is the ONLY place the web resolves a Clerk session into an
 * internal tenant id. It creates the tenant row on first sight (idempotent),
 * mirroring the Python `minions.tenants` store + provisioning logic so both
 * sides agree on founder detection and trial defaults.
 *
 * The founder is identified by `MINIONS_FOUNDER_CLERK_ID` and pinned to the
 * fixed `MINIONS_FOUNDER_TENANT_ID` — env only, never hardcoded, so the
 * founder stays swappable and no identity lives in the public repo.
 */

import { cache } from "react";
import { auth } from "@clerk/nextjs/server";
import { cookies } from "next/headers";
import { sql } from "./db";
import { writerStamp } from "./writer-stamp";
import { PREVIEW_COOKIE_NAME, resolvePreviewTenant } from "./preview";

const FOUNDER_PROJECT_CAP = 9999; // founder is cap-exempt
const FOUNDER_COST_CAP_USD = 1_000_000;

export type Tenant = {
  tenant_id: string;
  clerk_user_id: string;
  plan: "free" | "starter" | "pro";
  founder: boolean;
  cost_cap_daily_usd: number;
  project_cap: number;
  trial_expires_at: string | null;
  trial_extensions_used: number;
};

function founderClerkId(): string | null {
  return process.env.MINIONS_FOUNDER_CLERK_ID || null;
}

function founderTenantId(): string | null {
  return process.env.MINIONS_FOUNDER_TENANT_ID || null;
}

export async function getTenantByClerkId(
  clerkUserId: string,
): Promise<Tenant | null> {
  const db = sql();
  const rows = (await db`
    SELECT tenant_id, clerk_user_id, plan, founder, cost_cap_daily_usd,
           project_cap, trial_expires_at, trial_extensions_used
    FROM tenants WHERE clerk_user_id = ${clerkUserId}
    -- Deterministic if duplicate rows ever exist (e.g. one written by the
    -- Python provisioning mirror before the unique constraint): a bare
    -- LIMIT 1 may return a different tenant row per execution, which
    -- renders as two alternating HQ states. Always the same row wins.
    ORDER BY tenant_id ASC
    LIMIT 1
  `) as Tenant[];
  return rows[0] ?? null;
}

async function createTenant(clerkUserId: string): Promise<Tenant> {
  const db = sql();
  const isFounder =
    founderClerkId() !== null && clerkUserId === founderClerkId();

  if (isFounder) {
    const tid = founderTenantId() ?? crypto.randomUUID();
    const stamp = writerStamp();
    const rows = (await db`
      INSERT INTO tenants
        (tenant_id, clerk_user_id, plan, founder, cost_cap_daily_usd, project_cap, trial_expires_at,
         writer_fleet, writer_commit, writer_db)
      VALUES
        (${tid}, ${clerkUserId}, 'pro', true, ${FOUNDER_COST_CAP_USD}, ${FOUNDER_PROJECT_CAP}, NULL,
         ${stamp.writer_fleet}, ${stamp.writer_commit}, ${stamp.writer_db})
      ON CONFLICT (clerk_user_id) DO NOTHING
      RETURNING tenant_id, clerk_user_id, plan, founder, cost_cap_daily_usd,
                project_cap, trial_expires_at, trial_extensions_used
    `) as Tenant[];
    return rows[0] ?? ((await getTenantByClerkId(clerkUserId)) as Tenant);
  }

  // Free tier is a permanent capped sandbox, not a countdown trial — the
  // real limit is the lifetime spend cap on the project's own manifest
  // (see sandboxBudgetUsd in tenant-projects.ts / budget.evaluate() on the
  // Python side), not a clock. project_cap=1: one project, one genuine
  // end-to-end story.
  const stamp = writerStamp();
  const rows = (await db`
    INSERT INTO tenants
      (tenant_id, clerk_user_id, plan, founder, cost_cap_daily_usd, project_cap, trial_expires_at,
       writer_fleet, writer_commit, writer_db)
    VALUES
      (gen_random_uuid(), ${clerkUserId}, 'free', false, 1.0, 1, NULL,
       ${stamp.writer_fleet}, ${stamp.writer_commit}, ${stamp.writer_db})
    ON CONFLICT (clerk_user_id) DO NOTHING
    RETURNING tenant_id, clerk_user_id, plan, founder, cost_cap_daily_usd,
              project_cap, trial_expires_at, trial_extensions_used
  `) as Tenant[];
  return rows[0] ?? ((await getTenantByClerkId(clerkUserId)) as Tenant);
}

export async function getTenantById(tenantId: string): Promise<Tenant | null> {
  const db = sql();
  const rows = (await db`
    SELECT tenant_id, clerk_user_id, plan, founder, cost_cap_daily_usd,
           project_cap, trial_expires_at, trial_extensions_used
    FROM tenants WHERE tenant_id = ${tenantId} LIMIT 1
  `) as Tenant[];
  return rows[0] ?? null;
}

/**
 * The tenant the Clerk session actually belongs to, creating it on first
 * sight. Requires a Clerk session. This is the *session* tenant: preview
 * (below) never changes what this returns, so operator gates and the
 * preview control route check the real identity through here.
 */
export const getSessionTenant = cache(async (): Promise<Tenant> => {
  // cache(): resolved once per request, so the dozens of scoped read queries
  // that call getTenantId() share a single Clerk + tenant lookup.
  const { userId } = await auth();
  if (!userId) {
    throw new Error("getSessionTenant called without an authenticated session");
  }
  return (await getTenantByClerkId(userId)) ?? (await createTenant(userId));
});

export type PreviewState = {
  /** The tenant being previewed (what getCurrentTenant renders as). */
  target: Tenant;
  /** The operator's own tenant (the session identity). */
  session: Tenant;
};

/**
 * The active "View as tenant" preview for this request, or null. The
 * cookie only names a target; the preview is honoured solely when the
 * real session tenant is the founder and the target exists (see
 * resolvePreviewTenant in lib/preview.ts). Returns null — never throws —
 * for signed-out requests, so public pages can ask unconditionally.
 */
export const getPreviewState = cache(async (): Promise<PreviewState | null> => {
  const { userId } = await auth();
  if (!userId) return null;
  const cookieTenantId = (await cookies()).get(PREVIEW_COOKIE_NAME)?.value;
  if (!cookieTenantId) return null;
  const session = await getSessionTenant();
  const target = await getTenantById(cookieTenantId);
  const resolved = resolvePreviewTenant(session, cookieTenantId, target);
  return resolved ? { target: resolved, session } : null;
});

/**
 * The effective tenant for this request: the preview target while the
 * operator is previewing one, otherwise the session tenant. Every scoped
 * read in the app resolves through here, which is what makes preview
 * render exactly the tenant's HQ — and why the middleware's write block
 * (lib/preview.ts) is load-bearing: mutations must never ride it.
 */
export const getCurrentTenant = cache(async (): Promise<Tenant> => {
  const preview = await getPreviewState();
  if (preview) return preview.target;
  return getSessionTenant();
});

export type TenantPreviewListing = Tenant & {
  project_names: string[];
  project_count: number;
};

/**
 * Every tenant the operator could preview (all but the founder's own),
 * labelled by their project names. Operator-only by construction: the
 * sole caller is the founder-gated /admin/tenants page, and the preview
 * itself re-validates the founder on every request regardless.
 */
export async function listTenantsForPreview(): Promise<TenantPreviewListing[]> {
  const db = sql();
  const rows = (await db`
    SELECT t.tenant_id, t.clerk_user_id, t.plan, t.founder,
           t.cost_cap_daily_usd, t.project_cap, t.trial_expires_at,
           t.trial_extensions_used,
           COALESCE(array_agg(p.name) FILTER (WHERE p.name IS NOT NULL), '{}') AS project_names,
           count(p.project)::int AS project_count
    FROM tenants t
    LEFT JOIN (
      SELECT tenant_id, project, manifest_json->>'name' AS name
      FROM tenant_projects
    ) p ON p.tenant_id = t.tenant_id
    WHERE t.founder = false
    GROUP BY t.tenant_id
    ORDER BY t.tenant_id
  `) as TenantPreviewListing[];
  return rows;
}

/**
 * The only way an API route or server component obtains the current tenant id.
 */
export async function getTenantId(): Promise<string> {
  return (await getCurrentTenant()).tenant_id;
}
