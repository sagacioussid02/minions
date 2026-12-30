/**
 * "Show me why" evidence (#347 Phase 2): for the feed's claim classes —
 * PR state, site health, failures — derive the evidence HQ already holds
 * for the claim, from the event row itself. Pure functions of the
 * ActivityEvent / SiteHealth payloads; no new queries, no new sources.
 *
 * Honesty contract: an item appears only when the payload actually
 * carries it. When evidence a reader would expect is absent, the panel
 * names it in `missing` instead of papering over the gap — the absence
 * is itself a finding (it is how the Phase 1 inventory found that diff
 * stats are not recorded on activity events).
 */
import type { ActivityEvent, SiteHealth } from "./schemas";
import { effectiveCheckState } from "./sentry";

export type EvidenceItem = { label: string; value: string; href?: string };

export type EventEvidence = {
  kind: "pr" | "health" | "failure";
  /** What the panel is evidence *for*, in the owner's words. */
  title: string;
  items: EvidenceItem[];
  /** Expected evidence this event does not carry. */
  missing: string[];
};

const PR_EVENTS: ReadonlySet<string> = new Set(["pr_opened", "pr_merged"]);
const HEALTH_EVENTS: ReadonlySet<string> = new Set([
  "site_down",
  "site_recovered",
  "deploy_check_failed",
]);
const FAILURE_EVENTS: ReadonlySet<string> = new Set([
  "crew_failed",
  "job_dead",
  "job_retrying",
  "notification_failed",
  "ritual_missed",
  "llm_fallback",
  "llm_fallback_unconfigured",
]);

function str(payload: ActivityEvent["payload"], key: string): string | null {
  const v = payload?.[key];
  return typeof v === "string" && v.length > 0 ? v : null;
}

function num(payload: ActivityEvent["payload"], key: string): number | null {
  const v = payload?.[key];
  return typeof v === "number" && Number.isFinite(v) ? v : null;
}

function baseItems(e: ActivityEvent): EvidenceItem[] {
  const items: EvidenceItem[] = [];
  if (e.project) items.push({ label: "Project", value: e.project });
  if (e.decision_id) {
    items.push({
      label: "Decision",
      value: e.decision_summary ?? e.decision_id.slice(0, 8),
      href: `/hq/decisions/${e.decision_id}`,
    });
  }
  return items;
}

function prEvidence(e: ActivityEvent): EventEvidence {
  const items = baseItems(e);
  const missing: string[] = [];
  const prUrl = str(e.payload, "pr_url");
  if (prUrl) {
    const m = /\/pull\/(\d+)/.exec(prUrl);
    items.push({ label: "Pull request", value: m ? `#${m[1]}` : prUrl, href: prUrl });
  } else {
    missing.push("PR link — not recorded on this event");
  }
  // Diff stats / check output appear only when a payload actually carries
  // them; today none of the writers record them on activity events, so the
  // panel says so rather than inventing numbers.
  const additions = num(e.payload, "additions");
  const deletions = num(e.payload, "deletions");
  const files = num(e.payload, "changed_files") ?? num(e.payload, "files_changed");
  if (additions !== null || deletions !== null || files !== null) {
    const parts: string[] = [];
    if (additions !== null) parts.push(`+${additions}`);
    if (deletions !== null) parts.push(`−${deletions}`);
    if (files !== null) parts.push(`${files} file${files === 1 ? "" : "s"}`);
    items.push({ label: "Diff", value: parts.join(" · ") });
  } else {
    missing.push("diff stats — lines and files changed are not recorded on activity events");
  }
  const checks = str(e.payload, "checks") ?? str(e.payload, "test_output") ?? str(e.payload, "ci_status");
  if (checks) {
    items.push({ label: "Checks", value: checks });
  } else {
    missing.push("check / test output — not recorded on activity events");
  }
  return {
    kind: "pr",
    title: e.event === "pr_merged" ? "Why this counts as merged" : "Why this counts as opened",
    items,
    missing,
  };
}

function healthEvidence(e: ActivityEvent): EventEvidence {
  const items = baseItems(e);
  const missing: string[] = [];
  const url = str(e.payload, "url");
  if (url) items.push({ label: "Checked URL", value: url, href: url });
  else missing.push("the checked URL — not recorded on this event");
  const sha = str(e.payload, "sha");
  if (sha) items.push({ label: "Deploy commit", value: sha.slice(0, 7) });
  if (e.error) items.push({ label: "Probe error", value: e.error });
  else if (e.event !== "site_recovered") {
    missing.push("probe error text — none recorded on this event");
  }
  const emailed = e.payload?.["emailed"];
  if (typeof emailed === "boolean") {
    items.push({ label: "Owner emailed", value: emailed ? "yes" : "no" });
  }
  items.push({ label: "Per-check detail", value: "Sentry page", href: "/hq/sentry" });
  return {
    kind: "health",
    title: "Why this health claim",
    items,
    missing,
  };
}

