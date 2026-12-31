/**
 * Reads for a project page (project-direction A3). Every query filters by
 * the workspace's tenant_id. Each section degrades to null on failure, so
 * the page says what it could not load instead of guessing.
 */
import { sql } from "@/lib/db";
import type { Baseline } from "@/lib/baseline";
import { nowAndWaiting, projectSpend } from "@/lib/runs";
import type { RunRow } from "@/lib/run-view";
import type { InProgressInput, MergedPr, ProjectNumbers, Summary } from "@/lib/what-changed";

export type ProjectRef = { slug: string; name: string };

export type ProjectPageData = {
  project: ProjectRef;
  baseline: Baseline | null;
  summary: Summary | null;
  merged: MergedPr[] | null;
  newestMergeAt: string | null;
  inProgress: InProgressInput | null;
  numbers: ProjectNumbers | null;
  /** Running, waiting and queued runs; null when they could not be read. */
  live: RunRow[] | null;
  lastFinishedAt: string | null;
};

const NOT_DRY_RUN = "%[DRY RUN]%";

function iso(v: unknown): string | null {
  if (v === null || v === undefined || v === "") return null;
  const d = v instanceof Date ? v : new Date(String(v));
  return Number.isFinite(d.getTime()) ? d.toISOString() : null;
}

async function safe<T>(f: () => Promise<T>): Promise<T | null> {
  try {
    return await f();
  } catch {
    return null;
  }
}

/** The workspace's projects: onboarded ones, plus any with sprint proposals
 * (the founder's projects live in the org repo, not in tenant_projects). */
export async function projectRefs(tenantId: string): Promise<ProjectRef[]> {
  const db = sql();
  const rows = (await db`
    SELECT project AS slug, COALESCE(manifest_json->>'name', project) AS name
    FROM tenant_projects WHERE tenant_id = ${tenantId}::uuid
    UNION
    SELECT DISTINCT project AS slug, project AS name
    FROM decisions
    WHERE tenant_id = ${tenantId}::uuid AND sprint_number IS NOT NULL
      AND project NOT IN (
        SELECT COALESCE(manifest_json->>'name', project) FROM tenant_projects
        WHERE tenant_id = ${tenantId}::uuid
      )
    ORDER BY name
  `) as ProjectRef[];
  return rows;
}

export async function resolveProject(tenantId: string, slug: string): Promise<ProjectRef | null> {
  const all = await safe(() => projectRefs(tenantId));
  return all?.find((p) => p.slug === slug || p.name === slug) ?? null;
}

