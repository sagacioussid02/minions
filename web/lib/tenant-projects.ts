/**
 * tenant_projects read/write (P7). The per-tenant equivalent of
 * projects/*.yaml; manifest_json is shaped like the Python `Manifest` model
 * so the cron's load_tenant_manifests() can Manifest.model_validate it at
 * go-live.
 */

import { sql } from "./db";
import { writerStamp } from "./writer-stamp";

export async function countProjects(tenantId: string): Promise<number> {
  const db = sql();
  const rows = (await db`
    SELECT count(*)::int AS n FROM tenant_projects WHERE tenant_id = ${tenantId}
  `) as { n: number }[];
  return rows[0]?.n ?? 0;
}

/**
 * Would saving these projects take the tenant over its cap? Only projects that
 * are not already connected count: re-saving one the tenant already has (the
 * wizard re-entered, or a retry after a partial save) updates it, it does not
 * add one (#392). The cap is for adding, not for finishing setup.
 */
export function exceedsProjectCap(
  existingSlugs: readonly string[],
  submittedSlugs: readonly string[],
  cap: number,
): boolean {
  const have = new Set(existingSlugs);
  const added = new Set(submittedSlugs.filter((s) => !have.has(s)));
  return have.size + added.size > cap;
}

export type TenantProjectSummary = { project: string; name: string; description: string };

/** Project slugs + display names for the dossier step (Step C). */
export async function listProjects(tenantId: string): Promise<TenantProjectSummary[]> {
  const db = sql();
  // manifest_json->>'name'/'description' can be NULL if those keys are ever
  // missing (defensive — buildManifest() always sets them today); normalize
  // here so callers get real strings instead of a type that lies about it.
  const rows = (await db`
    SELECT project, manifest_json->>'name' AS name, manifest_json->>'description' AS description
    FROM tenant_projects WHERE tenant_id = ${tenantId} ORDER BY created_at
  `) as { project: string; name: string | null; description: string | null }[];
  return rows.map((r) => ({
    project: r.project,
    name: r.name ?? r.project,
    description: r.description ?? "",
  }));
}

export async function createProject(
  tenantId: string,
  project: string,
  manifest: Record<string, unknown>,
): Promise<void> {
  const db = sql();
  const stamp = writerStamp();
  await db`
    INSERT INTO tenant_projects (tenant_id, project, manifest_json, writer_fleet, writer_commit, writer_db)
    VALUES (${tenantId}, ${project}, ${JSON.stringify(manifest)}::jsonb,
            ${stamp.writer_fleet}, ${stamp.writer_commit}, ${stamp.writer_db})
    ON CONFLICT (tenant_id, project) DO UPDATE SET
      writer_fleet = EXCLUDED.writer_fleet,
      writer_commit = EXCLUDED.writer_commit,
      writer_db = EXCLUDED.writer_db,
      manifest_json =
      CASE WHEN tenant_projects.manifest_json ? 'planning_guidance'
        THEN jsonb_set(
          EXCLUDED.manifest_json,
          '{planning_guidance}',
          tenant_projects.manifest_json->'planning_guidance'
        )
        ELSE EXCLUDED.manifest_json
      END
  `;
}

/**
 * Free-tier lifetime cap per project, shared with the onboarding Step B
 * route. $2 lasted about one sprint in the Dec 23 first-user test; $5
 * gives a tester roughly two.
 */
export const SANDBOX_LIFETIME_BUDGET_USD = 5.0;

/** URL slug for a project display name (same rule as the onboarding route). */
export function slugifyProjectName(s: string): string {
  return s
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "");
}

/**
 * Web-side mirror of the required shape of the Python `Manifest` model
 * (src/minions/models/manifest.py), plus two write-side sanity rules the
 * model leaves open (non-empty name/owner, positive budgets — a project
 * with a zero budget or no owner is a broken entry even if it parses).
 * The worker silently SKIPS a tenant project whose manifest_json fails
 * Manifest.model_validate (issue #269), so a manifest that does not
 * satisfy this check must never be written.
 * Returns a human-readable problem, or null when the manifest is valid.
 */
