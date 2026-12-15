/**
 * Derivations for the lively Home (#347 Phase 1): the "While you were away"
 * digest, the crew presence strip, and the "Your instructions" card.
 *
 * Everything here is a pure function of data the existing queries already
 * return (listRecentEvents, headlineCounters, costSummary, listSiteHealth,
 * listActiveAgents, loadNeedsYou, /api/guidance's tenant_projects read).
 * No new data sources: a number on the new Home is the same number its
 * detail page shows, because it is computed from the same rows (#347
 * acceptance: one source of truth).
 */
import { checkCounts } from "./sentry";
import type {
  ActivityEvent,
  AgentState,
  CostSummary,
  SiteHealth,
} from "./schemas";
import type { NeedsYou } from "./needs-you";

/** localStorage key for the per-browser last-visit watermark. */
export const LAST_VISIT_KEY = "minions-hq-last-visit";

/** Feed events that mean a PR landed while the owner was away. */
export const PR_MERGED_EVENT = "pr_merged";

/** Feed events that mean the crew found something the owner should know. */
export const FINDING_EVENTS = [
  "audit_finding_created",
  "site_down",
  "deploy_check_failed",
] as const;

export type AwayDigest = {
  /** PRs merged since the watermark. */
  prsMerged: number;
  /** Findings (audits, site-down, deploy checks) since the watermark. */
  findings: number;
  /** Failures since the watermark. */
  failures: number;
  /** Everything waiting on the owner right now (approvals + questions). */
  needsYou: number;
  /** Site checks actually verified, of the declared total (#309 headline). */
  health: { verified: number; failing: number; unverified: number; total: number };
  /** Spend this week against the cap, from costSummary(). */
  spend: { weekUsd: number; capUsd: number; fraction: number };
  /** Id of the newest event at or before the watermark, for the feed divider. */
  watermarkEventId: number | null;
};

const FAILURE_SET: ReadonlySet<string> = new Set([
  "job_dead",
  "job_retrying",
  "crew_failed",
  "notification_failed",
  "ritual_missed",
]);

const FINDING_SET: ReadonlySet<string> = new Set(FINDING_EVENTS);

/**
 * Count what changed since the owner's last visit. `events` must be newest
 * first (listRecentEvents order); the watermark is a timestamp — only events
 * strictly after it count, so the digest and the feed divider (which works
 * on ids from the same list) always agree about what is "new".
 */
export function digestSince(
  events: ActivityEvent[],
  needsYou: Pick<NeedsYou, "pendingTotal" | "questions">,
  cost: CostSummary,
  siteHealth: SiteHealth,
  sinceIso: string | null,
  now: Date = new Date(),
): AwayDigest {
  const sinceMs = sinceIso ? new Date(sinceIso).getTime() : NaN;
  // No usable watermark (first visit on this browser): fall back to the
  // last 24 hours so the digest still answers "what changed", and say so
  // via the card copy (the page knows sinceIso was null).
  const cutoff = Number.isFinite(sinceMs) ? sinceMs : now.getTime() - 24 * 60 * 60 * 1000;

  let prsMerged = 0;
  let findings = 0;
  let failures = 0;
  let watermarkEventId: number | null = null;
  for (const e of events) {
    const t = new Date(e.ts).getTime();
    if (t > cutoff) {
      if (e.event === PR_MERGED_EVENT) prsMerged += 1;
      else if (FINDING_SET.has(e.event)) findings += 1;
      else if (FAILURE_SET.has(e.event)) failures += 1;
    } else if (watermarkEventId === null) {
      watermarkEventId = e.id;
    }
  }

  // The #309 headline, aggregated over projects: the same checkCounts()
  // the Sentry page renders per project, summed — never a second logic.
  const health = { verified: 0, failing: 0, unverified: 0, total: 0 };
  for (const p of siteHealth.projects) {
    const c = checkCounts(p);
    health.verified += c.verified;
    health.failing += c.failing;
    health.unverified += c.unverified;
    health.total += c.total;
  }

  return {
    prsMerged,
    findings,
    failures,
    // One waiting count, from the same source the needs-you strip uses:
    // pending approvals + open questions, both out of loadNeedsYou.
    needsYou: needsYou.pendingTotal + (needsYou.questions?.total ?? 0),
    health,
    spend: {
      weekUsd: cost.week_to_date_usd,
      capUsd: cost.week_cap_usd,
      fraction: cost.week_cap_usd > 0 ? cost.week_to_date_usd / cost.week_cap_usd : 0,
    },
    watermarkEventId,
  };
}

