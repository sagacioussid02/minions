/**
 * Founder-only reads for /admin/incidents (openspec self-healing-ops D1b).
 *
 * Platform health, not a tenant's: the incident sweep's heartbeat, the hourly
 * watchdog's, how many due jobs nobody has claimed, and recent incidents.
 * Incident summaries are already redacted; tenant detail stays in
 * incident_impacts and only its count is read here.
 */

type Sql = (strings: TemplateStringsArray, ...values: unknown[]) => Promise<unknown>;

/** Same threshold as the watchdog (src/minions/incidents/watchdog.py STALE). */
export const STALE_MS = 30 * 60 * 1000;

export type Heartbeat = {
  component: string;
  lastRunAt: string;
  lastOkAt: string | null;
  lastError: string | null;
  outageStartedAt: string | null;
  outageReason: string | null;
};

export type IncidentSummary = {
  id: string;
  summary: string;
  severity: "medium" | "high" | "critical";
  status: string;
  regression: boolean;
  firstSeen: string;
  lastSeen: string;
  occurrences: number;
  resolution: string | null;
  tenants: number;
};

export type OpsHealth = {
  sweep: Heartbeat | null;
  watchdog: Heartbeat | null;
  overdue: { count: number; oldest: string | null };
  incidents: IncidentSummary[];
};

export type Freshness = { tone: "ok" | "bad"; label: string };

const iso = (v: unknown): string => (v instanceof Date ? v.toISOString() : String(v));
const isoOrNull = (v: unknown): string | null => (v == null ? null : iso(v));

export function ago(then: string, now: Date): string {
  const minutes = Math.max(0, Math.floor((now.getTime() - new Date(then).getTime()) / 60000));
  if (minutes < 1) return "just now";
  if (minutes < 120) return `${minutes} min ago`;
  const hours = Math.floor(minutes / 60);
  return hours < 48 ? `${hours} h ago` : `${Math.floor(hours / 24)} days ago`;
}

/** The sweep is healthy when it succeeded within STALE_MS; red otherwise. */
export function sweepFreshness(hb: Heartbeat | null, now: Date): Freshness {
  if (!hb) return { tone: "bad", label: "never ran" };
  if (!hb.lastOkAt) return { tone: "bad", label: `never succeeded (last tried ${ago(hb.lastRunAt, now)})` };
  const stale = now.getTime() - new Date(hb.lastOkAt).getTime() > STALE_MS;
  if (!stale) return { tone: "ok", label: `last ran ${ago(hb.lastOkAt, now)}` };
  const stillTrying = now.getTime() - new Date(hb.lastRunAt).getTime() <= STALE_MS;
  return {
    tone: "bad",
    label: stillTrying
      ? `failing since ${ago(hb.lastOkAt, now)}`
      : `stopped: last ran ${ago(hb.lastRunAt, now)}`,
  };
}

/** The watchdog runs hourly; give it two hours before it reads as stopped. */
export function watchdogFreshness(hb: Heartbeat | null, now: Date): Freshness {
  if (!hb) return { tone: "bad", label: "never ran" };
  const late = now.getTime() - new Date(hb.lastRunAt).getTime() > 2 * 60 * 60 * 1000;
  return { tone: late ? "bad" : "ok", label: `last looked ${ago(hb.lastRunAt, now)}` };
}

export function heartbeatFromRow(r: Record<string, unknown>): Heartbeat {
  return {
    component: String(r.component),
    lastRunAt: iso(r.last_run_at),
    lastOkAt: isoOrNull(r.last_ok_at),
    lastError: (r.last_error as string | null) ?? null,
    outageStartedAt: isoOrNull(r.outage_started_at),
    outageReason: (r.outage_reason as string | null) ?? null,
  };
}

export async function readOpsHealth(db: Sql, now: Date): Promise<OpsHealth> {
  const beats = (await db`
    SELECT component, last_run_at, last_ok_at, last_error, outage_started_at, outage_reason
    FROM ops_heartbeats
  `) as Record<string, unknown>[];
  const byName = new Map(beats.map((r) => [String(r.component), heartbeatFromRow(r)]));

  // tenant-scoping: allow-global — founder-only platform health across every tenant.
  const due = (await db`
    SELECT COUNT(*)::int AS count, MIN(run_at) AS oldest
    FROM jobs
    WHERE status = 'pending' AND run_at <= ${new Date(now.getTime() - STALE_MS)}
  `) as { count: number; oldest: unknown }[];

  // tenant-scoping: allow-global — only the number of affected tenants, never which.
  const rows = (await db`
    SELECT i.id, i.summary, i.severity, i.status, i.regression, i.first_seen, i.last_seen,
           i.occurrences, i.resolution,
           (SELECT COUNT(DISTINCT x.tenant_id)::int FROM incident_impacts x
             WHERE x.incident_id = i.id) AS tenants
    FROM incidents i
    WHERE i.status <> 'resolved' OR i.resolved_at >= ${new Date(now.getTime() - 14 * 86400000)}
    ORDER BY (i.status = 'resolved'), i.last_seen DESC
    LIMIT 50
  `) as Record<string, unknown>[];

  return {
    sweep: byName.get("incident_sweep") ?? null,
    watchdog: byName.get("watchdog") ?? null,
    overdue: { count: Number(due[0]?.count ?? 0), oldest: isoOrNull(due[0]?.oldest) },
    incidents: rows.map((r) => ({
      id: String(r.id),
      summary: String(r.summary),
      severity: r.severity as IncidentSummary["severity"],
      status: String(r.status),
      regression: Boolean(r.regression),
      firstSeen: iso(r.first_seen),
      lastSeen: iso(r.last_seen),
      occurrences: Number(r.occurrences ?? 0),
      resolution: (r.resolution as string | null) ?? null,
      tenants: Number(r.tenants ?? 0),
    })),
  };
}
