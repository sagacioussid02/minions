/**
 * The one place spend is summed (run-records D5).
 *
 * Every page that shows money calls these functions, so two pages can never
 * disagree about what something cost. `scripts/runs-spend-test.cjs` fails
 * when a new `cost_log` read appears anywhere else.
 *
 * Spend is SUM(cost_usd). Since run-records, each cost row carries the run it
 * was spent in; rows with no run are shown as a "No run recorded" line, which
 * should trend to zero. Per-run spend plus unattributed always equals the
 * project total (checked by `scripts/runs-spend-test.cjs`).
 */

import { sql } from "./db";
import type { RunEventRow, RunRow } from "./run-view";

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
  /** null when more than one project row shares this name: no single
   * project's limit applies to the spend recorded under it. */
  limit_usd: number | null;
  /** How many of the tenant's project rows resolve to this name. */
  shared_projects?: number;
  recorded_spend_usd: number;
}>;

export type TenantSpendSnapshot = SpendTotals & {
  weekly_budget_usd: number;
  sandbox_limits: SandboxSpend;
  /** Signed spend with no project recorded (NULL or empty). */
  unattributed_usd: number;
  /** Of all ledger rows, spend with no run ID recorded, including no-project rows. */
  no_run_usd: number;
  /** No-run spend on rows with a named project (subset of no_run_usd). */
  project_no_run_usd: number;
  /** Named-project spend outside the sandbox-limit lines; not unattributed. */
  other_project_usd: number;
  /** What the ledger proves for this scope at this cutoff (#772). */
  ledger: LedgerEvidence;
};

/**
 * What the cost ledger proves for one tenant at one cutoff (#772, Dot's
 * taxonomy). A plain $0.00 is shown only when rows were recorded (a
 * zero-dollar row or a net-zero correction still counts as recorded):
 *   - recorded: effective or raw ledger rows exist;
 *   - no_activity: no runs and no ledger rows yet;
 *   - unverified: runs or other observed work (an engineer run with a
 *     PR) exist, but nothing proves any of it was paid;
 *   - missing: confirmed billing (a budget hold that consumed money)
 *     but no ledger rows; a PR or a run alone is work, not billing;
 *   - unreadable: the read failed; set by the caller, never defaulted.
 */
export type LedgerStatus = "recorded" | "no_activity" | "unverified" | "missing" | "unreadable";

export type LedgerEvidence = {
  status: Exclude<LedgerStatus, "unreadable">;
  effective_rows: number;
  raw_rows: number;
  run_count: number;
  /** Observed work outside runs (an engineer run with a PR) at the
   * cutoff: tells unverified from no_activity, never billing. */
  work_evidence: number;
  paid_evidence: number;
  /** The database's clock at the read (or the as-of cutoff), ISO. */
  source_at: string;
};

export function ledgerStatus(c: {
  effective_rows: number;
  raw_rows: number;
  run_count: number;
  work_evidence?: number;
  paid_evidence: number;
}): Exclude<LedgerStatus, "unreadable"> {
  if (c.effective_rows > 0 || c.raw_rows > 0) return "recorded";
  if (c.paid_evidence > 0) return "missing";
  if (c.run_count > 0 || (c.work_evidence ?? 0) > 0) return "unverified";
  return "no_activity";
}

const num = (v: unknown): number => {
  const n = Number(v ?? 0);
  return Number.isFinite(n) ? n : 0;
};

/** Round to cents keeping the sign; under half a cent is 0 (never -0). */
// Float dust only (0.1 + 0.2 - 0.3). Cents are a display policy
// (lib/unattributed.ts), so -0.005 stays -0.005 here (Dot #784 r1).
const signed = (v: number): number => (Math.abs(v) < 1e-9 ? 0 : v);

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

/**
 * A project's lifetime spend, grouped by run, with the Unattributed
 * remainder. Effective entries only — the canonical ledger predicate
 * tenantSpendSnapshot uses — so these lines sum to the snapshot's
 * per-project line (a superseded estimate must not count here either).
 */
export async function projectSpend(tid: string, project: string): Promise<ProjectSpend> {
  const s = sql();
  const rows = (await s`
    SELECT c.run_id::text AS run_id, r.title, r.kind, r.state,
           SUM(c.cost_usd)::float8 AS cost_usd
    FROM cost_log c
    LEFT JOIN runs r ON r.tenant_id = ${tid}::uuid AND r.id = c.run_id
    WHERE c.tenant_id = ${tid}::uuid AND c.project = ${project}
      AND NOT (COALESCE(c.payload->>'kind', 'final') = 'estimate' AND EXISTS (
        SELECT 1 FROM cost_log f
        WHERE f.tenant_id = c.tenant_id
          AND f.payload->>'supersedes' = c.payload->>'entry_id'
          AND COALESCE(f.payload->>'kind', 'final') = 'final'
      ))
    GROUP BY c.run_id, r.title, r.kind, r.state
  `) as Array<{ run_id: string | null; title: string | null; kind: string | null; state: string | null; cost_usd: number }>;
  return foldProjectSpend(rows);
}

