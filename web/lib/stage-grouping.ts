import { type ActivityEvent } from "@/lib/schemas";

export type EventGroup =
  | { kind: "single"; event: ActivityEvent }
  | {
      kind: "run";
      run_id: string;
      crew: string | null;
      project: string | null;
      role: string | null;
      events: ActivityEvent[];
      startTs: string;
      endTs: string;
      durationMs: number;
      live: boolean;
      failed: boolean;
      /**
       * #487: the run finished in under a second and its block holds
       * nothing but its own start and finish — no work was recorded, so
       * the run is not work: the headline says so instead of "worked for
       * under a second", and the run never rolls up as work.
       */
      instant: boolean;
      /** Agent role ids on the run, from the events' payloads, in first-seen order. */
      agents: string[];
      /** The Decision this run served, when any event in the run names one. */
      decision_id: string | null;
      decision_summary: string | null;
    };

export type RunGroup = Extract<EventGroup, { kind: "run" }>;

export function groupByRun(events: ActivityEvent[], nowMs = Date.now()): EventGroup[] {
  const liveIds = new Set(liveStartedEvents(events, nowMs).map((event) => event.run_id));
  const groups: EventGroup[] = [];
  let i = 0;
  while (i < events.length) {
    const event = events[i];
    if (!event.run_id) {
      groups.push({ kind: "single", event });
      i += 1;
      continue;
    }

    let j = i;
    while (j < events.length && events[j].run_id === event.run_id) j += 1;
    const block = events.slice(i, j);
    if (block.length === 1 && !liveIds.has(event.run_id)) {
      groups.push({ kind: "single", event: block[0] });
    } else {
      const startTs = block[block.length - 1].ts;
      const endTs = block[0].ts;
      const agents: string[] = [];
      for (const item of block) {
        for (const agent of agentsForEvent(item)) {
          if (!agents.includes(agent)) agents.push(agent);
        }
      }
      const decisionEvent = block.find((item) => item.decision_id);
      const durationMs = new Date(endTs).getTime() - new Date(startTs).getTime();
      const failed = block.some((item) => item.event === "crew_failed" || item.error);
      groups.push({
        kind: "run",
        run_id: event.run_id,
        crew: event.crew,
        project: event.project,
        role: event.role,
        events: block,
        startTs,
        endTs,
        durationMs,
        live: liveIds.has(event.run_id),
        failed,
        instant:
          !failed &&
          durationMs < INSTANT_RUN_MAX_MS &&
          block.some((item) => item.event === "crew_finished") &&
          block.every(
            (item) => item.event === "crew_started" || item.event === "crew_finished",
          ),
        agents,
        decision_id: decisionEvent?.decision_id ?? null,
        decision_summary: decisionEvent?.decision_summary ?? null,
      });
    }
    i = j;
  }
  return groups;
}

export function liveStartedEvents(events: ActivityEvent[], nowMs = Date.now()): ActivityEvent[] {
  const closedRunIds = new Set<string>();
  for (const event of events) {
    if (event.run_id && (event.event === "crew_finished" || event.event === "crew_failed")) {
      closedRunIds.add(event.run_id);
    }
  }
  const cutoffMs = nowMs - 10 * 60 * 1000;
  return events.filter(
    (event) =>
      event.event === "crew_started" &&
      event.run_id !== null &&
      !closedRunIds.has(event.run_id) &&
      new Date(event.ts).getTime() >= cutoffMs,
  );
}

/**
 * Routine ritual bookkeeping (#347 Phase 3): the rows a ritual leaves
 * behind every time it runs, whether or not anything changed. A wall of
 * identical scrum rows is the feed's biggest noise source, and these are
 * the ONLY events rollUpRituals may collapse. Anything an owner acts on —
 * decisions, PRs, failures, questions — has no ritual key and is never
 * rolled up. A scrum run leaves two rows: the notes it published
 * (scrum_created) and the job that recorded it (job_succeeded, kind
 * scrum); both carry the same key so a pair stays together.
 */
export function ritualKey(e: ActivityEvent): string | null {
  if (e.event === "scrum_created") return `scrum|${e.project ?? ""}`;
  if (e.event === "job_succeeded" && e.payload?.["kind"] === "scrum") {
    return `scrum|${e.project ?? ""}`;
  }
  return null;
}

