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
import { WAITING_QUESTION_STATUSES } from "./decisions-inbox";
import { isFailureEvent } from "./failure-events";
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

/** Feed events that mean the crew found something the owner should know. */
export const FINDING_EVENTS = [
  "audit_finding_created",
  "site_down",
  "deploy_check_failed",
] as const;

export type AwayDigest = {
  /** PRs merged since the watermark. */
  prsMerged: number;
  /**
   * #801: the newest merge in the shared merge read model, so a
   * tile reading "none since your last visit" still says when the last
   * merge was, and never reads as "nothing merged" beside a list of merges.
   */
  lastMergedAt?: string | null;
  /** Findings (audits, site-down, deploy checks) since the watermark. */
  findings: number;
  /** Failures since the watermark. */
  failures: number;
  /** Everything waiting on the owner right now (approvals + questions). */
  needsYou: number;
  /** Site checks actually verified, of the declared total (#309 headline). */
  health: { verified: number; failing: number; unverified: number; total: number };
  /** Spend this week against the cap, from costSummary(). */
  spend: {
    weekUsd: number;
    capUsd: number | null;
    fraction: number | null;
    /** #772: only "recorded" may be read as a dollar figure. */
    status: CostSummary["ledger"]["status"];
  };
  /** Exact cutoff used by both the digest and feed. */
  cutoffIso: string;
  /** Number of new events in the current bounded activity feed. */
  newEventCount: number;
  /** Id of the newest event at or before the watermark (legacy metadata). */
  watermarkEventId: number | null;
};


const FINDING_SET: ReadonlySet<string> = new Set(FINDING_EVENTS);

/** The digest, banner and row highlighting share this strict timestamp boundary. */
export function activitySince(events: ActivityEvent[], cutoffIso: string): ActivityEvent[] {
  const cutoff = Date.parse(cutoffIso);
  return events.filter((e) => Date.parse(e.ts) > cutoff);
}

/**
 * Count what changed since the owner's last visit. `events` must be newest
 * first (listRecentEvents order); the watermark is a timestamp — only events
 * strictly after it count. The feed uses that same cutoff, not insertion
 * order (late-arriving events can have higher ids but older timestamps).
 */
export function digestSince(
  events: ActivityEvent[],
  needsYou: Pick<NeedsYou, "pendingTotal" | "questions">,
  /** headlineCounters().merged_at: merges come from engineer_runs, not the feed. */
  mergedAt: readonly string[],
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

  const cutoffIso = new Date(cutoff).toISOString();
  const newEvents = activitySince(events, cutoffIso);
  const prsMerged = mergedAt.filter((t) => new Date(t).getTime() > cutoff).length;
  let findings = 0;
  let failures = 0;
  let watermarkEventId: number | null = null;
  for (const e of events) {
    const t = new Date(e.ts).getTime();
    if (t > cutoff) {
      if (FINDING_SET.has(e.event)) findings += 1;
      else if (isFailureEvent(e)) failures += 1;
    } else if (watermarkEventId === null) {
      watermarkEventId = e.id;
    }
  }

  // The #309 headline, aggregated over projects: the same checkCounts()
  // the Sentry page renders per project, summed — never a second logic.
  // The digest's own `now` is the as-of (#794 re-review): stored states
  // are reclassified against it, so a cached payload ages here too.
  const health = { verified: 0, failing: 0, unverified: 0, total: 0 };
  for (const p of siteHealth.projects) {
    const c = checkCounts(p, now);
    health.verified += c.verified;
    health.failing += c.failing;
    health.unverified += c.unverified;
    health.total += c.total;
  }

  let lastMs: number | null = null;
  for (const t of mergedAt) {
    const ms = new Date(t).getTime();
    if (Number.isFinite(ms) && (lastMs === null || ms > lastMs)) lastMs = ms;
  }

  return {
    prsMerged,
    lastMergedAt: lastMs === null ? null : new Date(lastMs).toISOString(),
    findings,
    failures,
    // One waiting count, from the same source the needs-you strip uses:
    // pending approvals + open questions, both out of loadNeedsYou.
    needsYou: needsYou.pendingTotal + (needsYou.questions?.total ?? 0),
    health,
    spend: {
      weekUsd: cost.week_to_date_usd,
      capUsd: cost.week_cap_usd,
      fraction: cost.week_cap_usd ? cost.week_to_date_usd / cost.week_cap_usd : null,
      status: cost.ledger.status,
    },
    cutoffIso,
    newEventCount: newEvents.length,
    watermarkEventId,
  };
}

