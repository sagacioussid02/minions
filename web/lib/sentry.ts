/**
 * Tenant Site Sentry in HQ (epic #262, openspec tenant-site-sentry D6).
 *
 * `loadSentryTargets` says what each project is (or isn't yet) monitoring:
 * the URL, where it came from, and the latest Sentry job's outcome, which is
 * how HQ knows "waiting for the Deployments permission" without asking
 * GitHub. `siteTile` turns targets plus the latest samples into the one line
 * the Home "Needs you" strip shows, worst state first.
 */
import type { SiteHealth } from "./schemas";

type Sql = (strings: TemplateStringsArray, ...values: unknown[]) => Promise<unknown>;

export type SentryTarget = {
  /** The manifest's display name, which is what samples are filed under. */
  project: string;
  repo: string | null;
  url: string | null;
  /** "deployment" for a URL taken from the repo's own deployments. */
  source: string | null;
  seenAt: string | null;
  /** The latest finished Sentry job's outcome line, if any. */
  lastOutcome: string | null;
  lastRunAt: string | null;
};

function iso(v: unknown): string | null {
  if (v == null) return null;
  return v instanceof Date ? v.toISOString() : String(v);
}

export async function loadSentryTargets(db: Sql, tenantId: string): Promise<SentryTarget[]> {
  const rows = (await db`
    SELECT
      COALESCE(tp.manifest_json->>'name', tp.project) AS project,
      tp.manifest_json->'source'->>'repo' AS repo,
      tp.manifest_json->'deploy'->>'production_url' AS url,
      tp.manifest_json->'deploy'->>'production_url_source' AS source,
      tp.manifest_json->'deploy'->>'production_url_seen_at' AS seen_at,
      j.outcome AS last_outcome,
      j.finished_at AS last_run_at
    FROM tenant_projects tp
    LEFT JOIN LATERAL (
      SELECT outcome, finished_at FROM jobs
      WHERE jobs.tenant_id = tp.tenant_id AND jobs.project = tp.project
        AND jobs.kind = 'site_sentry' AND jobs.status = 'succeeded'
      ORDER BY finished_at DESC
      LIMIT 1
    ) j ON TRUE
    WHERE tp.tenant_id = ${tenantId}::uuid
    ORDER BY 1
  `) as Array<Record<string, unknown>>;
  return rows.map((r) => ({
    project: String(r.project),
    repo: (r.repo as string | null) ?? null,
    url: (r.url as string | null) ?? null,
    source: (r.source as string | null) ?? null,
    seenAt: iso(r.seen_at),
    lastOutcome: (r.last_outcome as string | null) ?? null,
    lastRunAt: iso(r.last_run_at),
  }));
}

/** A target's URL counts only when it came from the repo's deployments. */
export function monitoredUrl(t: SentryTarget): string | null {
  return t.source === "deployment" && t.url ? t.url : null;
}

/** What to do when a project has no monitored URL yet. */
export function setupHint(t: SentryTarget): { text: string; tone: "muted" | "attention" } {
  if (!t.repo) return { text: "Not on GitHub, so there's no deployment to watch.", tone: "muted" };
  if (t.lastOutcome?.includes("Deployments permission")) {
    return {
      text: "Approve the GitHub App's Deployments permission to turn on Sentry.",
      tone: "attention",
    };
  }
  if (t.lastOutcome?.includes("no successful production deployment")) {
    return {
      text: "No deployment yet. Publish the repo (GitHub Pages works) and Sentry picks it up.",
      tone: "muted",
    };
  }
  return { text: "Looking for this repo's deployments…", tone: "muted" };
}

export type SiteTile = {
  tone: "muted" | "attention" | "danger";
  text: string;
  detail: string | null;
};

const CERT_WARN_DAYS = 14;

function since(at: string | null, now: Date): string | null {
  if (!at) return null;
  const mins = Math.round((now.getTime() - new Date(at).getTime()) / 60000);
  if (mins < 1) return "just now";
  if (mins < 60) return `${mins} min ago`;
  const hours = Math.round(mins / 60);
  return hours < 48 ? `${hours} h ago` : `${Math.round(hours / 24)} days ago`;
}

