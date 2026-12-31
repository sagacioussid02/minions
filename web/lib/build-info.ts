/**
 * Build stamp (One Source of Truth PR 1): which build is serving HQ.
 *
 * The commit comes from Vercel's `VERCEL_GIT_COMMIT_SHA` (present at build
 * and runtime); the build time is captured by `next.config.ts` into
 * `MINIONS_BUILD_TIME` at build time, since Vercel exposes no build-time
 * env var at runtime. Locally both are absent and the stamp honestly
 * reads "local" — the point is that any deployed page can answer
 * "which build am I?" so a stale or divergent deployment is visible
 * instead of masquerading as the same console.
 *
 * The stamp also carries the serving deployment's ID
 * (`VERCEL_DEPLOYMENT_ID`, "local" outside Vercel) and the host label
 * of the database the server resolved (see `dbHostLabel`) — so a load
 * can answer "which deployment and which database served me?" from
 * the footer alone, without exposing any credential material.
 */
export interface BuildInfo {
  /** Short commit SHA, or "local" outside a deployment. */
  commit: string;
  /** ISO build timestamp, when the build captured one. */
  builtAt: string | null;
  /** Vercel environment (production / preview / development), or "local". */
  env: string;
  /** Vercel deployment ID for this deployment, or "local" outside Vercel. */
  deploymentId: string;
  /**
   * Host label ONLY of the database the server's DB client uses — never
   * the connection string, credentials, port, database name, or query.
   * "db unknown" when the URL is missing or malformed.
   */
  dbHost: string;
}

/** Fallback label when no usable database host can be parsed. */
export const DB_HOST_UNKNOWN = "db unknown";

/**
 * Reduce a database connection string to its HOST segment only.
 *
 * Server-side only: callers must render/send just the returned label,
 * never the input. Parsing uses the WHATWG URL parser; a missing or
 * malformed value yields "db unknown" — this never throws and never
 * falls back to printing any part of the raw value.
 */
export function dbHostLabel(rawUrl: string | null | undefined): string {
  if (!rawUrl) return DB_HOST_UNKNOWN;
  try {
    const host = new URL(rawUrl).hostname;
    return host || DB_HOST_UNKNOWN;
  } catch {
    return DB_HOST_UNKNOWN;
  }
}

/**
 * Host label for the connection string the DB client actually uses,
 * resolved exactly as `web/lib/db.ts` resolves it:
 * MINIONS_DATABASE_URL ?? DATABASE_URL.
 */
export function servingDbHostLabel(): string {
  return dbHostLabel(
    process.env.MINIONS_DATABASE_URL ?? process.env.DATABASE_URL,
  );
}

/**
 * Host and database name of the connection the reader uses (#772),
 * resolved exactly as `web/lib/db.ts` does (MINIONS_DATABASE_URL ??
 * DATABASE_URL) — not the writer stamp's opposite precedence. The
 * database name keeps only [A-Za-z0-9_-]; never credentials, port or
 * query. "db unknown" when the URL is missing or malformed.
 */
export function dbEndpointLabel(rawUrl: string | null | undefined): string {
  const host = dbHostLabel(rawUrl);
  if (host === DB_HOST_UNKNOWN || !rawUrl) return DB_HOST_UNKNOWN;
  let name = "";
  try {
    name = decodeURIComponent(new URL(rawUrl).pathname.replace(/^\//, ""));
  } catch {
    name = "";
  }
  name = name.replace(/[^A-Za-z0-9_-]/g, "").slice(0, 63);
  return name ? `${host}/${name}` : host;
}

export function servingDbEndpointLabel(): string {
  return dbEndpointLabel(process.env.MINIONS_DATABASE_URL ?? process.env.DATABASE_URL);
}

export function buildInfo(): BuildInfo {
  const sha =
    process.env.MINIONS_BUILD_COMMIT || process.env.VERCEL_GIT_COMMIT_SHA || "";
  return {
    commit: sha ? sha.slice(0, 7) : "local",
    builtAt: process.env.MINIONS_BUILD_TIME || null,
    env: process.env.VERCEL_ENV || "local",
    // On Vercel a missing deployment id is unknown, not local (#772).
    deploymentId:
      process.env.VERCEL_DEPLOYMENT_ID ||
      (process.env.VERCEL || process.env.VERCEL_ENV ? "unknown" : "local"),
    dbHost: servingDbHostLabel(),
  };
}

export function buildStampLabel(info: BuildInfo): string {
  const base = info.builtAt
    ? `build ${info.commit} · ${info.builtAt} · ${info.env}`
    : `build ${info.commit} · ${info.env}`;
  return `${base} · dpl ${info.deploymentId} · db ${info.dbHost}`;
}