export type PresenceEntry = {
  agentId: string;
  name: string;
  role: string;
  project: string | null;
  status: AgentState["status"];
  /** Presence detail (what it waits on, the PR under review, why assigned). */
  detail: string | null;
  /** The live run, when a run record says one is going. */
  run: { crew: string; summary: string | null; startedAt: string } | null;
  lastEventAt: string | null;
  lastEvent: string | null;
  errored: boolean;
  /**
   * How many further seat instances of this same person were folded into
   * this entry by groupPresenceByPerson (0 for an ungrouped entry). The
   * card renders it as "+N more" so the owner can see the person is
   * active in more than one place without a second card.
   */
  alsoCount: number;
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
      detail: a.detail,
      run: a.live_run
        ? {
            crew: a.live_run.crew,
            summary: a.live_run.decision_summary,
            startedAt: a.live_run.started_at,
          }
        : null,
      lastEventAt: a.last_event_at,
      lastEvent: a.last_event,
      errored: a.errored,
      alsoCount: 0,
    }))
    .sort(
      (x, y) =>
        STATUS_RANK[x.status] - STATUS_RANK[y.status] ||
        (y.lastEventAt ?? "").localeCompare(x.lastEventAt ?? ""),
    );
}

/**
 * One card per PERSON (#520): presenceStrip yields one entry per seat
 * instance — (project, role) — but a person is not a seat. The same
 * named engineer serving two projects arrived as two "Vera — Engineer"
 * cards with her state split across them, and the strip's counts counted
 * instances ("Show all 80 crew" for far fewer people).
 *
 * Identity key: the data names people per role — the agent_names
 * registry resolves an agent id to a person's name, with the shared
 * bench (role@shared) covering projects that never named their own seat
 * — so a person is (display name, role). Entries whose name is only the
 * agent-id fallback (no display name recorded) cannot be shown to be
 * the same person as anything else, so they never group. Distinct seat
 * holders stay distinct: multi-seat names carry their suffix ("Sasha
 * #2"), so they key apart naturally. The known limit of the key: two
 * genuinely different people given the same name for the same role in
 * different projects would fold into one card — the registry is the
 * owner's own naming, and that collision is theirs to rename away.
 *
 * The input is presenceStrip's busiest-first order, so the first
 * instance of a person is the primary and the rest fold into it. That
 * order IS the activity precedence (STATUS_RANK, ties broken by most
 * recent activity): running > blocked > reviewing > assigned >
 * available — a live working status ("Reviewing PR #79") beats an
 * assignment note, which beats last-active, which beats idle. The
 * primary keeps its own agentId (the card's link/avatar), status,
 * detail and run; the folded instances surface only as alsoCount.
 */
export function groupPresenceByPerson(entries: PresenceEntry[]): PresenceEntry[] {
  const byPerson = new Map<string, PresenceEntry>();
  const people: PresenceEntry[] = [];
  for (const e of entries) {
    const key = e.name !== e.agentId ? `person:${e.name}|${e.role}` : `agent:${e.agentId}`;
    const primary = byPerson.get(key);
    if (!primary) {
      const copy = { ...e, alsoCount: 0 };
      byPerson.set(key, copy);
      people.push(copy);
    } else {
      primary.alsoCount += 1;
    }
  }
  return people;
}

/** What an idle agent last did. Anything unlisted is only "Last active". */
const DID: Record<string, string> = {
  scrum_created: "Posted the scrum notes",
  crew_finished: "Finished a work session",
  crew_started: "Started a work session",
  crew_checkin: "Checked in",
  decision_submitted: "Proposed work",
  decision_resolved: "Closed out a decision",
  pr_opened: "Opened a pull request",
  pr_merged: "Merged a pull request",
  audit_finding_created: "Reported a finding",
  question_submitted: "Asked a question",
  question_answered: "Got a question answered",
};

export function timeAgo(iso: string, nowMs: number): string {
  const mins = Math.max(0, Math.floor((nowMs - new Date(iso).getTime()) / 60000));
  if (mins < 1) return "just now";
  if (mins < 60) return `${mins}m ago`;
  if (mins < 60 * 24) return `${Math.floor(mins / 60)}h ago`;
  return `${Math.floor(mins / (60 * 24))}d ago`;
}

