/**
 * Launch setup (openspec always-busy-crew, task 4): a launch project's stage,
 * the evidence behind it, and its launch brief.
 *
 * The classifier is Python (src/minions/launch/stage.py) and runs once, before
 * the first plan. This file only reads what it recorded and writes the owner's
 * answers. The owner's stage is final: `stage_source: "owner"` is never
 * replaced by a classification.
 */

import type { sql as SqlFn } from "./db";

export type Stage = "fresh" | "poc_ready" | "unknown";
export const STAGES: readonly Stage[] = ["fresh", "poc_ready", "unknown"];

export const STAGE_LABEL: Record<Stage, string> = {
  fresh: "A fresh start",
  poc_ready: "Ready for a POC push",
  unknown: "Not clear yet",
};

export type EvidenceItem = { signal: string; met: boolean; detail: string };
export type Brief = { goal: string; poc_means: string };

export type SetupRow = {
  project: string; // slug
  name: string;
  stage: Stage | null;
  stage_source: "classified" | "owner" | null;
  evidence: EvidenceItem[];
  brief: Brief;
  sprints_approved: number;
};

export const SIGNAL_LABEL: Record<string, string> = {
  runnable_entrypoint: "Can be run",
  tests: "Has tests",
  ci: "Has CI",
  deploy: "Has a deploy",
  commits: "20+ commits",
  readme_run_instructions: "README says how to run it",
  source_size: "500+ lines of code",
};

export const MAX_BRIEF = 600;

/** The launch budget when the owner has not set one. Keep in step with
 * DEFAULT_LAUNCH_BUDGET_USD in src/minions/launch/budget.py. */
export const DEFAULT_LAUNCH_BUDGET_USD = 15;
/** A sanity bound on what the API accepts, not a product limit. */
export const MAX_LAUNCH_BUDGET_USD = 1000;

export type SetupInput = {
  project: string;
  stage?: Stage;
  goal?: string;
  poc_means?: string;
  /** Turn launch mode off early ("off") or back to its own course ("auto"). */
  launch_mode?: "auto" | "off";
  /** Run one more launch sprint after sprint 3. */
  extend?: true;
  /** Change the launch budget in USD. Only the owner can; the change is recorded. */
  launch_budget_usd?: number;
};

/** Validate an owner's answer. Returns null when it is not a usable one. */
export function parseSetupInput(raw: unknown): SetupInput | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  if (typeof r.project !== "string" || !r.project.trim()) return null;
  const out: SetupInput = { project: r.project };
  if (r.stage !== undefined) {
    if (r.stage !== "fresh" && r.stage !== "poc_ready") return null; // "unknown" is not an answer
    out.stage = r.stage;
  }
  for (const k of ["goal", "poc_means"] as const) {
    if (r[k] !== undefined) {
      if (typeof r[k] !== "string") return null;
      out[k] = (r[k] as string).trim().slice(0, MAX_BRIEF);
    }
  }
  if (r.launch_mode !== undefined) {
    if (r.launch_mode !== "auto" && r.launch_mode !== "off") return null;
    out.launch_mode = r.launch_mode;
  }
  if (r.extend !== undefined) {
    if (r.extend !== true) return null;
    out.extend = true;
  }
  if (r.launch_budget_usd !== undefined) {
    const n = r.launch_budget_usd;
    if (typeof n !== "number" || !Number.isFinite(n) || n <= 0 || n > MAX_LAUNCH_BUDGET_USD) return null;
    out.launch_budget_usd = Math.round(n * 100) / 100;
  }
  if (
    out.stage === undefined &&
    out.goal === undefined &&
    out.poc_means === undefined &&
    out.launch_mode === undefined &&
    out.extend === undefined &&
    out.launch_budget_usd === undefined
  ) {
    return null;
  }
  return out;
}

/** What the card should ask for, from what is recorded. */
export function setupNeeds(row: SetupRow): { chooseStage: boolean; needsBrief: boolean; pending: boolean } {
  const pending = row.stage === null; // analysis and stage classification are separate
  const chooseStage = row.stage === "unknown";
  const needsBrief = row.stage === "fresh" && !row.brief.goal.trim() && !row.brief.poc_means.trim();
  return { chooseStage, needsBrief, pending };
}

/** Show the card while there is something to answer, or before sprint 1 is approved. */
export function needsAttention(row: SetupRow): boolean {
  const n = setupNeeds(row);
  return n.chooseStage || n.needsBrief || row.sprints_approved < 1;
}

type Sql = ReturnType<typeof SqlFn>;