function failureEvidence(e: ActivityEvent): EventEvidence {
  const items = baseItems(e);
  const missing: string[] = [];
  if (e.error) items.push({ label: "Error", value: e.error });
  else missing.push("error text — none was recorded for this failure");
  const kind = str(e.payload, "kind");
  if (kind) items.push({ label: "Job", value: kind });
  const attempt = num(e.payload, "attempt");
  const maxAttempts = num(e.payload, "max_attempts");
  if (attempt !== null && maxAttempts !== null) {
    items.push({ label: "Attempt", value: `${attempt} of ${maxAttempts}` });
  }
  const step = str(e.payload, "step");
  if (step) items.push({ label: "Fallback step", value: step });
  const model = str(e.payload, "model");
  if (model) items.push({ label: "Model", value: model });
  const expectedAt = str(e.payload, "expected_at");
  if (expectedAt) items.push({ label: "Expected at", value: expectedAt });
  return { kind: "failure", title: "Why this counts as a failure", items, missing };
}

/**
 * The evidence for one feed event, or null when the event is not one of
 * the claim classes (most of the feed is narration, not claims).
 */
export function eventEvidence(e: ActivityEvent): EventEvidence | null {
  if (PR_EVENTS.has(e.event)) return prEvidence(e);
  if (HEALTH_EVENTS.has(e.event)) return healthEvidence(e);
  if (FAILURE_EVENTS.has(e.event)) return failureEvidence(e);
  return null;
}

export type HealthCheckEvidence = {
  project: string;
  label: string;
  state: "verified" | "failing" | "unverified" | "stale";
  /** The HTTP status the probe recorded, when it recorded one (Phase 4:
   * the site-health card's pills read "Verified · 200" from this). */
  status_code: number | null;
  detail: string;
  /** When the newest sample was recorded, and when the check last
   * passed — shown separately from the state so age never hides inside
   * a green pill (#794 re-review). */
  last_check_at: string | null;
  last_ok_at: string | null;
};

/** Compact age for evidence copy ("5 min", "2 h", "3 d"). Display only —
 * the freshness decision itself is lib/sentry's effectiveCheckState. */
function evidenceAge(iso: string, asOf: Date): string | null {
  const t = new Date(iso).getTime();
  if (!Number.isFinite(t)) return null;
  const mins = Math.max(0, Math.round((asOf.getTime() - t) / 60000));
  if (mins < 1) return "just now";
  if (mins < 60) return `${mins} min ago`;
  const hours = Math.round(mins / 60);
  return hours < 48 ? `${hours} h ago` : `${Math.round(hours / 24)} d ago`;
}

/**
 * Per-check evidence behind the digest's health headline, straight from
 * listSiteHealth's samples: the status code, latency, or error the probe
 * actually recorded. An unverified check's "evidence" is the honest
 * absence: declared, never probed.
 */
export function healthCheckEvidence(
  siteHealth: SiteHealth,
  asOf: Date = new Date(),
): HealthCheckEvidence[] {
  const out: HealthCheckEvidence[] = [];
  for (const p of siteHealth.projects) {
    for (const c of p.checks) {
      const label = c.name ?? c.check_path;
      // Reclassify against the one as-of (#794 re-review): a cached
      // payload's stored "verified" is aged here, at render time, with
      // the same calculation Home and Sentry use — never trusted as-is.
      const state = effectiveCheckState(c, asOf);
      let detail: string;
      if (state === "unverified") {
        detail = "declared in the manifest, but no probe sample has been recorded yet";
      } else if (state === "stale") {
        const age = evidenceAge(c.last_check_at, asOf);
        const lastOk = c.last_ok_at ? evidenceAge(c.last_ok_at, asOf) : null;
        detail =
          `the last probe passed${age ? ` ${age}` : ""}, but the newest sample is older than the freshness bound — not counted as verified` +
          (lastOk ? `; last OK ${lastOk}` : "; no successful probe on record");
      } else if (state === "failing") {
        detail =
          c.error ??
          (c.status_code !== null ? `probe returned HTTP ${c.status_code}` : "probe failed");
      } else {
        const parts: string[] = [];
        if (c.status_code !== null) parts.push(`HTTP ${c.status_code}`);
        if (c.latency_ms !== null) parts.push(`${Math.round(c.latency_ms)} ms`);
        detail = parts.length > 0 ? parts.join(" · ") : "probe passed";
      }
      out.push({
        project: p.project,
        label,
        state,
        status_code: c.status_code,
        detail,
        last_check_at: c.last_check_at,
        last_ok_at: c.last_ok_at,
      });
    }
  }
  return out;
}