/** One plain sentence for a chip. Never an event type or a crew id. */
export function presenceLine(e: PresenceEntry, nowMs: number): string {
  if (e.errored) return "Hit an error. Open Crew to see it";
  if (e.status === "running") {
    if (e.run?.summary) return `Working on: ${e.run.summary}`;
    return e.run ? `In a ${words(e.run.crew)} session` : "Working";
  }
  if (e.status === "blocked") {
    if (!e.detail) return "Blocked";
    return e.detail.startsWith("waiting on ")
      ? `Waiting on the ${words(e.detail.slice("waiting on ".length))}`
      : e.detail;
  }
  if (e.status === "reviewing") {
    return e.detail?.startsWith("PR #") ? `Reviewing ${e.detail}` : "Reviewing a pull request";
  }
  if (e.status === "assigned") return e.detail ? `Assigned: ${e.detail}` : "Has an assignment";
  if (!e.lastEventAt) return "No activity yet";
  const did = (e.lastEvent && DID[e.lastEvent]) || "Last active";
  return `${did} ${timeAgo(e.lastEventAt, nowMs)}`;
}

function words(id: string): string {
  return id.replace(/_/g, " ");
}

/**
 * THE crew count (#791): one definition for every surface that reports a
 * crew total — the Home presence strip, the Roster page and the Floor /
 * Replay bench used to count three different things (people after
 * person-grouping, directory rows, and seats) with two different notions
 * of "active", so the same tenant showed three totals.
 *
 * The definition: the population is the agent directory — the
 * listActiveAgents rows themselves. `total` is the directory count,
 * `acted` is the rows with recorded work (agentHasRecordedWork), `dormant`
 * is the rest. Every surface renders its numbers from crewCounts (and
 * its split from the same predicate), never from a local recount.
 *
 * Recorded work is HISTORY (#797 r6, Dot r5 HOLD): it reads only the
 * snapshot's recorded fields, never live signal (status / in_flight /
 * live_run). A presence patch that flips a never-acted member to
 * "assigned" between polls must not mint recorded work — the first
 * assignment is live signal until the next poll records it. And every
 * surface computes these counts from the POLLED snapshot alone, so
 * Home, Roster and Floor print the same history at the same moment;
 * the SSE overlay is provisional display (chips, dots, cards) only.
 */
export type CrewCounts = { total: number; acted: number; dormant: number };

export function crewCounts(agents: AgentState[]): CrewCounts {
  const acted = agents.filter(agentHasRecordedWork).length;
  return { total: agents.length, acted, dormant: agents.length - acted };
}

/**
 * The person key groupPresenceByPerson folds by, recomputed for a raw
 * directory row: (display name, role) when the row carries a real name,
 * the agent id when it does not (an unnamed row is never shown to be the
 * same person as anything else).
 */
export function crewPersonKey(agent: AgentState): string {
  const name = agent.display_name ?? agent.id;
  return name !== agent.id ? `person:${name}|${agent.role}` : `agent:${agent.id}`;
}

/**
 * The presence strip's split, on the #791 definition: a person is crew
 * when ANY of their directory rows has recorded work — including an idle
 * shared-bench person whose work is in the past (the Roster counts that
 * row active, so the strip must not file the person under "everyone
 * else"). People with no recorded work on any row wait behind the
 * "show everyone" toggle, whose label names both numbers:
 * crewCounts().dormant member rows (the same dormant-member statistic
 * the Roster prints) and the people the click reveals. The chips fold
 * members into people: a dormant row belonging to an acted person is
 * already represented inside that person's crew chip ("+N more"), so
 * the toggle reveals the remaining, wholly-dormant people — `others`.
 */
export function splitCrewByRecordedWork(
  entries: PresenceEntry[],
  agents: AgentState[],
): { crew: PresenceEntry[]; others: PresenceEntry[] } {
  const actedPeople = new Set<string>();
  for (const a of agents) {
    if (agentHasRecordedWork(a)) actedPeople.add(crewPersonKey(a));
  }
  const isCrew = (e: PresenceEntry) =>
    actedPeople.has(
      e.name !== e.agentId ? `person:${e.name}|${e.role}` : `agent:${e.agentId}`,
    );
  return { crew: entries.filter(isCrew), others: entries.filter((e) => !isCrew(e)) };
}

/** Rows of crew chips the Home strip shows before it offers to expand. */
export const CREW_STRIP_COLLAPSED_ROWS = 2;