/**
 * The Home tile, worst state first: a site down › a certificate about to
 * expire › waiting on the owner to set something up › all up. Null when
 * there is nothing to watch and nothing to set up.
 */
export function siteTile(
  health: SiteHealth,
  targets: SentryTarget[],
  now: Date = new Date(),
): SiteTile | null {
  const down = health.projects.filter((p) => !p.ok);
  if (down.length > 0) {
    const p = down[0];
    const failing = p.checks.find((c) => !c.ok);
    const lastOk = p.checks
      .map((c) => c.last_ok_at)
      .filter((x): x is string => !!x)
      .sort()
      .at(-1);
    const more = down.length > 1 ? ` (+${down.length - 1} more)` : "";
    return {
      tone: "danger",
      text: `${p.project} is down${more}`,
      detail: [
        failing ? `${failing.check_path}: ${failing.error ?? `HTTP ${failing.status_code}`}` : null,
        lastOk ? `last OK ${since(lastOk, now)}` : "never seen up",
      ]
        .filter(Boolean)
        .join(" · "),
    };
  }

  const expiring = health.projects
    .filter((p) => p.cert_days_until !== null && p.cert_days_until <= CERT_WARN_DAYS)
    .sort((a, b) => (a.cert_days_until ?? 0) - (b.cert_days_until ?? 0));
  if (expiring.length > 0) {
    const p = expiring[0];
    const days = p.cert_days_until ?? 0;
    return {
      tone: days <= 7 ? "danger" : "attention",
      text:
        days < 0
          ? `${p.project}'s certificate has expired`
          : `${p.project}'s certificate expires in ${days} day${days === 1 ? "" : "s"}`,
      detail: "Renew it before browsers start refusing the site.",
    };
  }

  const watched = new Set(health.projects.map((p) => p.project));
  const unset = targets.filter((t) => !monitoredUrl(t) && !watched.has(t.project));
  const needsOwner = unset.find((t) => setupHint(t).tone === "attention");
  if (needsOwner) {
    return { tone: "attention", text: "Sentry is off", detail: setupHint(needsOwner).text };
  }

  if (health.projects.length > 0) {
    const latencies = health.projects
      .flatMap((p) => p.checks.map((c) => c.latency_ms))
      .filter((x): x is number => typeof x === "number");
    const worst = latencies.length ? Math.max(...latencies) : null;
    const label =
      health.projects.length === 1 ? `${health.projects[0].project} is up` : `${health.projects.length} sites up`;
    return { tone: "muted", text: label, detail: worst !== null ? `${worst} ms` : null };
  }

  // #300: a URL from the repo's deployments but no sample yet is set up and
  // waiting, never "not configured" and never counted as up.
  const waiting = targets.find((t) => monitoredUrl(t) && !watched.has(t.project));
  if (waiting) {
    return { tone: "muted", text: "Waiting for the first check", detail: monitoredUrl(waiting) };
  }

  const pending = unset.find((t) => t.repo);
  if (pending) return { tone: "muted", text: "No site monitored yet", detail: setupHint(pending).text };
  return null;
}

/** What `/api/site-health` returns: samples plus the targets they belong to,
 * so every surface decides from the same two inputs (#300). */
export type SiteView = SiteHealth & { targets: SentryTarget[] };

/** Sites up out of sites watched. Watched: a monitored target or one with
 * samples (the founder's sites have samples without a tenant target).
 * A target with no sample yet is waiting: in the total, never green. */
export function siteCounts(
  health: SiteHealth,
  targets: SentryTarget[],
): { green: number; total: number; waiting: number } {
  const sampled = new Set(health.projects.map((p) => p.project));
  const waiting = targets.filter((t) => monitoredUrl(t) && !sampled.has(t.project)).length;
  return {
    green: health.projects.filter((p) => p.ok).length,
    total: sampled.size + waiting,
    waiting,
  };
}
