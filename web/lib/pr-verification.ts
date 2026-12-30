/**
 * Is a crew-written PR reference real? (#169)
 *
 * HQ used to count and link every `engineer_runs.pr_url` as a real PR. Real
 * PR URLs only come from GitHub API responses, so a URL on a different repo
 * than the project's manifest repo — or text that isn't a PR URL at all — is
 * a bug or a fabricated reference: HQ shows it as unverified and does not
 * count it. Mirrors `src/minions/pr_url_check.py`, which flags the same
 * mismatch at save time (`payload.pr_url_unverified`).
 */

const PR_URL_RE = /^https:\/\/github\.com\/([A-Za-z0-9-]+)\/([A-Za-z0-9._-]+)\/pull\/\d+(?:[/?#].*)?$/;

export type PrVerification = { verified: true } | { verified: false; reason: string };

/** `owner/name` of a GitHub pull-request URL, or null if it isn't one. */
export function prUrlRepo(url: string | null | undefined): string | null {
  if (!url) return null;
  const m = PR_URL_RE.exec(url.trim());
  return m ? `${m[1]}/${m[2]}` : null;
}

/**
 * Verify a PR reference against the project's repo. With no known repo (a
 * project HQ has no manifest for) there is nothing to check against, so it
 * stays trusted, as before; a save-time flag always wins.
 */
export function verifyPrUrl(
  url: string | null | undefined,
  projectRepo: string | null | undefined,
  savedFlag?: string | null,
): PrVerification {
  if (savedFlag) return { verified: false, reason: savedFlag };
  const repo = projectRepo?.trim();
  if (!url || !repo) return { verified: true };
  const found = prUrlRepo(url);
  if (found === null) return { verified: false, reason: `not a GitHub pull request URL on ${repo}` };
  if (found.toLowerCase() !== repo.toLowerCase()) {
    return { verified: false, reason: `points at ${found}, not this project's repo ${repo}` };
  }
  return { verified: true };
}

/** Canonical GitHub identity for a verified PR reference; URL aliases share a key. */
export function canonicalPrKey(url: string): string | null {
  const repo = prUrlRepo(url);
  const match = /\/pull\/(\d+)(?:[/?#]|$)/.exec(url.trim());
  const number = match ? Number(match[1]) : NaN;
  return repo && Number.isSafeInteger(number) && number > 0 ? `${repo.toLowerCase()}#${number}` : null;
}

// ---------- #801: the merge read model ----------

/**
 * #801: the one read model of "which PRs merged, and when" that Home's
 * "PRs merged" tile and its "Done without you" list both read.
 *
 * Input is the PR sync's observations (engineer_runs rows). One GitHub PR
 * is one key (canonicalPrKey), however many runs or URL aliases point at
 * it. Its outcome is the latest trustworthy observation:
 *
 * - trustworthy: a valid PR URL on the project's own repository with no
 *   saved unverified flag, a known state (open / merged / closed), and,
 *   for merged, a merge time that parses and is not in the future;
 * - latest: the newest sync stamp (last_synced_at, not in the future) wins;
 *   on an equal stamp a terminal state beats open;
 * - an observation with no sync stamp is used only when the PR has no
 *   stamped one (the crew's own merge writes merged + merged_at without a
 *   sync stamp; a later sync that saw it open supersedes it);
 * - a PR with no trustworthy observation is "unknown", never a confirmed
 *   outcome either way.
 */

export type MergeObservation = {
  pr_url: string | null;
  pr_state: string | null;
  merged_at: unknown;
  last_synced_at: unknown;
  flag: unknown;
  project_repo: string | null;
};

export type MergeState = "merged" | "open" | "closed" | "unknown";

export type MergeOutcome = { state: MergeState; merged_at: string | null };

const STATES = new Set(["open", "merged", "closed"]);

/** A time that parses and is not in the future, as epoch ms; else null. */
export function pastTime(value: unknown, nowMs: number): number | null {
  if (typeof value !== "string" && !(value instanceof Date)) return null;
  const ms = new Date(value as string).getTime();
  return Number.isFinite(ms) && ms <= nowMs ? ms : null;
}

type Candidate = { stamp: number | null; state: MergeState; merged_at: number | null };

export function reconcileMerges(
  observations: readonly MergeObservation[],
  nowMs: number = Date.now(),
): Map<string, MergeOutcome> {
  const best = new Map<string, Candidate>();
  const seen = new Set<string>();
  for (const o of observations) {
    if (!o.pr_url) continue;
    const key = canonicalPrKey(o.pr_url);
    if (!key) continue;
    seen.add(key);
    const flag = typeof o.flag === "string" && o.flag ? o.flag : null;
    if (!o.project_repo || !verifyPrUrl(o.pr_url, o.project_repo, flag).verified) continue;
    const state = o.pr_state ?? "";
    if (!STATES.has(state)) continue;
    const mergedAt = state === "merged" ? pastTime(o.merged_at, nowMs) : null;
    if (state === "merged" && mergedAt === null) continue;
    const c: Candidate = { stamp: pastTime(o.last_synced_at, nowMs), state: state as MergeState, merged_at: mergedAt };
    const prior = best.get(key);
    if (!prior || better(c, prior)) best.set(key, c);
  }
  const out = new Map<string, MergeOutcome>();
  for (const key of seen) {
    const c = best.get(key);
    out.set(
      key,
      c
        ? { state: c.state, merged_at: c.merged_at === null ? null : new Date(c.merged_at).toISOString() }
        : { state: "unknown", merged_at: null },
    );
  }
  return out;
}

function better(c: Candidate, prior: Candidate): boolean {
  // A stamped observation always beats an unstamped one.
  if (c.stamp !== null && prior.stamp === null) return true;
  if (c.stamp === null && prior.stamp !== null) return false;
  if (c.stamp !== null && prior.stamp !== null && c.stamp !== prior.stamp) return c.stamp > prior.stamp;
  // Equal stamps (or both unstamped): a terminal state beats open; between
  // two merges, the earliest merge time is the merge.
  if (prior.state === "open" && c.state !== "open") return true;
  if (c.state === "merged" && prior.state === "merged") {
    return (c.merged_at ?? Infinity) < (prior.merged_at ?? Infinity);
  }
  return false;
}

/** Every merge time in the model, one per PR. */
export function mergeTimes(model: ReadonlyMap<string, MergeOutcome>): string[] {
  const out: string[] = [];
  for (const m of model.values()) if (m.state === "merged" && m.merged_at) out.push(m.merged_at);
  return out.sort();
}

/**
 * How near a merge action and the PR's merge time must be for the action to
 * be the merge (#801, Dot r1): an old attempt is not credited for a merge
 * that happened later by other hands.
 */
export const CAUSAL_MERGE_MS = 15 * 60_000;

export type MergeAttemptOutcome = "merged" | "merged_later" | "open" | "closed" | "unknown";

/** What became of one crew merge action, from the model. */
export function mergeAttemptOutcome(
  actionAtMs: number,
  outcome: MergeOutcome | undefined,
): MergeAttemptOutcome {
  if (!outcome || outcome.state === "unknown") return "unknown";
  if (outcome.state !== "merged" || !outcome.merged_at) return outcome.state;
  const merged = new Date(outcome.merged_at).getTime();
  return Math.abs(merged - actionAtMs) <= CAUSAL_MERGE_MS ? "merged" : "merged_later";
}

/**
 * The PR sync's observations for a tenant. No cast in SQL: a malformed
 * timestamp is an untrustworthy observation (pastTime), never a failed page.
 */
export async function loadMergeObservations(
  db: (strings: TemplateStringsArray, ...values: unknown[]) => Promise<unknown>,
  tenantId: string,
): Promise<MergeObservation[]> {
  return (await db`
    SELECT er.pr_url, er.pr_state,
           er.payload->>'merged_at' AS merged_at,
           er.payload->>'last_synced_at' AS last_synced_at,
           er.payload->>'pr_url_unverified' AS flag,
           tp.repo AS project_repo
    FROM engineer_runs er
    LEFT JOIN LATERAL (
      SELECT CASE WHEN COUNT(DISTINCT lower(NULLIF(t.manifest_json->'source'->>'repo', ''))) = 1
                  THEN MIN(NULLIF(t.manifest_json->'source'->>'repo', '')) END AS repo
      FROM tenant_projects t
      WHERE t.tenant_id = ${tenantId}
        AND COALESCE(t.manifest_json->>'name', t.project) = er.project
    ) tp ON TRUE
    WHERE er.tenant_id = ${tenantId} AND er.pr_url IS NOT NULL
  `) as MergeObservation[];
}
