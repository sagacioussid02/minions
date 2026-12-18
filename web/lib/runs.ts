/**
 * The one place spend is summed (run-records D5).
 *
 * Every page that shows money calls these functions, so two pages can never
 * disagree about what something cost. `scripts/runs-spend-test.cjs` fails
 * when a new `cost_log` read appears anywhere else.
 *
 * Spend is SUM(cost_usd). Since run-records, each cost row carries the run it
 * was spent in; rows with no run are shown as an "Unattributed" line, which
 * should trend to zero. Per-run spend plus unattributed always equals the
 * project total (checked by `scripts/runs-spend-test.cjs`).
 */

import { sql } from "./db";

export type RunSpendLine = {
  run_id: string;
  title: string | null;
  kind: string | null;
  state: string | null;
  cost_usd: number;
};

export type ProjectSpend = {
  total_usd: number;
  unattributed_usd: number;
  runs: RunSpendLine[];
};

export type SpendTotals = {
  today_usd: number;
  week_to_date_usd: number;
  lifetime_usd: number;
};

export type SandboxSpend = Array<{
  project: string;
  limit_usd: number;
  recorded_spend_usd: number;
}>;

export type TenantSpendSnapshot = SpendTotals & {
  weekly_budget_usd: number;
  sandbox_limits: SandboxSpend;
};

const num = (v: unknown): number => {
  const n = Number(v ?? 0);
  return Number.isFinite(n) ? n : 0;
};

/** Fold per-run rows into a project's spend; the null-run row is Unattributed. */
export function foldProjectSpend(
  rows: Array<{ run_id: string | null; title?: string | null; kind?: string | null; state?: string | null; cost_usd: unknown }>,
): ProjectSpend {
  let total = 0;
  let unattributed = 0;
  const runs: RunSpendLine[] = [];
  for (const r of rows) {
    const cost = num(r.cost_usd);
    total += cost;
    if (r.run_id === null || r.run_id === undefined) {
      unattributed += cost;
    } else {
      runs.push({
        run_id: String(r.run_id),
        title: r.title ?? null,
        kind: r.kind ?? null,
        state: r.state ?? null,
        cost_usd: cost,
      });
    }
  }
  runs.sort((a, b) => b.cost_usd - a.cost_usd);
  return { total_usd: total, unattributed_usd: unattributed, runs };
}

/** A project's lifetime spend, grouped by run, with the Unattributed remainder. */
export async function projectSpend(tid: string, project: string): Promise<ProjectSpend> {
  const s = sql();
  const rows = (await s`
    SELECT c.run_id::text AS run_id, r.title, r.kind, r.state,
           SUM(c.cost_usd)::float8 AS cost_usd
    FROM cost_log c
    LEFT JOIN runs r ON r.tenant_id = ${tid}::uuid AND r.id = c.run_id
    WHERE c.tenant_id = ${tid}::uuid AND c.project = ${project}
    GROUP BY c.run_id, r.title, r.kind, r.state
  `) as Array<{ run_id: string | null; title: string | null; kind: string | null; state: string | null; cost_usd: number }>;
  return foldProjectSpend(rows);
}

/** What one run cost, its own rows plus its descendants'. */
export async function runSpend(tid: string, runId: string): Promise<number> {
  const s = sql();
  const rows = (await s`
    WITH RECURSIVE tree AS (
      SELECT id FROM runs WHERE tenant_id = ${tid}::uuid AND id = ${runId}::uuid
      UNION ALL
      SELECT r.id FROM runs r JOIN tree t ON r.parent_id = t.id
      WHERE r.tenant_id = ${tid}::uuid
    )
    SELECT COALESCE(SUM(c.cost_usd), 0)::float8 AS cost_usd
    FROM cost_log c
    WHERE c.tenant_id = ${tid}::uuid AND c.run_id IN (SELECT id FROM tree)
  `) as Array<{ cost_usd: number }>;
  return num(rows[0]?.cost_usd);
}

/** Spend per decision, for lists of work that name the decision they did. */
export async function spendByDecision(tid: string, decisionIds: string[]): Promise<Map<string, number>> {
  const out = new Map<string, number>();
  const ids = [...new Set(decisionIds.filter(Boolean))];
  if (ids.length === 0) return out;
  const s = sql();
  const rows = (await s`
    SELECT decision_id, SUM(cost_usd)::float8 AS cost_usd
    FROM cost_log
    WHERE tenant_id = ${tid} AND decision_id = ANY(${ids})
    GROUP BY decision_id
  `) as Array<{ decision_id: string; cost_usd: number }>;
  for (const r of rows) out.set(String(r.decision_id), num(r.cost_usd));
  return out;
}

/** Today's spend per (project, role), keyed `${project ?? ""}|${role}`. */
export async function roleSpendToday(tid: string): Promise<Map<string, number>> {
  const s = sql();
  const rows = (await s`
    SELECT project, role, SUM(cost_usd)::float8 AS cost_usd
    FROM cost_log
    WHERE ts >= DATE_TRUNC('day', NOW()) AND tenant_id = ${tid}
    GROUP BY project, role
  `) as Array<{ project: string | null; role: string | null; cost_usd: number }>;
  const out = new Map<string, number>();
  for (const r of rows) out.set(roleKey(r.project, r.role), num(r.cost_usd));
  return out;
}