const RITUAL_LABEL: Record<string, string> = { scrum: "Scrum" };

export type RitualGroup = {
  kind: "ritual";
  key: string;
  /** Plain name of the ritual ("Scrum"). */
  label: string;
  project: string | null;
  /** Every event in the run, newest first (feed order). */
  events: ActivityEvent[];
  /** How many times the ritual itself ran — one published-notes row per run. */
  runs: number;
  endTs: string;
  startTs: string;
};

export type FeedGroup = EventGroup | RitualGroup | RunsGroup;

/** Runs shorter than this stay as individual rows: one scrum is news, a wall of them is a pattern. */
export const RITUAL_ROLLUP_MIN = 3;

/**
 * Collapse consecutive same-ritual rows in the grouped feed into one
 * expandable group. Input and output stay newest-first; run groups and
 * non-ritual singles pass through untouched and break a ritual run.
 */
export function rollUpRituals(groups: EventGroup[]): FeedGroup[] {
  const out: FeedGroup[] = [];
  let pending: { key: string; events: ActivityEvent[] } | null = null;
  const flush = () => {
    if (!pending) return;
    if (pending.events.length >= RITUAL_ROLLUP_MIN) {
      const kind = pending.key.split("|")[0];
      const anchors = pending.events.filter((e) => e.event === "scrum_created").length;
      out.push({
        kind: "ritual",
        key: pending.key,
        label: RITUAL_LABEL[kind] ?? kind,
        project: pending.events[0].project,
        events: pending.events,
        runs: anchors > 0 ? anchors : pending.events.length,
        endTs: pending.events[0].ts,
        startTs: pending.events[pending.events.length - 1].ts,
      });
    } else {
      for (const e of pending.events) out.push({ kind: "single", event: e });
    }
    pending = null;
  };
  for (const g of groups) {
    if (g.kind !== "single") {
      flush();
      out.push(g);
      continue;
    }
    const key = ritualKey(g.event);
    if (key === null) {
      flush();
      out.push(g);
      continue;
    }
    if (pending && pending.key === key) {
      pending.events.push(g.event);
    } else {
      flush();
      pending = { key, events: [g.event] };
    }
  }
  flush();
  return out;
}

/**
 * A repeated run of the same crew doing the same kind of work (#347
 * Phase 3): consecutive finished run groups with the same crew and
 * project collapse into one expandable group, the way ritual rows do.
 * Only plain finished runs qualify — a live run is news, a failed run
 * needs its error read, a decision-linked run is the owner's business,
 * and an instant run (#487) recorded no work to count; none of those
 * ever roll up.
 */
export type RunsGroup = {
  kind: "runs";
  key: string;
  crew: string | null;
  project: string | null;
  /** Member run groups, newest first (feed order). */
  groups: RunGroup[];
  /** How many runs the group stands for. */
  runs: number;
  endTs: string;
  startTs: string;
};

/** Runs shorter than this stay as individual rows, same bar as rituals. */
export const RUN_ROLLUP_MIN = 3;

/** The rollup key for a run group, or null when the run must keep its own row. */
export function runRollupKey(g: RunGroup): string | null {
  if (g.live || g.failed || g.decision_id || g.instant) return null;
  return `run|${g.crew ?? ""}|${g.project ?? ""}`;
}

/**
 * Collapse consecutive same-crew, same-project finished run groups into
 * one expandable group. Input and output stay newest-first; anything
 * else (singles, ritual groups, live/failed/decision-linked runs) passes
 * through untouched and breaks a run of runs.
 */
export function rollUpRuns(groups: FeedGroup[]): FeedGroup[] {
  const out: FeedGroup[] = [];
  let pending: { key: string; groups: RunGroup[] } | null = null;
  const flush = () => {
    if (!pending) return;
    if (pending.groups.length >= RUN_ROLLUP_MIN) {
      const first = pending.groups[0];
      out.push({
        kind: "runs",
        key: pending.key,
        crew: first.crew,
        project: first.project,
        groups: pending.groups,
        runs: pending.groups.length,
        endTs: first.endTs,
        startTs: pending.groups[pending.groups.length - 1].startTs,
      });
    } else {
      for (const g of pending.groups) out.push(g);
    }
    pending = null;
  };
  for (const g of groups) {
    if (g.kind !== "run") {
      flush();
      out.push(g);
      continue;
    }
    const key = runRollupKey(g);
    if (key === null) {
      flush();
      out.push(g);
      continue;
    }
    if (pending && pending.key === key) {
      pending.groups.push(g);
    } else {
      flush();
      pending = { key, groups: [g] };
    }
  }
  flush();
  return out;
}

