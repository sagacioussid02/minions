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

/**
 * The strict binding for a dossier PR observation (#534 r3). Unlike
 * `verifyPrUrl` — a legacy helper that trusts a reference when the
 * project's repo is unknown — an observation may be presented as
 * GitHub-confirmed only with provenance: a nonempty canonical repo (the
 * caller supplies it only when the project's manifest names exactly
 * one), and a canonical PR key on that very repo whose number equals
 * the number the owner was asked about. A missing or ambiguous repo, a
 * malformed URL, or a URL naming a different number than the pinned one
 * all leave the observation unconfirmed.
 */
export function dossierObservationVerified(
  url: string | null | undefined,
  projectRepo: string | null | undefined,
  pinnedNumber: number | null | undefined,
): boolean {
  const repo = projectRepo?.trim();
  if (!url || !repo) return false;
  if (pinnedNumber == null || !Number.isSafeInteger(pinnedNumber) || pinnedNumber <= 0) return false;
  const key = canonicalPrKey(url);
  if (!key) return false;
  const hash = key.lastIndexOf("#");
  return key.slice(0, hash) === repo.toLowerCase() && Number(key.slice(hash + 1)) === pinnedNumber;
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

/**
 * #801 r2 (Dot): one outcome per PR from the sync's observations.
 * - An observation whose sync stamp is present but malformed or in the
 *   future is untrustworthy and dropped; a missing stamp is a legacy row,
 *   kept below every stamped one.
 * - A merge time after its own sync stamp is incoherent and dropped.
 * - Among the newest observations (same stamp), merged and closed together
 *   contradict each other: the PR is unknown, whatever order they came in.
 */
export function reconcileMerges(
  observations: readonly MergeObservation[],
  nowMs: number = Date.now(),
): Map<string, MergeOutcome> {
  const all = new Map<string, Candidate[]>();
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
    const rawStamp = o.last_synced_at;
    const missing = rawStamp === null || rawStamp === undefined || rawStamp === "";
    const stamp = missing ? null : pastTime(rawStamp, nowMs);
    if (!missing && stamp === null) continue; // malformed or future stamp
    const mergedAt = state === "merged" ? pastTime(o.merged_at, nowMs) : null;
    if (state === "merged" && mergedAt === null) continue;
    if (mergedAt !== null && stamp !== null && mergedAt > stamp) continue; // incoherent
    const list = all.get(key) ?? [];
    list.push({ stamp, state: state as MergeState, merged_at: mergedAt });
    all.set(key, list);
  }
  const out = new Map<string, MergeOutcome>();
  for (const key of seen) {
    out.set(key, settle(all.get(key) ?? []));
  }
  return out;
}

function settle(cands: readonly Candidate[]): MergeOutcome {
  if (!cands.length) return { state: "unknown", merged_at: null };
  const stamped = cands.filter((c) => c.stamp !== null);
  const pool = stamped.length ? stamped : cands;
  const top = stamped.length ? Math.max(...stamped.map((c) => c.stamp as number)) : null;
  const newest = top === null ? pool : pool.filter((c) => c.stamp === top);
  const states = new Set(newest.map((c) => c.state));
  if (states.has("merged") && states.has("closed")) return { state: "unknown", merged_at: null };
  if (states.has("merged")) {
    const first = Math.min(...newest.filter((c) => c.state === "merged").map((c) => c.merged_at as number));
    return { state: "merged", merged_at: new Date(first).toISOString() };
  }
  return { state: states.has("closed") ? "closed" : "open", merged_at: null };
}

/** Every merge time in the model, one per PR. */
export function mergeTimes(model: ReadonlyMap<string, MergeOutcome>): string[] {
  const out: string[] = [];
  for (const m of model.values()) if (m.state === "merged" && m.merged_at) out.push(m.merged_at);
  return out.sort();
}

/** A merge action may precede GitHub's recorded merge time by this skew at
 * most (#801 r2): clocks differ, but an action never credits a merge that
 * happened before it. */
export const MERGE_CLOCK_SKEW_MS = 2 * 60_000;

export type MergeAttemptOutcome =
  | "merged"
  | "pending_sync"
  | "attribution_unverified"
  | "unverified"
  | "already_merged"
  | "open"
  | "closed"
  | "unknown";

/** The crew's own merge receipt on a ledger row (#801 r2, Dot): the merge
 * writer records GitHub's re-read as ``verified_at`` with the merge commit,
 * or ``verified_via`` settled_merge_state on the recovery path. */
export type MergeReceipt = {
  outcome: string;
  verified_at: unknown;
  merge_commit_sha: unknown;
  verified_via: unknown;
};

const COMMIT = /^[0-9a-f]{40}$/;

export function hasMergeReceipt(r: MergeReceipt, actionAtMs: number, nowMs: number): boolean {
  if (r.outcome !== "merge") return false;
  const at = pastTime(r.verified_at, nowMs);
  if (at === null || at < actionAtMs - MERGE_CLOCK_SKEW_MS) return false;
  const sha = typeof r.merge_commit_sha === "string" ? r.merge_commit_sha : "";
  return COMMIT.test(sha) || r.verified_via === "settled_merge_state";
}

/**
 * What became of one crew merge action (#801 r3, Dot). The only path to
 * "merged" is both: the shared model (the one the tile counts) confirms the
 * PR merged, and the crew's own receipt for that exact PR says GitHub
 * confirmed it, with the merge no later than the receipt (plus clock skew).
 * A receipt the model has not confirmed yet is "pending_sync"; a receipt the
 * model contradicts (open, closed, or contradictory observations) is
 * "unknown"; a row with no canonical PR identity is "unknown".
 */
export function mergeAttemptOutcome(
  actionAtMs: number,
  outcome: MergeOutcome | undefined,
  receipt: MergeReceipt,
  nowMs: number = Date.now(),
  identity: { key: string | null; numberMatches: boolean },
): MergeAttemptOutcome {
  if (receipt.outcome === "merge_unverified") return "unverified";
  if (!identity.key || !identity.numberMatches) return "unknown";
  const mergedMs = outcome?.state === "merged" && outcome.merged_at ? new Date(outcome.merged_at).getTime() : null;
  if (mergedMs !== null && actionAtMs > mergedMs + MERGE_CLOCK_SKEW_MS) return "already_merged";
  if (hasMergeReceipt(receipt, actionAtMs, nowMs)) {
    if (outcome === undefined) return "pending_sync";
    if (outcome.state !== "merged" || mergedMs === null) return "unknown";
    const verifiedMs = pastTime(receipt.verified_at, nowMs) as number;
    // The merge cannot be later than the re-read that confirmed it.
    if (mergedMs > verifiedMs + MERGE_CLOCK_SKEW_MS) return "unknown";
    return "merged";
  }
  if (!outcome || outcome.state === "unknown") return "unknown";
  if (outcome.state !== "merged") return outcome.state;
  return "attribution_unverified";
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