export function roleKey(project: string | null | undefined, role: string | null | undefined): string {
  return `${project ?? ""}|${role ?? ""}`;
}

/**
 * The tenant's spend totals, weekly budget and sandbox limits in one
 * snapshot, so the week total and the per-project figures beside it can never
 * come from different moments.
 */
export async function tenantSpendSnapshot(tid: string): Promise<TenantSpendSnapshot> {
  const s = sql();
  const rows = (await s`
    WITH cost_totals AS (
      SELECT
        COALESCE(SUM(cost_usd) FILTER (
          WHERE ts >= DATE_TRUNC('day', NOW())
        ), 0)::float8 AS today_usd,
        COALESCE(SUM(cost_usd) FILTER (
          WHERE ts >= DATE_TRUNC('week', NOW())
        ), 0)::float8 AS week_to_date_usd,
        COALESCE(SUM(cost_usd), 0)::float8 AS lifetime_usd
      FROM cost_log
      WHERE tenant_id = ${tid}
    ),
    weekly_budget AS (
      SELECT COALESCE(SUM((manifest_json->>'weekly_budget_usd')::float8), 0)::float8 AS budget_usd
      FROM tenant_projects
      WHERE tenant_id = ${tid}
        AND manifest_json->>'weekly_budget_usd' IS NOT NULL
    ),
    sandbox_limits AS (
      SELECT
        COALESCE(tp.manifest_json->>'name', tp.project) AS project,
        (tp.manifest_json->>'sandbox_budget_usd')::float8 AS limit_usd,
        COALESCE(SUM(c.cost_usd), 0)::float8 AS recorded_spend_usd
      FROM tenant_projects tp
      -- Spend logged with no project counts against the limit too, as the
      -- Python budget guard counts it (#166); otherwise the week total could
      -- exceed the "lifetime" figure shown beside it.
      LEFT JOIN cost_log c
        ON c.tenant_id = ${tid}
        AND (c.project = COALESCE(tp.manifest_json->>'name', tp.project) OR c.project IS NULL)
      WHERE tp.tenant_id = ${tid}
        AND (tp.manifest_json->>'sandbox_budget_usd')::float8 > 0
      GROUP BY tp.project, tp.manifest_json
    )
    SELECT
      totals.today_usd,
      totals.week_to_date_usd,
      totals.lifetime_usd,
      budget.budget_usd AS weekly_budget_usd,
      COALESCE((
        SELECT jsonb_agg(
          jsonb_build_object(
            'project', project,
            'limit_usd', limit_usd,
            'recorded_spend_usd', recorded_spend_usd
          ) ORDER BY project
        )
        FROM sandbox_limits
      ), '[]'::jsonb) AS sandbox_limits
    FROM cost_totals totals
    CROSS JOIN weekly_budget budget
  `) as TenantSpendSnapshot[];
  return (
    rows[0] ?? {
      today_usd: 0,
      week_to_date_usd: 0,
      lifetime_usd: 0,
      weekly_budget_usd: 0,
      sandbox_limits: [],
    }
  );
}

/** Sandbox limits and recorded spend, optionally as of a moment (replay). */
export async function sandboxSpend(tid: string, asOf: Date | null = null): Promise<SandboxSpend> {
  const s = sql();
  return (await s`
    SELECT
      COALESCE(tp.manifest_json->>'name', tp.project) AS project,
      (tp.manifest_json->>'sandbox_budget_usd')::float8 AS limit_usd,
      COALESCE(SUM(c.cost_usd), 0)::float8 AS recorded_spend_usd
    FROM tenant_projects tp
    LEFT JOIN cost_log c
      ON c.tenant_id = ${tid}
      AND (c.project = COALESCE(tp.manifest_json->>'name', tp.project) OR c.project IS NULL)
      AND (${asOf}::timestamptz IS NULL OR c.ts <= ${asOf}::timestamptz)
    WHERE tp.tenant_id = ${tid}
      AND (tp.manifest_json->>'sandbox_budget_usd')::float8 > 0
    GROUP BY tp.project, tp.manifest_json
  `) as SandboxSpend;
}

/** The tenant's agent-chat spend today. */
export async function agentChatSpendToday(tid: string): Promise<number> {
  const s = sql();
  const rows = (await s`
    SELECT COALESCE(SUM(cost_usd), 0)::float8 AS total
    FROM cost_log
    WHERE ts >= DATE_TRUNC('day', NOW())
      AND tenant_id = ${tid}
      AND payload->>'surface' = 'agent_chat'
  `) as Array<{ total: number }>;
  return num(rows[0]?.total);
}

/** Agent-chat spend today across every tenant, for the global cap. */
export async function agentChatSpendTodayAllTenants(): Promise<number> {
  const s = sql();
  // tenant-scoping: allow-global — the global cap must sum every tenant.
  const rows = (await s`
    SELECT COALESCE(SUM(cost_usd), 0)::float8 AS total
    FROM cost_log
    WHERE ts >= DATE_TRUNC('day', NOW())
      AND payload->>'surface' = 'agent_chat'
  `) as Array<{ total: number }>;
  return num(rows[0]?.total);
}