export function validateManifestShape(manifest: Record<string, unknown>): string | null {
  const isNonEmptyString = (v: unknown): v is string =>
    typeof v === "string" && v.trim().length > 0;
  const isPositiveNumber = (v: unknown): v is number =>
    typeof v === "number" && Number.isFinite(v) && v > 0;

  if (!isNonEmptyString(manifest.name)) return "manifest.name must be a non-empty string";
  if (typeof manifest.description !== "string")
    return "manifest.description must be a string";
  const source = manifest.source as Record<string, unknown> | undefined;
  if (!source || typeof source !== "object") return "manifest.source is required";
  if (source.kind !== "github") return 'manifest.source.kind must be "github"';
  if (!isNonEmptyString(source.repo) || !/^[^/\s]+\/[^/\s]+$/.test(source.repo))
    return "manifest.source.repo must look like owner/repo";
  if (!isNonEmptyString(source.default_branch))
    return "manifest.source.default_branch must be a non-empty string";
  if (!isPositiveNumber(manifest.weekly_budget_usd))
    return "manifest.weekly_budget_usd must be a positive number";
  if (!isPositiveNumber(manifest.monthly_budget_usd))
    return "manifest.monthly_budget_usd must be a positive number";
  if (!isNonEmptyString(manifest.owner)) return "manifest.owner must be a non-empty string";
  for (const key of ["planning_cadence_hours", "scrum_cadence_hours"] as const) {
    const v = manifest[key];
    if (v !== undefined && (!Number.isInteger(v) || (v as number) < 1 || (v as number) > 720))
      return `manifest.${key} must be an integer within 1..720`;
  }
  if (
    manifest.sandbox_budget_usd !== undefined &&
    !isPositiveNumber(manifest.sandbox_budget_usd)
  )
    return "manifest.sandbox_budget_usd must be a positive number when set";
  return null;
}

export class ManifestValidationError extends Error {}

/**
 * createProject with the validation gate in front of it: an invalid
 * manifest throws BEFORE any database write, so a bad entry cannot be
 * written (issue #269's silent-drop failure starts with a bad write).
 */
export async function createProjectValidated(
  tenantId: string,
  project: string,
  manifest: Record<string, unknown>,
): Promise<void> {
  const problem = validateManifestShape(manifest);
  if (problem) throw new ManifestValidationError(problem);
  await createProject(tenantId, project, manifest);
}

export type ProjectConnection = {
  project: string;
  name: string;
  repo: string;
  weeklyBudgetUsd: number | null;
  monthlyBudgetUsd: number | null;
};

/** Existing projects with their source repo + budgets (add-project flow). */
export async function listProjectConnections(
  tenantId: string,
): Promise<ProjectConnection[]> {
  const db = sql();
  const rows = (await db`
    SELECT project,
           manifest_json->>'name' AS name,
           manifest_json->'source'->>'repo' AS repo,
           (manifest_json->>'weekly_budget_usd')::float AS weekly_budget_usd,
           (manifest_json->>'monthly_budget_usd')::float AS monthly_budget_usd
    FROM tenant_projects WHERE tenant_id = ${tenantId} ORDER BY created_at
  `) as {
    project: string;
    name: string | null;
    repo: string | null;
    weekly_budget_usd: number | null;
    monthly_budget_usd: number | null;
  }[];
  return rows.map((r) => ({
    project: r.project,
    name: r.name ?? r.project,
    repo: r.repo ?? "",
    weeklyBudgetUsd: r.weekly_budget_usd,
    monthlyBudgetUsd: r.monthly_budget_usd,
  }));
}

/** Minimal structural view of an installation repo (avoids a runtime import). */
export type InstallationRepoLike = { full_name: string; default_branch: string };

export type AddProjectPlan =
  | { ok: true; slug: string; manifest: Record<string, unknown> }
  | {
      ok: false;
      error:
        | "repo_not_in_installation"
        | "already_connected"
        | "project_cap_reached"
        | "name_required"
        | "invalid_manifest";
      detail?: string;
    };