/**
 * #487: a finished run shorter than this that recorded nothing but its
 * own start and finish did no work the feed can show. The bar is the
 * feed's own "under a second" wording: below it, a duration is not
 * evidence of work.
 */
export const INSTANT_RUN_MAX_MS = 1000;

export function formatDuration(ms: number): string {
  if (ms < 1000) return "under a second";
  const seconds = Math.round(ms / 1000);
  if (seconds < 60) return seconds === 1 ? "1 second" : `${seconds} seconds`;
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return minutes === 1 ? "1 minute" : `${minutes} minutes`;
  const hours = Math.round(minutes / 60);
  return hours === 1 ? "1 hour" : `${hours} hours`;
}

/**
 * Who a run group was, in labels an owner can read: the agents' display
 * labels (resolved by the caller's `labelFor` — the roster's display
 * names where known, the prettied role otherwise), with the crew's own
 * label appended when it adds information the agent labels don't carry.
 * Falls back to the crew label, then to "Crew", when no agent is named.
 */
export function runWhoLabel(
  group: RunGroup,
  labelFor: (id: string) => string = (id) => id,
): string {
  const names: string[] = [];
  for (const id of group.agents) {
    const label = labelFor(id);
    if (label && !names.includes(label)) names.push(label);
  }
  const crewLabel = group.crew ? labelFor(group.crew) : null;
  if (names.length === 0) return crewLabel ?? "Crew";
  const who =
    names.length > 3
      ? `${names.slice(0, 3).join(", ")} +${names.length - 3} more`
      : names.join(", ");
  return crewLabel && !names.includes(crewLabel) ? `${who} (${crewLabel})` : who;
}

export type RunHeadline = {
  /** The full header sentence: who, where, and what state the run is in. */
  text: string;
  decisionId: string | null;
  decisionSummary: string | null;
};

/**
 * The run-group header as a sentence the owner can deduce from (#347
 * Phase 3): "Kira, Engineer (Engineering) @ hello-minions — worked for
 * 3 minutes · for Sprint 23 proposal". A live run claims no duration —
 * it says when it started. A failed run says "failed"; its recorded
 * error renders under the header, as before. A run that finished in
 * under a second with nothing recorded (#487) is not work either: it
 * says it ended with no work recorded — the recorded truth, since such
 * a run leaves no failure reason behind to quote. What the run produced
 * is NOT stated: crew runs record no outcome text today, and the
 * headline never invents one.
 */
export function runHeadline(
  group: RunGroup,
  opts: { labelFor?: (id: string) => string; nowMs?: number } = {},
): RunHeadline {
  const who = runWhoLabel(group, opts.labelFor);
  const projectPart = group.project ? ` @ ${group.project}` : "";
  let state: string;
  if (group.live) {
    const elapsed = Math.max(
      0,
      (opts.nowMs ?? Date.now()) - new Date(group.startTs).getTime(),
    );
    state =
      elapsed < 1000
        ? "working now · just started"
        : `working now · started ${formatDuration(elapsed)} ago`;
  } else if (group.failed) {
    state = "failed";
  } else if (group.instant) {
    state = "ended in under a second — no work recorded";
  } else {
    state = `worked for ${formatDuration(group.durationMs)}`;
  }
  const decisionPart = group.decision_summary
    ? ` · for ${group.decision_summary}`
    : "";
  return {
    text: `${who}${projectPart} — ${state}${decisionPart}`,
    decisionId: group.decision_id,
    decisionSummary: group.decision_summary,
  };
}

export function agentsForEvent(event: ActivityEvent): string[] {
  return Array.isArray(event.payload?.["agents"])
    ? (event.payload["agents"] as unknown[]).map((agent) => String(agent))
    : event.role
      ? [event.role]
      : [];
}

export function projectListForEvents(events: ActivityEvent[]): string[] {
  return Array.from(
    new Set(events.map((event) => event.project).filter((project): project is string => Boolean(project))),
  ).sort((a, b) => a.localeCompare(b));
}