export async function loadProjectPage(tenantId: string, project: ProjectRef): Promise<ProjectPageData> {
  const db = sql();
  const name = project.name;

  const baseline = await safe(async () => {
    const rows = (await db`
      SELECT source, captured_at, facts FROM project_baselines
      WHERE tenant_id = ${tenantId}::uuid AND project = ${name}
        -- Only the current repo generation's starting point (migration 0063):
        -- a replaced repo never shows the old repo's snapshot as its start.
        AND generation = COALESCE(
          (SELECT tp.current_generation FROM tenant_projects tp
           WHERE tp.tenant_id = ${tenantId}::uuid AND tp.project = ${name}),
          1
        )
    `) as Array<{ source: Baseline["source"]; captured_at: unknown; facts: Baseline["facts"] }>;
    const r = rows[0];
    return r ? { source: r.source, captured_at: iso(r.captured_at) ?? "", facts: r.facts ?? {} } : null;
  });

  const summary = await safe(async () => {
    const rows = (await db`
      SELECT generated_at, through_merged_at, functional, non_functional, writer
      FROM project_summaries
      WHERE tenant_id = ${tenantId}::uuid AND project = ${name}
    `) as Array<{
      generated_at: unknown;
      through_merged_at: unknown;
      functional: Summary["functional"];
      non_functional: Summary["non_functional"];
      writer: Summary["writer"];
    }>;
    const r = rows[0];
    if (!r) return null;
    return {
      generated_at: iso(r.generated_at) ?? "",
      through_merged_at: iso(r.through_merged_at),
      functional: r.functional ?? [],
      non_functional: r.non_functional ?? [],
      writer: r.writer,
    } satisfies Summary;
  });

  const merged = await safe(async () => {
    const rows = (await db`
      SELECT DISTINCT ON ((payload->>'pr_number')::int)
             (payload->>'pr_number')::int AS number, pr_url AS url,
             payload->>'merged_at' AS merged_at
      FROM engineer_runs
      WHERE tenant_id = ${tenantId}::uuid AND project = ${name}
        AND pr_state = 'merged' AND payload->>'pr_number' IS NOT NULL
      ORDER BY (payload->>'pr_number')::int, payload->>'merged_at' DESC
    `) as Array<{ number: number; url: string | null; merged_at: string | null }>;
    return rows.map((r) => ({ number: Number(r.number), url: r.url, merged_at: iso(r.merged_at) ?? "" }));
  });
  const newestMergeAt =
    merged && merged.length
      ? merged.map((m) => m.merged_at).filter(Boolean).sort().at(-1) ?? null
      : null;

  const inProgress = await safe(async () => {
    const rows = (await db`
      SELECT
        (SELECT COUNT(*)::int FROM engineer_runs
          WHERE tenant_id = ${tenantId}::uuid AND project = ${name}
            AND pr_url IS NOT NULL AND (pr_state IS NULL OR pr_state = 'open')) AS open_prs,
        (SELECT MAX(sprint_number) FROM decisions
          WHERE tenant_id = ${tenantId}::uuid AND project = ${name}
            AND status = 'pending' AND sprint_number IS NOT NULL
            AND COALESCE(payload->>'summary', '') NOT LIKE ${NOT_DRY_RUN}) AS pending_sprint,
        (SELECT MAX(d.sprint_number) FROM decisions d
          WHERE d.tenant_id = ${tenantId}::uuid AND d.project = ${name}
            AND d.status = 'approved' AND d.sprint_number IS NOT NULL
            AND COALESCE(d.payload->>'summary', '') NOT LIKE ${NOT_DRY_RUN}
            AND NOT EXISTS (
              SELECT 1 FROM engineer_runs er
              WHERE er.tenant_id = ${tenantId}::uuid AND er.decision_id = d.id::text
            )) AS approved_not_started
    `) as Array<{ open_prs: number; pending_sprint: number | null; approved_not_started: number | null }>;
    const r = rows[0];
    return {
      open_prs: Number(r?.open_prs ?? 0),
      pending_sprint: r?.pending_sprint ?? null,
      approved_not_started: r?.approved_not_started ?? null,
    } satisfies InProgressInput;
  });

  const numbers = await safe(async () => {
    const rows = (await db`
      SELECT
        (SELECT COUNT(*)::int FROM decisions
          WHERE tenant_id = ${tenantId}::uuid AND project = ${name} AND sprint_number IS NOT NULL
            AND COALESCE(payload->>'summary', '') NOT LIKE ${NOT_DRY_RUN}) AS proposed,
        (SELECT COUNT(*)::int FROM decisions
          WHERE tenant_id = ${tenantId}::uuid AND project = ${name} AND sprint_number IS NOT NULL
            AND status IN ('approved', 'executed')
            AND COALESCE(payload->>'summary', '') NOT LIKE ${NOT_DRY_RUN}) AS approved,
        (SELECT COUNT(*)::int FROM decisions
          WHERE tenant_id = ${tenantId}::uuid AND project = ${name} AND sprint_number IS NOT NULL
            AND status IN ('rejected', 'timed_out')
            AND COALESCE(payload->>'summary', '') NOT LIKE ${NOT_DRY_RUN}) AS held,
        (SELECT COUNT(*)::int FROM questions
          WHERE tenant_id = ${tenantId}::uuid AND project = ${name}) AS questions,
        -- Rows that resolve to this display name (#772 follow-up): above 1,
        -- spend logged under it is a shared aggregate, not this project's.
        (SELECT COUNT(*)::int FROM tenant_projects
          WHERE tenant_id = ${tenantId}::uuid
            AND COALESCE(manifest_json->>'name', project) = ${name}) AS shared_projects
    `) as Array<{ proposed: number; approved: number; held: number; questions: number; shared_projects?: number }>;
    const spend = await projectSpend(tenantId, name);
    const r = rows[0];
    return {
      sprints_proposed: Number(r?.proposed ?? 0),
      sprints_approved: Number(r?.approved ?? 0),
      sprints_held: Number(r?.held ?? 0),
      prs_merged: merged?.length ?? 0,
      questions: Number(r?.questions ?? 0),
      spend_usd: spend.total_usd,
      unattributed_usd: spend.unattributed_usd,
      shared_projects: r?.shared_projects === undefined ? undefined : Number(r.shared_projects),
      recorded_name: name,
    } satisfies ProjectNumbers;
  });

  const now = await safe(() => nowAndWaiting(tenantId, name));

  return {
    project, baseline, summary, merged, newestMergeAt, inProgress, numbers,
    live: now?.live ?? null,
    lastFinishedAt: now?.last_finished_at ?? null,
  };
}