export type TenantRunSpendLine = {
  run_id: string;
  title: string | null;
  kind: string | null;
  state: string | null;
  at: string | null;
  cost_usd: number;
  pr_number: number | null;
  pr_url: string | null;
  pr_state: string | null;
};

export type TenantRunSpendGroup = {
  project: string | null;
  total_usd: number;
  unattributed_usd: number;
  runs: TenantRunSpendLine[];
};

export type TenantRunSpend = {
  total_usd: number;
  groups: TenantRunSpendGroup[];
};

/**
 * Fold tenant-wide per-run cost rows into project groups. Rows with no
 * run are the group's No run recorded subtotal; rows with no project form
 * the tenant-level No project recorded group, sorted last. Runs sort cost-desc
 * inside a group ("most expensive first").
 */
export function foldTenantRunSpend(
  rows: Array<{
    project: string | null;
    run_id: string | null;
    title?: string | null;
    kind?: string | null;
    state?: string | null;
    at?: unknown;
    cost_usd: unknown;
    pr_number?: number | null;
    pr_url?: string | null;
    pr_state?: string | null;
  }>,
): TenantRunSpend {
  const byProject = new Map<string | null, TenantRunSpendGroup>();
  let total = 0;
  for (const r of rows) {
    const cost = num(r.cost_usd);
    total += cost;
    const key = r.project || null;
    let g = byProject.get(key);
    if (!g) {
      g = { project: key, total_usd: 0, unattributed_usd: 0, runs: [] };
      byProject.set(key, g);
    }
    g.total_usd += cost;
    if (r.run_id === null || r.run_id === undefined) {
      g.unattributed_usd += cost;
    } else {
      g.runs.push({
        run_id: String(r.run_id),
        title: r.title ?? null,
        kind: r.kind ?? null,
        state: r.state ?? null,
        at: iso(r.at),
        cost_usd: cost,
        pr_number: r.pr_number ?? null,
        pr_url: r.pr_url ?? null,
        pr_state: r.pr_state ?? null,
      });
    }
  }
  const groups = [...byProject.values()];
  for (const g of groups) g.runs.sort((a, b) => b.cost_usd - a.cost_usd);
  groups.sort((a, b) => {
    if (a.project === null) return 1;
    if (b.project === null) return -1;
    return b.total_usd - a.total_usd;
  });
  return { total_usd: total, groups };
}

/**
 * Every project's per-run spend for the tenant in one read — the
 * drill-down behind tenantSpendSnapshot (spend detail, #563). Same
 * ledger definition: effective entries only, direct per-run sums (no
 * descendant roll-up — runSpend's tree sum would double-count here),
 * so each project's lines plus its unattributed rows equal the
 * snapshot's per-project line and all groups equal the lifetime total.
 * A run's PR outcome resolves from its own subject, else its child PR
 * run's subject, else engineer_runs via the subject's decision_id;
 * the PR's state is engineer_runs' latest row for that URL. Enrich only\n * after summing the ledger; ambiguous PR candidates don't get attributed.
 */
export async function tenantRunSpend(tid: string): Promise<TenantRunSpend> {
  return foldTenantRunSpend((await runSpendQuery(sql(), tid)) as RunSpendRow[]);
}

/**
 * The spend detail page's headline and drill-down read in ONE read-only
 * repeatable-read transaction (#772), so a final landing between two
 * reads can never make the totals and the runs below them disagree.
 */
export async function spendDetailSnapshot(
  tid: string,
): Promise<{ snapshot: TenantSpendSnapshot; detail: TenantRunSpend }> {
  const s = sql();
  const [snap, detail] = (await s.transaction(
    (tx) => [
      snapshotQuery(tx as unknown as Tag, tid, null) as never,
      runSpendQuery(tx as unknown as Tag, tid) as never,
    ],
    { readOnly: true, isolationLevel: "RepeatableRead" },
  )) as unknown as [SnapshotRow[], RunSpendRow[]];
  return { snapshot: foldSnapshot(snap), detail: foldTenantRunSpend(detail) };
}

type RunSpendRow = {
  project: string | null;
  run_id: string | null;
  title: string | null;
  kind: string | null;
  state: string | null;
  at: unknown;
  cost_usd: number;
  pr_number: number | null;
  pr_url: string | null;
  pr_state: string | null;
};