/**
 * Pure planner for the add-project flow (#390). Decides — from the tenant's
 * plan/cap, its existing connections, and the repos the GitHub App
 * installation can ACTUALLY access (fetched server-side, never the
 * client's word) — whether a repo may be connected, and builds the new
 * project's manifest through buildManifest. Pure: inputs are never mutated
 * and existing projects are never touched.
 *
 * Defaults inherited from the tenant: budgets come from the tenant's first
 * existing project (else the onboarding defaults 25/100); cadence is the
 * Manifest model's own default (weekly) — nothing is written for it; the
 * free plan's lifetime sandbox cap matches onboarding. The manifest
 * carries NO autonomy keys, so consentState() reads "none": autonomy is
 * OFF for the new project no matter what the tenant's other projects have.
 */
export function planAddProject(input: {
  plan: "free" | "starter" | "pro";
  projectCap: number;
  connections: ProjectConnection[];
  installationRepos: InstallationRepoLike[];
  repoFullName: string;
  name?: string;
  description?: string;
  goal?: string;
  pocMeans?: string;
  owner: string;
}): AddProjectPlan {
  const repo = input.installationRepos.find((r) => r.full_name === input.repoFullName);
  if (!repo) return { ok: false, error: "repo_not_in_installation" };
  if (input.connections.some((c) => c.repo === input.repoFullName))
    return { ok: false, error: "already_connected" };
  if (input.connections.length >= input.projectCap)
    return { ok: false, error: "project_cap_reached" };

  const name = (input.name ?? "").trim() || repo.full_name.split("/")[1] || repo.full_name;
  if (!name) return { ok: false, error: "name_required" };

  // Slug from the display name; on a collision with a DIFFERENT repo's
  // project, suffix deterministically (-2, -3, ...) rather than failing.
  const taken = new Set(input.connections.map((c) => c.project));
  let slug = slugifyProjectName(name);
  if (!slug) return { ok: false, error: "name_required" };
  for (let n = 2; taken.has(slug); n++) slug = `${slugifyProjectName(name)}-${n}`;

  const first = input.connections[0];
  const manifest = buildManifest({
    name,
    description: (input.description ?? "").trim() || `The ${name} project.`,
    repoFullName: repo.full_name,
    defaultBranch: repo.default_branch || "main",
    weeklyBudgetUsd: first?.weeklyBudgetUsd ?? 25,
    monthlyBudgetUsd: first?.monthlyBudgetUsd ?? 100,
    owner: input.owner,
    sandboxBudgetUsd:
      input.plan === "free" ? SANDBOX_LIFETIME_BUDGET_USD : undefined,
    brief: { goal: input.goal, poc_means: input.pocMeans },
  });

  const problem = validateManifestShape(manifest);
  if (problem) return { ok: false, error: "invalid_manifest", detail: problem };
  return { ok: true, slug, manifest };
}

/** A repo the user picked in Step A, carried in onboarding payload. */
export type PickedRepo = { full_name: string; default_branch: string };

/** Build a Manifest-shaped dict from the Step B form for one project. */
export function buildManifest(input: {
  name: string;
  description: string;
  repoFullName: string;
  defaultBranch: string;
  weeklyBudgetUsd: number;
  monthlyBudgetUsd: number;
  owner: string;
  /** Lifetime (never-resetting) spend cap — set only for free-tier sandbox
   * tenants. See budget.evaluate() on the Python side. */
  sandboxBudgetUsd?: number;
  /** The owner's own words about a fresh project (optional). */
  brief?: { goal?: string; poc_means?: string };
}): Record<string, unknown> {
  const goal = input.brief?.goal?.trim().slice(0, 600) ?? "";
  const pocMeans = input.brief?.poc_means?.trim().slice(0, 600) ?? "";
  return {
    name: input.name,
    description: input.description,
    source: {
      kind: "github",
      repo: input.repoFullName,
      default_branch: input.defaultBranch,
    },
    weekly_budget_usd: input.weeklyBudgetUsd,
    monthly_budget_usd: input.monthlyBudgetUsd,
    owner: input.owner,
    // Only projects onboarded from here on can enter launch mode; existing
    // projects never get this key (openspec always-busy-crew, stage-and-launch).
    launch_eligible: true,
    // Silence is not approval for a new project: no item goes ahead on a timeout.
    initiative: { default_yes_enabled: false },
    ...(goal || pocMeans ? { launch_brief: { goal, poc_means: pocMeans } } : {}),
    ...(input.sandboxBudgetUsd !== undefined
      ? { sandbox_budget_usd: input.sandboxBudgetUsd }
      : {}),
  };
}