export type PresenceEntry = {
  agentId: string;
  name: string;
  role: string;
  project: string | null;
  status: AgentState["status"];
  /** Plain-words "doing now": presence detail, else the live run's summary. */
  doing: string | null;
  /** When the current run started (live runs only) — the client ticks it. */
  startedAt: string | null;
  lastEventAt: string | null;
  errored: boolean;
};

const STATUS_RANK: Record<AgentState["status"], number> = {
  running: 0,
  blocked: 1,
  reviewing: 2,
  assigned: 3,
  available: 4,
};

/**
 * The presence strip: one entry per active agent, busiest first. "What is
 * this agent doing right now" is the presence answer listActiveAgents
 * already computes (status + detail, mirrored from the Python presence
 * model) — the strip renders it, it does not re-derive it.
 */
export function presenceStrip(agents: AgentState[]): PresenceEntry[] {
  return agents
    .map((a) => ({
      agentId: a.id,
      name: a.display_name ?? a.id,
      role: a.role,
      project: a.project,
      status: a.status,
      doing: a.detail ?? a.live_run?.decision_summary ?? a.last_event,
      startedAt: a.live_run?.started_at ?? null,
      lastEventAt: a.last_event_at,
      errored: a.errored,
    }))
    .sort(
      (x, y) =>
        STATUS_RANK[x.status] - STATUS_RANK[y.status] ||
        (y.lastEventAt ?? "").localeCompare(x.lastEventAt ?? ""),
    );
}

/**
 * Roles that answer for the whole crew, in preference order. The Home
 * "Ask your crew" bar talks to one agent — the product owner speaks for
 * the plan, then the manager, then the CEO seat.
 */
export const CREW_INTERLOCUTOR_ROLES = ["product_owner", "manager", "ceo"] as const;

/**
 * Who answers the Home ask-bar: the highest-preference crew-spokesperson
 * role on the roster, else the busiest active agent (presence order).
 * Null when the roster is empty — the bar hides rather than guessing.
 */
export function crewInterlocutor(agents: AgentState[]): AgentState | null {
  if (agents.length === 0) return null;
  const ordered = presenceStrip(agents);
  for (const role of CREW_INTERLOCUTOR_ROLES) {
    const hit = ordered.find((e) => e.role === role);
    if (hit) return agents.find((a) => a.id === hit.agentId) ?? null;
  }
  const first = ordered[0];
  return (first && agents.find((a) => a.id === first.agentId)) || agents[0];
}

/** Question statuses that count as "waiting on the owner" (loadNeedsYou). */
export const WAITING_QUESTION_STATUSES: ReadonlySet<string> = new Set([
  "open",
  "escalated",
  "asked",
]);

/**
 * How many questions are waiting on the owner, from the /api/questions
 * list. That list also carries recently-dropped questions (answering one
 * reopens it), so the count filters by status — the same set loadNeedsYou
 * counts server-side, never a second definition.
 */
export function waitingQuestionTotal(questions: Array<{ status: string }>): number {
  return questions.filter((q) => WAITING_QUESTION_STATUSES.has(q.status)).length;
}

/** One project's owner guidance, as read from tenant_projects. */
export type ProjectGuidance = { project: string; name: string; guidance: string };

/**
 * The "Your instructions" card only claims what the data holds: projects
 * with guidance actually written. Empty guidance is not an instruction.
 */
export function instructedProjects(projects: ProjectGuidance[]): ProjectGuidance[] {
  return projects.filter((p) => p.guidance.trim().length > 0);
}
