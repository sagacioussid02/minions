/**
 * Technical KPIs on the project page (leadership-kpis tasks 2 and 3). The
 * values are written by the Python daily pass (`kpis/run.py`); the web reads
 * them and lets the owner set a target or turn one off.
 */

/** Same limit as `kpis.model.STALE_AFTER_HOURS`. */
export const STALE_AFTER_HOURS = 36;

export type KpiDefRow = {
  key: string;
  label: string;
  unit: string;
  good: "up" | "down";
  target: number | null;
  active: boolean;
  set_by: string;
};

export type KpiValueRow = {
  key: string;
  day: string; // YYYY-MM-DD
  value: number | null;
  samples: number;
  reason: string | null;
};

export type KpiView = {
  key: string;
  label: string;
  unit: string;
  active: boolean;
  target: number | null;
  /** null: not measured; `reason` says why. */
  value: number | null;
  reason: string | null;
  samples: number;
  /** Latest minus earliest measured value in the window; null with fewer than two. */
  change: number | null;
  /** Whether the change moved the way this KPI wants. */
  better: boolean | null;
  /** Whether the latest value meets the target; null with no target or value. */
  onTarget: boolean | null;
};

export type KpiPanelData = {
  computedAt: string | null;
  stale: boolean;
  kpis: KpiView[];
};

export function isStale(computedAt: string | null, now: number): boolean {
  if (!computedAt) return true;
  const t = Date.parse(computedAt);
  return !Number.isFinite(t) || now - t > STALE_AFTER_HOURS * 3600_000;
}

export function buildKpiPanel(
  defs: KpiDefRow[],
  values: KpiValueRow[],
  computedAt: string | null,
  now: number,
): KpiPanelData {
  const kpis = defs.map((d): KpiView => {
    const rows = values.filter((v) => v.key === d.key).sort((a, b) => a.day.localeCompare(b.day));
    const last = rows[rows.length - 1] ?? null;
    const measured = rows.filter((r) => r.value !== null);
    const first = measured[0] ?? null;
    const latest = last && last.value !== null ? last.value : null;
    const change =
      latest !== null && first && measured.length >= 2 ? round1(latest - (first.value as number)) : null;
    return {
      key: d.key,
      label: d.label,
      unit: d.unit,
      active: d.active,
      target: d.target,
      value: latest,
      reason: latest === null ? (last?.reason ?? "Not computed yet") : null,
      samples: last?.samples ?? 0,
      change,
      better: change === null || change === 0 ? null : (change > 0) === (d.good === "up"),
      onTarget: latest === null || d.target === null ? null : d.good === "up" ? latest >= d.target : latest <= d.target,
    };
  });
  return { computedAt, stale: isStale(computedAt, now), kpis };
}

function round1(n: number): number {
  return Math.round(n * 10) / 10;
}

/** "75 %", "8.5 min". */
export function formatValue(v: number, unit: string): string {
  return unit === "%" ? `${v} %` : unit ? `${v} ${unit}` : String(v);
}

type Db = (strings: TemplateStringsArray, ...values: unknown[]) => Promise<unknown>;

export async function loadKpiPanel(db: Db, tenantId: string, project: string, now = Date.now()): Promise<KpiPanelData | null> {
  const defs = (await db`
    SELECT key, label, unit, good, target, active, set_by FROM project_kpis
    WHERE tenant_id = ${tenantId}::uuid AND project = ${project} AND kind = 'technical'
    ORDER BY created_at, key
  `) as KpiDefRow[];
  if (defs.length === 0) return null;
  const values = (await db`
    SELECT key, day::text AS day, value, samples, reason FROM kpi_values
    WHERE tenant_id = ${tenantId}::uuid AND project = ${project} AND day >= (now() - interval '14 days')::date
    ORDER BY key, day
  `) as KpiValueRow[];
  const c = (await db`
    SELECT computed_at FROM kpi_computed WHERE tenant_id = ${tenantId}::uuid AND project = ${project}
  `) as Array<{ computed_at: Date | string }>;
  const at = c[0]?.computed_at;
  return buildKpiPanel(
    defs.map((d) => ({ ...d, target: d.target === null ? null : Number(d.target) })),
    values.map((v) => ({ ...v, value: v.value === null ? null : Number(v.value) })),
    at ? new Date(at).toISOString() : null,
    now,
  );
}

// ---- Outcome KPIs (task 4): the owner's targets, with the values the owner reports ----

export type OutcomeView = {
  key: string;
  label: string;
  unit: string;
  active: boolean;
  target: number | null;
  value: number | null;
  /** The day the owner last reported a value (YYYY-MM-DD), or null. */
  reportedOn: string | null;
  /** Latest minus the previous report; null with fewer than two. */
  change: number | null;
  onTarget: boolean | null;
};

export function buildOutcomes(defs: KpiDefRow[], values: KpiValueRow[]): OutcomeView[] {
  return defs.map((d) => {
    const rows = values
      .filter((v) => v.key === d.key && v.value !== null)
      .sort((a, b) => a.day.localeCompare(b.day));
    const last = rows[rows.length - 1] ?? null;
    const prev = rows[rows.length - 2] ?? null;
    const value = last ? (last.value as number) : null;
    return {
      key: d.key,
      label: d.label,
      unit: d.unit,
      active: d.active,
      target: d.target,
      value,
      reportedOn: last ? last.day : null,
      change: value !== null && prev ? round1(value - (prev.value as number)) : null,
      onTarget: value === null || d.target === null ? null : d.good === "up" ? value >= d.target : value <= d.target,
    };
  });
}

export async function loadOutcomes(db: Db, tenantId: string, project: string): Promise<OutcomeView[]> {
  const defs = (await db`
    SELECT key, label, unit, good, target, active, set_by FROM project_kpis
    WHERE tenant_id = ${tenantId}::uuid AND project = ${project} AND kind = 'outcome'
    ORDER BY created_at, key
  `) as KpiDefRow[];
  if (defs.length === 0) return [];
  const values = (await db`
    SELECT key, day::text AS day, value, samples, reason FROM kpi_values
    WHERE tenant_id = ${tenantId}::uuid AND project = ${project} AND key LIKE 'outcome:%'
    ORDER BY key, day
  `) as KpiValueRow[];
  return buildOutcomes(
    defs.map((d) => ({ ...d, target: d.target === null ? null : Number(d.target) })),
    values.map((v) => ({ ...v, value: v.value === null ? null : Number(v.value) })),
  );
}