export async function loadLaunchSetup(db: Sql, tenantId: string): Promise<SetupRow[] | null> {
  try {
    const rows = (await db`
      SELECT project,
             manifest_json->>'name' AS name,
             manifest_json->>'stage' AS stage,
             manifest_json->>'stage_source' AS stage_source,
             manifest_json->'stage_evidence' AS evidence,
             manifest_json->'launch_brief' AS brief
      FROM tenant_projects
      WHERE tenant_id = ${tenantId} AND manifest_json->>'launch_eligible' = 'true'
      ORDER BY created_at
    `) as {
      project: string;
      name: string | null;
      stage: string | null;
      stage_source: string | null;
      evidence: EvidenceItem[] | null;
      brief: Partial<Brief> | null;
    }[];
    if (rows.length === 0) return [];
    const approved = (await db`
      SELECT project, COUNT(DISTINCT sprint_number)::int AS n
      FROM decisions
      WHERE tenant_id = ${tenantId} AND status IN ('approved', 'executed')
        AND sprint_number IS NOT NULL
        AND type <> 'dossier_merge'
        AND COALESCE(payload->>'summary', '') NOT LIKE '%[DRY RUN]%'
      GROUP BY project
    `) as { project: string; n: number }[];
    const byName = new Map(approved.map((a) => [a.project, a.n]));
    return rows.map((r) => ({
      project: r.project,
      name: r.name ?? r.project,
      stage: (STAGES as readonly string[]).includes(r.stage ?? "") ? (r.stage as Stage) : null,
      stage_source: r.stage_source === "owner" || r.stage_source === "classified" ? r.stage_source : null,
      evidence: Array.isArray(r.evidence) ? r.evidence : [],
      brief: { goal: r.brief?.goal ?? "", poc_means: r.brief?.poc_means ?? "" },
      sprints_approved: byName.get(r.name ?? r.project) ?? 0,
    }));
  } catch (err) {
    console.error("[launch-setup]", err);
    return null; // unavailable: the card says nothing rather than guess
  }
}

/** Save the owner's answers. Returns whether a row of this tenant changed. */
export async function saveLaunchSetup(
  db: Sql,
  tenantId: string,
  input: SetupInput,
  by: string | null = null,
): Promise<boolean> {
  const patch: Record<string, unknown> = {};
  let oldBudget: number | null = null;
  if (input.launch_budget_usd !== undefined) {
    patch.launch_budget_usd = input.launch_budget_usd;
    const prior = (await db`
      SELECT manifest_json->>'launch_budget_usd' AS v FROM tenant_projects
      WHERE tenant_id = ${tenantId} AND project = ${input.project}
        AND manifest_json->>'launch_eligible' = 'true'
    `) as { v: string | null }[];
    const n = prior[0]?.v == null ? NaN : Number(prior[0].v);
    oldBudget = Number.isFinite(n) ? n : DEFAULT_LAUNCH_BUDGET_USD;
  }
  if (input.stage) {
    patch.stage = input.stage;
    patch.stage_source = "owner";
  }
  if (input.launch_mode) patch.launch_mode = input.launch_mode;
  if (input.extend) patch.launch_extended = true;
  const briefTouched = input.goal !== undefined || input.poc_means !== undefined;
  const rows = (await db`
    UPDATE tenant_projects
    SET manifest_json = manifest_json
      || ${JSON.stringify(patch)}::jsonb
      || CASE WHEN ${briefTouched} THEN jsonb_build_object('launch_brief',
           COALESCE(manifest_json->'launch_brief', '{}'::jsonb)
           || ${JSON.stringify({
             ...(input.goal !== undefined ? { goal: input.goal } : {}),
             ...(input.poc_means !== undefined ? { poc_means: input.poc_means } : {}),
           })}::jsonb)
         ELSE '{}'::jsonb END
    WHERE tenant_id = ${tenantId} AND project = ${input.project}
      AND manifest_json->>'launch_eligible' = 'true'
    RETURNING project, manifest_json->>'name' AS name
  `) as { project: string; name: string | null }[];
  if (rows.length === 0) return false;
  if (input.launch_budget_usd !== undefined) {
    // The record of the change: who, when (the row's timestamp), old and new.
    const name = rows[0].name ?? rows[0].project;
    const before = oldBudget ?? DEFAULT_LAUNCH_BUDGET_USD;
    const payload = {
      old_usd: oldBudget,
      new_usd: input.launch_budget_usd,
      by,
      summary: "Launch budget changed from $" + before.toFixed(2) + " to $" + input.launch_budget_usd.toFixed(2) + ".",
    };
    await db`
      INSERT INTO activity_log (ts, event, project, decision_id, crew, run_id, error, payload, tenant_id)
      VALUES (
        NOW(), 'launch_budget_raised', ${name}, '', 'launch',
        ${"launch-budget-raised-" + tenantId + "-" + name + "-" + Date.now()}, NULL,
        ${JSON.stringify(payload)}::jsonb, ${tenantId}
      )
    `;
  }
  return true;
}