/**
 * The two-row window over the presence strip (owner direction, Dec 16):
 * Home leads with the crew, but a big crew pushed everything else far
 * down the page, so the strip shows two rows of chips and offers "Show
 * all N crew" for the rest. perRow is the number of chips the rendered
 * first row actually holds at the current viewport width — the strip
 * measures it, this function is the pure math over that measurement.
 * Until a measurement exists (perRow null, e.g. the server render) the
 * window is the whole list; the strip measures before first paint and
 * collapses then. overflows is what decides whether the expand control
 * exists at all: a crew that fits two rows never shows one.
 */
export function crewStripWindow(
  total: number,
  perRow: number | null,
  expanded: boolean,
): { visible: number; hidden: number; overflows: boolean } {
  if (perRow === null || perRow <= 0 || total <= 0) {
    return { visible: Math.max(0, total), hidden: 0, overflows: false };
  }
  const limit = perRow * CREW_STRIP_COLLAPSED_ROWS;
  const overflows = total > limit;
  const visible = expanded || !overflows ? total : limit;
  return { visible, hidden: total - visible, overflows };
}

/** The per-agent patch the presence SSE feed carries (use-presence-feed). */
export type PresencePatch = Pick<AgentState, "status" | "detail" | "in_flight"> & {
  /**
   * When the feed received the frame this patch came from (client
   * clock, ms epoch), stamped by use-presence-feed at receipt. The
   * freshness fence in applyPresenceOverlay compares it against the
   * polled snapshot's fetch time. Optional only so hand-built patches
   * (tests, replay stubs) stay valid — a patch with no stamp cannot be
   * proven stale and always applies.
   */
  observedAt?: number;
};

/**
 * THE way a surface combines its polled rows with the presence SSE
 * overlay for DISPLAY (#797, Dot r2 / Claude HOLD; narrowed r5/r6):
 * the live patch wins over the polled snapshot for what a member's
 * card, chip and dot SAY — never for a count. Recorded-work counts,
 * splits, capacity and loan numbers are computed from the polled
 * snapshot alone on every surface (#797 r5/r6, Dot r4/r5 HOLDs):
 * the overlay is a provisional live signal on a different clock, and
 * two clocks must not be asserted as one simultaneous fact. Cards
 * label their status as that live signal; counts label themselves
 * as the last refreshed snapshot.
 *
 * One reconciliation on top of the plain spread: the poll also carries
 * `live_run` (the "working on: …" record), which the patch does not.
 * When the patch says the run has ended — nothing in flight and a
 * resting status (available / assigned) — a polled live_run is stale
 * and is cleared, or the card keeps saying "available · working on: X"
 * beside a bench that counts the member free. A running / blocked /
 * reviewing patch keeps the run record: those states can still be
 * inside the session the record describes.
 *
 * Freshness fence (#797 r4, Dot r3 HOLD): a patch only wins over a
 * polled row when it is not provably older than that row's snapshot.
 * Callers pass `polledAtMs` — when their polled data was fetched (the
 * query's dataUpdatedAt). A patch the feed received BEFORE that fetch
 * (observedAt < polledAtMs) is already reflected in — or superseded
 * by — the snapshot, so the polled row stands untouched, live_run
 * included. Without the fence, a lingering pre-run "available" patch
 * (e.g. one still held across an SSE reconnect) overwrote a newer
 * polled "running" row, erased its live_run via the reconciliation
 * above, and the bench offered the working member as a loan. The feed
 * complements the fence by clearing its whole overlay on transport
 * error, so nothing stale survives a reconnect at all. A patch with
 * no observedAt stamp cannot be proven stale and always applies;
 * omitting polledAtMs disables the fence (older callers, replay).
 */
export function applyPresenceOverlay(
  agents: AgentState[],
  patches: ReadonlyMap<string, PresencePatch>,
  polledAtMs?: number,
): AgentState[] {
  if (patches.size === 0) return agents;
  return agents.map((agent) => {
    const patch = patches.get(agent.id);
    if (!patch) return agent;
    if (
      polledAtMs !== undefined &&
      patch.observedAt !== undefined &&
      patch.observedAt < polledAtMs
    ) {
      return agent;
    }
    const runEnded =
      !patch.in_flight &&
      (patch.status === "available" || patch.status === "assigned");
    return { ...agent, ...patch, live_run: runEnded ? null : agent.live_run };
  });
}

/**
 * Whether an agent has ever done anything HQ can point at: a run in
 * flight, a live assignment, an error, or any recorded event. Derived
 * only from fields listActiveAgents already returns — no new query.
 */
