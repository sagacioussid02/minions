/**
 * Tenant Site Sentry in HQ (epic #262, openspec tenant-site-sentry D6).
 *
 * `loadSentryTargets` says what each project is (or isn't yet) monitoring:
 * the URL, where it came from, and the latest Sentry job's outcome, which is
 * how HQ knows "waiting for the Deployments permission" without asking
 * GitHub. `siteTile` turns targets plus the latest samples into the one line
 * the Home "Needs you" strip shows, worst state first.
 */
import type { SiteHealth, SiteHealthCheck, SiteHealthProject } from "./schemas";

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

/**
 * Sentry probes run every 10 minutes (#262). A check whose newest sample
 * is older than two probe cadences has stopped reporting: its last pass
 * is stale evidence, not current health (#794). One bound, shared by the
 * query that stamps check states (lib/queries listSiteHealth) and every
 * surface that renders them.
 */
export const SENTRY_PROBE_INTERVAL_MS = 10 * 60 * 1000;
export const SITE_HEALTH_STALE_AFTER_MS = 2 * SENTRY_PROBE_INTERVAL_MS;

/** Parse a check timestamp; null when it is missing or not a real time.
 * An unparseable stamp is not evidence of anything (#794 re-review). */
export function parseCheckTime(v: string | null | undefined): number | null {
  if (!v) return null;
  const t = new Date(v).getTime();
  return Number.isFinite(t) ? t : null;
}

/**
 * The state of one sampled check (#794): a failure is a failure at any
 * age; a pass counts as verified only while its sample is fresh — older
 * than the staleness bound it is stale instead. A pass with no valid
 * timestamp, or one stamped in the future, is never verified: the stamp
 * cannot be trusted as current evidence, so it reads stale, not green.
 */
export function siteHealthCheckState(
  ok: boolean,
  lastCheckAt: string | null | undefined,
  now: Date = new Date(),
): "verified" | "failing" | "stale" {
  if (!ok) return "failing";
  const t = parseCheckTime(lastCheckAt);
  if (t === null) return "stale";
  const age = now.getTime() - t;
  if (age < 0) return "stale";
  return age > SITE_HEALTH_STALE_AFTER_MS ? "stale" : "verified";
}

export type EffectiveCheckState = "verified" | "failing" | "unverified" | "stale";

/**
 * The ONE as-of freshness calculation every surface renders by (#794
 * re-review): reclassify a check's stored evidence against an explicit
 * `asOf`, never trusting a state stamped earlier. The server stamps state
 * once at query time and clients keep cached payloads across refetch
 * failures, so a stored "verified" can be arbitrarily old by the time it
 * is rendered — at render time it is verified only if its newest sample
 * is fresh as of `asOf`. Rules:
 * - declared-but-never-sampled (state "unverified", or a state-less row
 *   carrying only the epoch sentinel with zero samples) stays unverified
 *   — monitoring set up, no sample yet; distinct from stale evidence.
 * - a failure is preserved at any age, until a fresh pass replaces it.
 * - positive evidence (state "verified"/"stale", or a state-less legacy
 *   row's raw `ok`) is re-derived from its timestamp: invalid, future,
 *   or older than the bound ⇒ stale, never verified.
 * Callers pass ONE `asOf` per render so every row ages against the same
 * instant — no per-row clock drift.
 */