function runSpendQuery(s: Tag, tid: string) {
  return s`
    WITH grouped AS (
      SELECT NULLIF(c.project, '') AS project, c.run_id, MAX(c.ts) AS last_charge_at,
             SUM(c.cost_usd)::float8 AS cost_usd
      FROM cost_log c
      WHERE c.tenant_id = ${tid}
        AND NOT (COALESCE(c.payload->>'kind', 'final') = 'estimate' AND EXISTS (
          SELECT 1 FROM cost_log f
          WHERE f.tenant_id = c.tenant_id
            AND f.payload->>'supersedes' = c.payload->>'entry_id'
            AND COALESCE(f.payload->>'kind', 'final') = 'final'
        ))
      GROUP BY NULLIF(c.project, ''), c.run_id
    )
    SELECT g.project, g.run_id::text AS run_id, r.title, r.kind, r.state,
           COALESCE(r.created_at, g.last_charge_at) AS at, g.cost_usd,
           pr.pr_url, pr.pr_number,
           (SELECT er2.pr_state FROM engineer_runs er2
             WHERE er2.tenant_id = ${tid} AND er2.pr_url = pr.pr_url
             ORDER BY er2.completed_at DESC NULLS LAST, er2.decision_id, er2.task_key
             LIMIT 1) AS pr_state
    FROM grouped g
    LEFT JOIN runs r ON r.tenant_id = ${tid}::uuid AND r.id = g.run_id
    LEFT JOIN LATERAL (
      SELECT MIN(ch.subject->>'pr_url') AS pr_url,
             MIN((ch.subject->>'pr_number')::int) AS pr_number
      FROM runs ch
      WHERE ch.tenant_id = ${tid}::uuid AND ch.parent_id = r.id AND ch.kind = 'pr'
        AND NULLIF(ch.subject->>'pr_url', '') IS NOT NULL
      HAVING COUNT(*) = 1
    ) child ON NULLIF(r.subject->>'pr_url', '') IS NULL
    LEFT JOIN LATERAL (
      SELECT MIN(er.pr_url) AS pr_url, MIN((er.payload->>'pr_number')::int) AS pr_number
      FROM engineer_runs er
      WHERE er.tenant_id = ${tid} AND er.decision_id = r.subject->>'decision_id'
        AND (NULLIF(r.subject->>'task_id', '') IS NULL OR er.task_key = r.subject->>'task_id')
      HAVING COUNT(*) = 1
    ) engineer ON NULLIF(r.subject->>'pr_url', '') IS NULL AND child.pr_url IS NULL
    CROSS JOIN LATERAL (
      SELECT COALESCE(NULLIF(r.subject->>'pr_url', ''), child.pr_url,
                      NULLIF(engineer.pr_url, '')) AS pr_url,
             CASE WHEN NULLIF(r.subject->>'pr_url', '') IS NOT NULL THEN (r.subject->>'pr_number')::int
                  WHEN child.pr_url IS NOT NULL THEN child.pr_number
                  WHEN NULLIF(engineer.pr_url, '') IS NOT NULL THEN engineer.pr_number END AS pr_number
    ) pr
    ORDER BY g.cost_usd DESC
  `;
}