export function agentHasActivity(a: AgentState): boolean {
  return (
    a.in_flight ||
    a.live_run != null ||
    a.errored ||
    a.status !== "available" ||
    a.last_event_at !== null ||
    (a.recent_events ?? []).length > 0
  );
}

/**
 * Recorded work, history only (#797 r6): the member has work HQ can
 * point at in the snapshot — a recorded event, recent events, an
 * error, or a recorded output / decision. Deliberately EXCLUDES the
 * live-signal fields (status, in_flight, live_run): those say what
 * the member is doing right now, not what they have done, and the
 * presence overlay patches exactly those fields — counting them as
 * history let a provisional SSE frame rewrite the crew's past
 * between polls (Dot r5 HOLD: Home/Roster counted a first SSE
 * assignment as recorded work while the Floor's polled bench did
 * not). crewCounts, the Roster split, the strip split and the bench
 * history dimension all use this predicate over polled rows.
 */
export function agentHasRecordedWork(a: AgentState): boolean {
  return (
    a.errored ||
    a.last_event_at != null ||
    a.last_event != null ||
    a.last_output != null ||
    a.last_error != null ||
    a.last_decision_id != null ||
    (a.recent_events ?? []).length > 0
  );
}

/**
 * The roster split (#347 Phase 3): agents with a track record are the
 * crew a first-time owner meets; configured seats that never acted (the
 * legal / marketing / HR placeholders) wait behind "show everyone",
 * exactly like the presence strip's idle shared agents.
 */
export function splitRoster(agents: AgentState[]): {
  active: AgentState[];
  dormant: AgentState[];
} {
  return {
    active: agents.filter(agentHasRecordedWork),
    dormant: agents.filter((a) => !agentHasRecordedWork(a)),
  };
}

/**
 * Role id (and full agent id) → display name, for surfaces that only
 * hold role ids — the Activity feed's run rows name their agents from
 * their payloads (#347 Phase 3). Built from the roster the Home page
 * already loads; agents without a display name are simply absent, and
 * callers fall back to the prettied role. First seat wins when several
 * agents share a role.
 */
export function agentNameMap(agents: AgentState[]): Record<string, string> {
  const map: Record<string, string> = {};
  for (const a of agents) {
    if (!a.display_name) continue;
    if (!(a.role in map)) map[a.role] = a.display_name;
    map[a.id] = a.display_name;
  }
  return map;
}

/**
 * Roles that answer for the whole crew, in preference order. The Home
 * "Ask your crew" bar talks to one agent — the product owner speaks for
 * the plan, then the manager, then the CEO seat.
 */
/** One project slice of the ask bar's address book (#347 Phase 3). */
export type AskTargetGroup = {
  /** The agents' project, or null for shared/portfolio agents. */
  project: string | null;
  agents: AgentState[];
};

/**
 * Who the ask bar can address (#347 Phase 3): every agent, in presence
 * order (busiest first — the same order the strip shows), grouped by
 * project. The component renders optgroups only when more than one
 * group exists; a single-project tenant sees a flat picker.
 */
export function askTargetGroups(agents: AgentState[]): AskTargetGroup[] {
  const byId = new Map(agents.map((a) => [a.id, a]));
  const groups = new Map<string, AskTargetGroup>();
  for (const entry of presenceStrip(agents)) {
    const agent = byId.get(entry.agentId);
    if (!agent) continue;
    const key = agent.project ?? "";
    let group = groups.get(key);
    if (!group) {
      group = { project: agent.project, agents: [] };
      groups.set(key, group);
    }
    group.agents.push(agent);
  }
  return [...groups.values()];
}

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

/**
 * The canonical waiting-status set lives in decisions-inbox.ts (with the
 * split every question surface must use); re-exported here so existing
 * importers keep working.
 */
export { WAITING_QUESTION_STATUSES };

/**
 * How many questions are waiting on the owner, from the /api/questions
 * list. That list also carries recently-dropped questions (answering one
 * reopens it), so the count filters by status — the same set loadNeedsYou
 * counts server-side, never a second definition.
 */
export function waitingQuestionTotal(questions: Array<{ status: string; kind?: string | null }>): number {
  // #789: merge prompts are merge requests, counted apart.
  return questions.filter((q) => WAITING_QUESTION_STATUSES.has(q.status) && q.kind !== "merge_pr").length;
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
