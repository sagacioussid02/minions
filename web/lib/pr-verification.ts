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