export function effectiveCheckState(
  check: SiteHealthCheck,
  asOf: Date = new Date(),
): EffectiveCheckState {
  if (check.state === "unverified") return "unverified";
  if (
    check.state == null &&
    (check.samples_24h ?? 0) === 0 &&
    (check.last_check_at == null || check.last_check_at === UNVERIFIED_AT)
  ) {
    return "unverified";
  }
  if (check.state === "failing" || !check.ok) return "failing";
  return siteHealthCheckState(true, check.last_check_at, asOf);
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
      text: "No successful production deployment discovered yet. Publish the repo (GitHub Pages works) and Sentry picks it up.",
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
  const isFailing = (c: SiteHealthCheck) => effectiveCheckState(c, now) === "failing";
  const down = health.projects.filter((p) => p.checks.some(isFailing));
  if (down.length > 0) {
    const p = down[0];
    const failing = p.checks.find(isFailing);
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

  // #309: a project whose declared checks have not all run is not "up" —
  // it is partially verified, and the tile says exactly how far it got.
  // #794: a check whose evidence went stale is not "up" either.
  const partial = health.projects
    .map((p) => ({ p, counts: checkCounts(p, now) }))
    .filter(({ counts }) => counts.unverified > 0 || counts.stale > 0)
    .sort((a, b) => a.counts.verified - b.counts.verified);
  if (partial.length > 0) {
    const { p, counts } = partial[0];
    return {
      tone: "attention",
      text: `${p.project}: ${counts.verified} of ${counts.total} checks verified`,
      detail:
        counts.unverified > 0
          ? "Some checks have not run yet, so Sentry is not counting them as up."
          : "Some checks have not run recently, so Sentry is not counting them as up.",
    };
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

/** A check the tenant declared in their manifest (#309). */
export type DeclaredCheck = { path: string; name: string | null };

/** The declared check set for one project, and whether Sentry monitors it
 * (a production URL that came from the repo's own deployments). */
export type DeclaredProjectChecks = {
  project: string;
  monitored: boolean;
  checks: DeclaredCheck[];
};

const UNVERIFIED_AT = "1970-01-01T00:00:00.000Z";

function unverifiedCheck(dc: DeclaredCheck): SiteHealthCheck {
  return {
    check_path: dc.path,
    name: dc.name,
    state: "unverified",
    ok: false,
    status_code: null,
    latency_ms: null,
    error: null,
    last_check_at: UNVERIFIED_AT,
    last_ok_at: null,
    last_failed_at: null,
    p50_ms_24h: 0,
    p99_ms_24h: 0,
    uptime_24h: 1,
    samples_24h: 0,
    incident: null,
  };
}

/**
 * Fold the manifest's declared checks into the sampled health (#309): the
 * declared set is the denominator. A declared check with a sample keeps it
 * (and gains its declared name); a declared check with no sample appears as
 * **unverified** instead of vanishing — absence must never read as health.
 * A monitored project with no samples at all appears with every check
 * unverified. Projects Sentry doesn't monitor are untouched. A sampled
 * check the manifest no longer declares is dropped: it will never be
 * probed again, so its last-ever sample must not render (as a failure)
 * forever — the stale-sample half of twin's removed `/health` check.
 */
export function mergeDeclaredChecks(
  health: SiteHealth,
  declared: DeclaredProjectChecks[],
): SiteHealth {
  const byProject = new Map(health.projects.map((p) => [p.project, p]));
  for (const d of declared) {
    if (!d.monitored) continue;
    const declaredChecks = d.checks.length > 0 ? d.checks : [{ path: "/", name: null }];
    let project = byProject.get(d.project);
    if (!project) {
      project = {
        project: d.project,
        ok: false,
        checks: [],
        cert_expires_at: null,
        cert_days_until: null,
        cert_severity: null,
      };
      health.projects.push(project);
      byProject.set(d.project, project);
    } else {
      // Subtract before adding: only a project that already has samples
      // can hold a stale one. The project's ok is recomputed from the
      // surviving samples by listSiteHealth's own rule (any surviving
      // failure keeps it false); the declared additions below are
      // unverified and never change it.
      const declaredPaths = new Set(declaredChecks.map((c) => c.path));
      const kept = project.checks.filter((c) => declaredPaths.has(c.check_path));
      if (kept.length !== project.checks.length) {
        project.checks = kept;
        project.ok = kept.every((c) => c.ok);
      }
    }
    for (const dc of declaredChecks) {
      const existing = project.checks.find((c) => c.check_path === dc.path);
      if (existing) {
        if (dc.name) existing.name = dc.name;
      } else {
        project.checks.push(unverifiedCheck(dc));
      }
    }
  }
  return health;
}

/** The one headline every Sentry surface shares (#309): how many of the
 * project's checks are actually verified, with the rest accounted for.
 * A stale check (#794) is accounted separately: it was probed, unlike an
 * unverified one, but its evidence is too old to count as verified. */
export function checkCounts(
  project: SiteHealthProject,
  asOf: Date = new Date(),
): {
  verified: number;
  failing: number;
  unverified: number;
  stale: number;
  total: number;
} {
  let verified = 0;
  let failing = 0;
  let unverified = 0;
  let stale = 0;
  for (const c of project.checks) {
    // Every row is reclassified against the one as-of (#794 re-review):
    // a stored state is a claim from query time, not render-time truth.
    const state = effectiveCheckState(c, asOf);
    if (state === "verified") verified += 1;
    else if (state === "failing") failing += 1;
    else if (state === "stale") stale += 1;
    else unverified += 1;
  }
  return { verified, failing, unverified, stale, total: project.checks.length };
}

/** What `/api/site-health` returns: samples plus the targets they belong to,
 * so every surface decides from the same two inputs (#300). */
export type SiteView = SiteHealth & { targets: SentryTarget[] };

/** Sites up out of sites watched. Watched: a monitored target or one with
 * samples (the founder's sites have samples without a tenant target).
 * A target with no sample yet is waiting: in the total, never green.
 * Green now means every declared check is verified (#309): a project with
 * an unverified check is waiting, one with a failing check is neither,
 * and one whose checks went stale (#794) is waiting, never green. */
export function siteCounts(
  health: SiteHealth,
  targets: SentryTarget[],
  asOf: Date = new Date(),
): { green: number; total: number; waiting: number } {
  const sampled = new Set(health.projects.map((p) => p.project));
  const missing = targets.filter((t) => monitoredUrl(t) && !sampled.has(t.project)).length;
  let green = 0;
  let waitingProjects = 0;
  for (const p of health.projects) {
    const counts = checkCounts(p, asOf);
    if (counts.total > 0 && counts.verified === counts.total) green += 1;
    else if (counts.failing === 0 && (counts.unverified > 0 || counts.stale > 0))
      waitingProjects += 1;
  }
  return { green, total: sampled.size + missing, waiting: waitingProjects + missing };
}