/**
 * What one run cost, its own rows plus its descendants'. Effective
 * entries only (#772): an estimate superseded by a same-tenant final is
 * excluded wherever that final is attributed, so a run never counts both.
 */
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
      AND NOT (COALESCE(c.payload->>'kind', 'final') = 'estimate' AND EXISTS (
        SELECT 1 FROM cost_log f
        WHERE f.tenant_id = c.tenant_id
          AND f.payload->>'supersedes' = c.payload->>'entry_id'
          AND COALESCE(f.payload->>'kind', 'final') = 'final'
      ))
  `) as Array<{ cost_usd: number }>;
  return num(rows[0]?.cost_usd);
}

/**
 * Spend per decision, for lists of work that name the decision they did.
 * Effective entries only, the same predicate as the snapshot (#772).
 */
export async function spendByDecision(tid: string, decisionIds: string[]): Promise<Map<string, number>> {
  const out = new Map<string, number>();
  const ids = [...new Set(decisionIds.filter(Boolean))];
  if (ids.length === 0) return out;
  const s = sql();
  const rows = (await s`
    SELECT c.decision_id, SUM(c.cost_usd)::float8 AS cost_usd
    FROM cost_log c
    WHERE c.tenant_id = ${tid} AND c.decision_id = ANY(${ids})
      AND NOT (COALESCE(c.payload->>'kind', 'final') = 'estimate' AND EXISTS (
        SELECT 1 FROM cost_log f
        WHERE f.tenant_id = c.tenant_id
          AND f.payload->>'supersedes' = c.payload->>'entry_id'
          AND COALESCE(f.payload->>'kind', 'final') = 'final'
      ))
    GROUP BY c.decision_id
  `) as Array<{ decision_id: string; cost_usd: number }>;
  for (const r of rows) out.set(String(r.decision_id), num(r.cost_usd));
  return out;
}

/** Today's spend per (project, role), keyed `${project ?? ""}|${role}`. */
export async function roleSpendToday(tid: string): Promise<Map<string, number>> {
  const s = sql();
  const { dayStart } = spendWindowBounds(new Date());
  const rows = (await s`
    SELECT c.project, c.role, SUM(c.cost_usd)::float8 AS cost_usd
    FROM cost_log c
    WHERE c.ts >= ${dayStart.toISOString()}::timestamptz AND c.tenant_id = ${tid}
      AND NOT (COALESCE(c.payload->>'kind', 'final') = 'estimate' AND EXISTS (
        SELECT 1 FROM cost_log f
        WHERE f.tenant_id = c.tenant_id
          AND f.payload->>'supersedes' = c.payload->>'entry_id'
          AND COALESCE(f.payload->>'kind', 'final') = 'final'
      ))
    GROUP BY c.project, c.role
  `) as Array<{ project: string | null; role: string | null; cost_usd: number }>;
  const out = new Map<string, number>();
  for (const r of rows) out.set(roleKey(r.project, r.role), num(r.cost_usd));
  return out;
}

export function roleKey(project: string | null | undefined, role: string | null | undefined): string {
  return `${project ?? ""}|${role ?? ""}`;
}

/**
 * THE canonical ledger definition (One Source of Truth PR 5 task 5) —
 * the one spend definition every surface uses, mirrored from
 * src/minions/cost.py:
 *   * Reporting timezone UTC; day = UTC calendar day; week = Monday
 *     00:00 UTC to the next Monday. Bounds are computed once, here, in
 *     JS and bound as parameters — never re-derived per query with
 *     database-session timezones (one cause of the same tenant's
 *     lifetimes reading as three different value sets in one day).
 *   * Totals sum EFFECTIVE entries only: an estimate superseded by a
 *     final (payload supersedes -> entry_id) is excluded — the final
 *     replaces it, never both; corrections are new entries carrying a
 *     signed delta and count at face value.
 *   * Totals reconcile pre-rounding; rounding happens at display only.
 * The SQL predicate for "effective" is inlined in each query below
 * (the Neon template tag binds values, not fragments).
 */
export function spendWindowBounds(asOf: Date): { dayStart: Date; weekStart: Date } {
  const dayStart = new Date(
    Date.UTC(asOf.getUTCFullYear(), asOf.getUTCMonth(), asOf.getUTCDate()),
  );
  const weekStart = new Date(dayStart);
  weekStart.setUTCDate(dayStart.getUTCDate() - ((dayStart.getUTCDay() + 6) % 7));
  return { dayStart, weekStart };
}

/**
 * The tenant's spend totals, weekly budget and sandbox limits in one
 * snapshot, so the week total and the per-project figures beside it can never
 * come from different moments. With `asOf`, the same definition evaluated
 * at a past moment (Replay) — the as-of path is this function, not a
 * second implementation (PR 5 task 5).
 */
export async function tenantSpendSnapshot(
  tid: string,
  asOf: Date | null = null,
): Promise<TenantSpendSnapshot> {
  const rows = (await snapshotQuery(sql(), tid, asOf)) as SnapshotRow[];
  return foldSnapshot(rows);
}

type SnapshotRow = Omit<TenantSpendSnapshot, "unattributed_usd" | "other_project_usd" | "ledger"> & {
  no_project_usd: number;
  effective_rows: number;
  raw_rows: number;
  run_count: number;
  work_evidence: number;
  paid_evidence: number;
  source_at: unknown;
};

// The query function or a transaction's; both are template tags.
type Tag = (strings: TemplateStringsArray, ...values: unknown[]) => unknown;

/**
 * The snapshot statement, not yet awaited, so the spend detail page can
 * run it in one read-only transaction with its drill-down (#772).
 */
function snapshotQuery(s: Tag, tid: string, asOf: Date | null) {
  const { dayStart, weekStart } = spendWindowBounds(asOf ?? new Date());
  return s`
    WITH cost_totals AS (
      SELECT
        COALESCE(SUM(c.cost_usd) FILTER (
          WHERE c.ts >= ${dayStart.toISOString()}::timestamptz
        ), 0)::float8 AS today_usd,
        COALESCE(SUM(c.cost_usd) FILTER (
          WHERE c.ts >= ${weekStart.toISOString()}::timestamptz
        ), 0)::float8 AS week_to_date_usd,
        COALESCE(SUM(c.cost_usd), 0)::float8 AS lifetime_usd,
        COALESCE(SUM(c.cost_usd) FILTER (WHERE NULLIF(c.project, '') IS NULL), 0)::float8 AS no_project_usd,
        COALESCE(SUM(c.cost_usd) FILTER (WHERE c.run_id IS NULL), 0)::float8 AS no_run_usd,
        COALESCE(SUM(c.cost_usd) FILTER (WHERE c.run_id IS NULL AND NULLIF(c.project, '') IS NOT NULL), 0)::float8 AS project_no_run_usd,
        COUNT(*)::int AS effective_rows
      FROM cost_log c
      WHERE c.tenant_id = ${tid}
        AND (${asOf}::timestamptz IS NULL OR c.ts <= ${asOf}::timestamptz)
        AND NOT (COALESCE(c.payload->>'kind', 'final') = 'estimate' AND EXISTS (
          SELECT 1 FROM cost_log f
          WHERE f.tenant_id = c.tenant_id
            AND f.payload->>'supersedes' = c.payload->>'entry_id'
            AND COALESCE(f.payload->>'kind', 'final') = 'final'
            AND (${asOf}::timestamptz IS NULL OR f.ts <= ${asOf}::timestamptz)
        ))
    ),
    weekly_budget AS (
      SELECT COALESCE(SUM((manifest_json->>'weekly_budget_usd')::float8), 0)::float8 AS budget_usd
      FROM tenant_projects
      WHERE tenant_id = ${tid}
        AND manifest_json->>'weekly_budget_usd' IS NOT NULL
    ),
    -- Every same-tenant row by display name, sandbox or not (#772
    -- follow-up, Dot #784 r1). Two rows that resolve to one name each
    -- joined every cost row under it and counted it twice; and with more
    -- than one row there is no single project whose limit that spend can
    -- be compared to. So collapse by name over ALL rows first, then keep
    -- the names that carry a sandbox limit: a shared name keeps its one
    -- recorded line and states no limit.
    project_names AS (
      SELECT
        COALESCE(tp.manifest_json->>'name', tp.project) AS project,
        COUNT(*)::int AS shared_projects,
        MIN((tp.manifest_json->>'sandbox_budget_usd')::float8) FILTER (
          WHERE (tp.manifest_json->>'sandbox_budget_usd')::float8 > 0
        ) AS sandbox_limit_usd
      FROM tenant_projects tp
      WHERE tp.tenant_id = ${tid}
      GROUP BY 1
    ),
    sandbox_projects AS (
      SELECT
        project,
        shared_projects,
        CASE WHEN shared_projects = 1 THEN sandbox_limit_usd END AS limit_usd
      FROM project_names
      WHERE sandbox_limit_usd IS NOT NULL
    ),
    sandbox_limits AS (
      SELECT
        sp.project,
        sp.limit_usd,
        sp.shared_projects,
        COALESCE(SUM(c.cost_usd), 0)::float8 AS recorded_spend_usd
      FROM sandbox_projects sp
      -- Display buckets must partition the lifetime total (RCA-3 S1): a
      -- project's line counts only its own rows. Spend logged with no
      -- project is NOT folded in here — it surfaces as the snapshot's
      -- unattributed_usd instead. (Cap enforcement keeps the #166
      -- counts-against-the-limit semantics in the Python budget guard;
      -- this join is presentation only.)
      LEFT JOIN cost_log c
        ON c.tenant_id = ${tid}
        AND c.project = sp.project
        AND NULLIF(c.project, '') IS NOT NULL
        AND (${asOf}::timestamptz IS NULL OR c.ts <= ${asOf}::timestamptz)
        AND NOT (COALESCE(c.payload->>'kind', 'final') = 'estimate' AND EXISTS (
          SELECT 1 FROM cost_log f
          WHERE f.tenant_id = c.tenant_id
            AND f.payload->>'supersedes' = c.payload->>'entry_id'
            AND COALESCE(f.payload->>'kind', 'final') = 'final'
            AND (${asOf}::timestamptz IS NULL OR f.ts <= ${asOf}::timestamptz)
        ))
      GROUP BY sp.project, sp.limit_usd, sp.shared_projects
    ),
    -- What the ledger proves (#772), at the same cutoff: raw rows, runs
    -- created by then, and confirmed billing: a budget hold that
    -- consumed money. A PR or a run alone is work, not billing (a
    -- deterministic dossier refresh opens PRs with no provider call).
    -- Live, any hold that has consumed money counts. For a past cutoff
    -- only holds closed by then count; an open hold's consumption time
    -- is unknown, so it is never reconstructed. An engineer run with a
    -- PR is observed work: unverified rather than no activity.
    evidence AS (
      SELECT
        (SELECT COUNT(*) FROM cost_log c
          WHERE c.tenant_id = ${tid}
            AND (${asOf}::timestamptz IS NULL OR c.ts <= ${asOf}::timestamptz))::int AS raw_rows,
        (SELECT COUNT(*) FROM runs r
          WHERE r.tenant_id = ${tid}::uuid
            AND (${asOf}::timestamptz IS NULL OR r.created_at <= ${asOf}::timestamptz))::int AS run_count,
        (SELECT COUNT(*) FROM engineer_runs e
          WHERE e.tenant_id = ${tid}::uuid AND NULLIF(e.pr_url, '') IS NOT NULL
            AND (${asOf}::timestamptz IS NULL OR e.completed_at <= ${asOf}::timestamptz))::int AS work_evidence,
        (SELECT COUNT(*) FROM budget_holds h
          WHERE h.tenant_id = ${tid}::uuid AND h.consumed_usd > 0
            AND (${asOf}::timestamptz IS NULL OR h.closed_at <= ${asOf}::timestamptz))::int AS paid_evidence,
        COALESCE(${asOf}::timestamptz, now()) AS source_at
    )
    SELECT
      totals.today_usd,
      totals.week_to_date_usd,
      totals.lifetime_usd,
      totals.no_project_usd,
      totals.no_run_usd,
      totals.project_no_run_usd,
      totals.effective_rows,
      ev.raw_rows,
      ev.run_count,
      ev.work_evidence,
      ev.paid_evidence,
      ev.source_at,
      budget.budget_usd AS weekly_budget_usd,
      COALESCE((
        SELECT jsonb_agg(
          jsonb_build_object(
            'project', project,
            'limit_usd', limit_usd,
            'shared_projects', shared_projects,
            'recorded_spend_usd', recorded_spend_usd
          ) ORDER BY project
        )
        FROM sandbox_limits
      ), '[]'::jsonb) AS sandbox_limits
    FROM cost_totals totals
    CROSS JOIN weekly_budget budget
    CROSS JOIN evidence ev
  `;
}

/** One snapshot row folded into totals, Unattributed and ledger proof.
 * No row means the read did not answer: that is an error, never $0.00. */
function foldSnapshot(rows: SnapshotRow[]): TenantSpendSnapshot {
  const row = rows[0];
  if (!row) throw new Error("spend snapshot returned no row");
  const counts = {
    effective_rows: num(row.effective_rows),
    raw_rows: num(row.raw_rows),
    run_count: num(row.run_count),
    work_evidence: num(row.work_evidence),
    paid_evidence: num(row.paid_evidence),
  };
  const sourceAt = iso(row.source_at);
  if (!sourceAt) throw new Error("spend snapshot has no source time");
  const snapshot = {
    today_usd: row.today_usd,
    week_to_date_usd: row.week_to_date_usd,
    lifetime_usd: row.lifetime_usd,
    weekly_budget_usd: row.weekly_budget_usd,
    sandbox_limits: row.sandbox_limits ?? [],
  };
  // The projectless amount is a direct ledger subtotal, not an inference
  // from which projects happen to have sandbox caps. The other-project
  // remainder is a signed disjoint bucket. No-run totals are a separate
  // dimension and must never be added to the project buckets.
  const sandbox = snapshot.sandbox_limits.reduce(
    (sum, line) => sum + num(line.recorded_spend_usd), 0,
  );
  const noProject = signed(num(row.no_project_usd));
  return {
    ...snapshot,
    unattributed_usd: noProject,
    no_run_usd: signed(num(row.no_run_usd)),
    project_no_run_usd: signed(num(row.project_no_run_usd)),
    other_project_usd: signed(num(snapshot.lifetime_usd) - sandbox - noProject),
    ledger: { status: ledgerStatus(counts), ...counts, source_at: sourceAt },
  };
}

/**
 * Sandbox limits and recorded spend, optionally as of a moment (replay).
 * Display aggregation (RCA-3 S1): each project's line counts only its own
 * rows — NULL-project spend is not folded into every line (the Python cap
 * guard keeps the #166 semantics); tenantSpendSnapshot surfaces the
 * projectless subtotal as unattributed_usd and other named-project spend separately.
 */
export async function sandboxSpend(tid: string, asOf: Date | null = null): Promise<SandboxSpend> {
  const s = sql();
  return (await s`
    WITH project_names AS (
      SELECT
        COALESCE(tp.manifest_json->>'name', tp.project) AS project,
        COUNT(*)::int AS shared_projects,
        MIN((tp.manifest_json->>'sandbox_budget_usd')::float8) FILTER (
          WHERE (tp.manifest_json->>'sandbox_budget_usd')::float8 > 0
        ) AS sandbox_limit_usd
      FROM tenant_projects tp
      WHERE tp.tenant_id = ${tid}
      GROUP BY 1
    ),
    sandbox_projects AS (
      SELECT
        project,
        shared_projects,
        CASE WHEN shared_projects = 1 THEN sandbox_limit_usd END AS limit_usd
      FROM project_names
      WHERE sandbox_limit_usd IS NOT NULL
    )
    SELECT
      sp.project,
      sp.limit_usd,
      sp.shared_projects,
      COALESCE(SUM(c.cost_usd), 0)::float8 AS recorded_spend_usd
    FROM sandbox_projects sp
    LEFT JOIN cost_log c
      ON c.tenant_id = ${tid}
      AND c.project = sp.project
        AND NULLIF(c.project, '') IS NOT NULL
      AND (${asOf}::timestamptz IS NULL OR c.ts <= ${asOf}::timestamptz)
      -- Canonical ledger (PR 5 task 5): superseded estimates never count.
      AND NOT (COALESCE(c.payload->>'kind', 'final') = 'estimate' AND EXISTS (
        SELECT 1 FROM cost_log f
        WHERE f.tenant_id = c.tenant_id
          AND f.payload->>'supersedes' = c.payload->>'entry_id'
          AND COALESCE(f.payload->>'kind', 'final') = 'final'
          AND (${asOf}::timestamptz IS NULL OR f.ts <= ${asOf}::timestamptz)
      ))
    GROUP BY sp.project, sp.limit_usd, sp.shared_projects
  `) as SandboxSpend;
}

/**
 * Validate an admission aggregate row. Unlike the display helper `num`
 * (absent/nonfinite reads as 0 for reporting), admission must never treat
 * an unknown total as $0: cost_log.cost_usd is unconstrained DOUBLE
 * PRECISION, so one NaN/±Infinity row makes SUM return a nonfinite total
 * without any query error. A missing row or a nonfinite total throws —
 * the caller fails closed. A genuine SQL COALESCE zero and finite signed
 * corrections pass through at face value (#166).
 *
 * The raw value is validated BEFORE any conversion, against the driver
 * contract: @neondatabase/serverless (lib/db.ts, default options, no
 * custom type parsers) parses float8 (OID 701) with parseFloat, and both
 * admission queries cast their aggregate ::float8 — so a real row's
 * total is ALWAYS a JS number (NaN/±Infinity arrive as nonfinite
 * numbers). Any other shape can only come from a broken adapter, and
 * Number() would coerce several of them to a finite 0 ('' -> 0,
 * false -> 0, [] -> 0, [0] -> 0, '0x0' -> 0) and silently admit a paid
 * call on an unverified $0. Non-number shapes throw as malformed (#166 r3).
 */
function admissionTotal(rows: Array<{ total: unknown }>, scope: string): number {
  const row = rows[0];
  if (!row || row.total === null || row.total === undefined) {
    throw new Error(`agent-chat ${scope} spend unavailable: no aggregate row`);
  }
  const raw = row.total;
  if (typeof raw !== "number") {
    throw new Error(`agent-chat ${scope} spend unavailable: malformed aggregate`);
  }
  if (!Number.isFinite(raw)) {
    throw new Error(`agent-chat ${scope} spend unavailable: nonfinite aggregate`);
  }
  return raw;
}

/**
 * The tenant's agent-chat spend today. `asOf` pins the admission window:
 * the chat route captures one instant per admission and passes it to both
 * spend reads, so the tenant and global checks can never straddle UTC
 * midnight into different days (#166).
 */
export async function agentChatSpendToday(tid: string, asOf?: Date): Promise<number> {
  const s = sql();
  // Canonical ledger bounds (spendWindowBounds): the day is the UTC
  // calendar day, computed in JS and bound as a parameter — never
  // DATE_TRUNC on NOW(), which follows the database session timezone
  // and can shift the window by hours (#166).
  const { dayStart } = spendWindowBounds(asOf ?? new Date());
  const rows = (await s`
    SELECT COALESCE(SUM(cost_usd), 0)::float8 AS total
    FROM cost_log
    WHERE ts >= ${dayStart.toISOString()}::timestamptz
      AND tenant_id = ${tid}
      AND payload->>'surface' = 'agent_chat'
  `) as Array<{ total: number }>;
  return admissionTotal(rows, "tenant");
}

/** Agent-chat spend today across every tenant, for the global cap. */
export async function agentChatSpendTodayAllTenants(asOf?: Date): Promise<number> {
  const s = sql();
  // tenant-scoping: allow-global — the global cap must sum every tenant.
  const { dayStart } = spendWindowBounds(asOf ?? new Date());
  const rows = (await s`
    SELECT COALESCE(SUM(cost_usd), 0)::float8 AS total
    FROM cost_log
    WHERE ts >= ${dayStart.toISOString()}::timestamptz
      AND payload->>'surface' = 'agent_chat'
  `) as Array<{ total: number }>;
  return admissionTotal(rows, "global");
}

const iso = (v: unknown): string | null => {
  if (v === null || v === undefined || v === "") return null;
  const d = v instanceof Date ? v : new Date(String(v));
  return Number.isFinite(d.getTime()) ? d.toISOString() : null;
};

/** Normalize a runs row (timestamps arrive as Date objects from the driver). */
export function toRunRow(r: Record<string, unknown>): RunRow {
  return {
    id: String(r.id),
    project: (r.project as string | null) ?? null,
    kind: String(r.kind),
    parent_id: r.parent_id ? String(r.parent_id) : null,
    title: String(r.title ?? ""),
    actor: (r.actor as string | null) ?? null,
    state: r.state as RunRow["state"],
    waiting_on: (r.waiting_on as RunRow["waiting_on"]) ?? null,
    failure: (r.failure as RunRow["failure"]) ?? null,
    attempts: Number(r.attempts ?? 1),
    heartbeat_at: iso(r.heartbeat_at),
    created_at: iso(r.created_at) ?? "",
    started_at: iso(r.started_at),
    finished_at: iso(r.finished_at),
    updated_at: iso(r.updated_at) ?? "",
    last_step: (r.last_step as string | null) ?? null,
  };
}

export type NowAndWaiting = { live: RunRow[]; last_finished_at: string | null };

/** A project's running, waiting and queued runs, and when the last one finished. */
export async function nowAndWaiting(tid: string, project: string): Promise<NowAndWaiting> {
  const s = sql();
  const [live, last] = await Promise.all([
    s`
      SELECT r.*, (
        SELECT e.step FROM run_events e
        WHERE e.tenant_id = ${tid}::uuid AND e.run_id = r.id
        ORDER BY e.at DESC, e.id DESC LIMIT 1
      ) AS last_step
      FROM runs r
      WHERE r.tenant_id = ${tid}::uuid AND r.project = ${project}
        AND r.state IN ('queued', 'running', 'waiting')
      ORDER BY r.updated_at DESC
      LIMIT 25
    `,
    s`
      SELECT MAX(finished_at) AS at FROM runs
      WHERE tenant_id = ${tid}::uuid AND project = ${project} AND finished_at IS NOT NULL
    `,
  ]);
  const rows = live as Array<Record<string, unknown>>;
  const lastRows = last as Array<{ at: unknown }>;
  return { live: rows.map(toRunRow), last_finished_at: iso(lastRows[0]?.at) };
}

export type RunDetail = {
  run: RunRow;
  parents: RunRow[];
  children: RunRow[];
  events: RunEventRow[];
  cost_usd: number;
};

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** One run with its parent chain (root first), children, events and cost. */
export async function loadRun(tid: string, runId: string): Promise<RunDetail | null> {
  if (!UUID_RE.test(runId)) return null;
  const s = sql();
  const found = (await s`
    SELECT * FROM runs WHERE tenant_id = ${tid}::uuid AND id = ${runId}::uuid
  `) as Array<Record<string, unknown>>;
  if (found.length === 0) return null;
  const [parents, children, events, cost] = await Promise.all([
    s`
      WITH RECURSIVE up AS (
        SELECT p.*, 1 AS depth FROM runs p
        JOIN runs c ON c.parent_id = p.id
        WHERE c.tenant_id = ${tid}::uuid AND c.id = ${runId}::uuid AND p.tenant_id = ${tid}::uuid
        UNION ALL
        SELECT p.*, up.depth + 1 FROM runs p
        JOIN up ON up.parent_id = p.id
        WHERE p.tenant_id = ${tid}::uuid AND up.depth < 20
      )
      SELECT * FROM up ORDER BY depth DESC
    `,
    s`
      SELECT * FROM runs
      WHERE tenant_id = ${tid}::uuid AND parent_id = ${runId}::uuid
      ORDER BY created_at
    `,
    s`
      SELECT id, at, step, status, detail FROM run_events
      WHERE tenant_id = ${tid}::uuid AND run_id = ${runId}::uuid
      ORDER BY at, id
      LIMIT 500
    `,
    runSpend(tid, runId),
  ]);
  return {
    run: toRunRow(found[0]),
    parents: (parents as Array<Record<string, unknown>>).map(toRunRow),
    children: (children as Array<Record<string, unknown>>).map(toRunRow),
    events: (events as Array<Record<string, unknown>>).map((e) => ({
      id: Number(e.id),
      at: iso(e.at) ?? "",
      step: String(e.step),
      status: e.status as RunEventRow["status"],
      detail: (e.detail as Record<string, unknown>) ?? {},
    })),
    cost_usd: cost,
  };
}

/**
 * Live budget holds (beta-project-intelligence I-4b, task 5).
 *
 * A hold reserves headroom before a paid call; it is not spend, so it never
 * enters the totals above. Shown with its age so a hold that outlives its
 * call can't keep budget out of reach unnoticed. A hold whose usage is
 * unknown keeps counting until the operator releases it.
 */
export type LiveHold = {
  id: string;
  project: string;
  operation: string;
  status: "open" | "unknown";
  reason: string | null;
  held_usd: number;
  created_at: string;
};

export type LiveHolds = { holds: LiveHold[]; unreadable: boolean };

export async function tenantLiveHolds(tid: string): Promise<LiveHolds> {
  const s = sql();
  try {
    const rows = (await s`
      SELECT h.id::text AS id, h.project, h.operation, h.status, h.reason,
             -- #166: what a hold consumed is the ledger rows it owns, settled
             -- when each row was written (budget_holds.lineage), as a budget
             -- check counts them: only a verified final takes its estimate
             -- out, and only a verified row's negative cost gives headroom
             -- back. The same rule as budget_holds.committed.held_sql, which
             -- a native test runs against this query.
             GREATEST(h.amount_usd - GREATEST(COALESCE((
               SELECT SUM(CASE WHEN x.cost_usd < 0
                                 AND x.payload->>'lineage' IS DISTINCT FROM 'verified'
                               THEN 0 ELSE x.cost_usd END)
               FROM cost_log x
               WHERE x.tenant_id = h.tenant_id AND x.project = h.project
                 AND x.payload->>'hold_id' = h.id::text
                 AND x.payload->>'lineage' IS DISTINCT FROM 'ambiguous'
                 AND NOT (COALESCE(x.payload->>'kind', 'final') = 'estimate'
                   AND x.payload->>'lineage' IS DISTINCT FROM 'ambiguous' AND EXISTS (
                   SELECT 1 FROM cost_log f WHERE f.tenant_id IS NOT DISTINCT FROM x.tenant_id
                     AND f.project IS NOT DISTINCT FROM x.project
                     AND f.payload->>'supersedes' = x.payload->>'entry_id'
                     AND COALESCE(f.payload->>'kind', 'final') = 'final'
                     AND f.payload->>'lineage' = 'verified'))
             ), 0), 0), 0)::float8 AS held_usd,
             h.created_at
      FROM budget_holds h
      WHERE h.tenant_id = ${tid}::uuid AND h.status IN ('open', 'unknown')
      ORDER BY h.created_at
    `) as Array<Record<string, unknown>>;
    return {
      holds: rows.map((r) => ({
        id: String(r.id),
        project: String(r.project),
        operation: String(r.operation),
        status: r.status === "unknown" ? "unknown" : "open",
        reason: r.reason == null ? null : String(r.reason),
        held_usd: Number(r.held_usd ?? 0),
        created_at: iso(r.created_at) ?? "",
      })),
      unreadable: false,
    };
  } catch (e) {
    // Before migration 0067 there is no table, so there are no holds.
    if ((e as { code?: string })?.code === "42P01") return { holds: [], unreadable: false };
    return { holds: [], unreadable: true };
  }
}
