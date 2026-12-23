/**
 * One definition of "a failure" for every HQ surface (first-user test M3).
 *
 * Home's Failures tile counted five event kinds while the activity River
 * marked nine as "Failed", so HQ said "No new failures" beside two rows
 * reading "Failed". Both now ask this module. And an "Ask your crew" call
 * that errors (the Dec 23 Anthropic credit error) is recorded as an
 * `ask_failed` event, so it counts too.
 *
 * `llm_fallback_unconfigured` is deliberately not a failure: it is an
 * operator's configuration notice ("no fallback AI provider is configured"),
 * not something that failed, and a tenant cannot act on it.
 */

export type FailureLike = { event: string; recovered_at?: string | null };

const ALWAYS: ReadonlySet<string> = new Set([
  "crew_failed",
  "ritual_missed",
  "notification_failed",
  "llm_fallback",
  "site_down",
  "deploy_check_failed",
  "ask_failed",
]);

/** RCA-2 R4: a job failure that later recovered is history, not a failure. */
const UNLESS_RECOVERED: ReadonlySet<string> = new Set(["job_dead", "job_retrying"]);

export function isFailureEvent(e: FailureLike): boolean {
  if (ALWAYS.has(e.event)) return true;
  if (UNLESS_RECOVERED.has(e.event)) return !e.recovered_at;
  return false;
}

/** Every event kind that can count as a failure (for SQL filters and tests). */
export const FAILURE_EVENT_KINDS: readonly string[] = [...ALWAYS, ...UNLESS_RECOVERED];
