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
 */
export interface BuildInfo {
  /** Short commit SHA, or "local" outside a deployment. */
  commit: string;
  /** ISO build timestamp, when the build captured one. */
  builtAt: string | null;
  /** Vercel environment (production / preview / development), or "local". */
  env: string;
}

export function buildInfo(): BuildInfo {
  const sha =
    process.env.MINIONS_BUILD_COMMIT || process.env.VERCEL_GIT_COMMIT_SHA || "";
  return {
    commit: sha ? sha.slice(0, 7) : "local",
    builtAt: process.env.MINIONS_BUILD_TIME || null,
    env: process.env.VERCEL_ENV || "local",
  };
}

export function buildStampLabel(info: BuildInfo): string {
  return info.builtAt
    ? `build ${info.commit} · ${info.builtAt} · ${info.env}`
    : `build ${info.commit} · ${info.env}`;
}
