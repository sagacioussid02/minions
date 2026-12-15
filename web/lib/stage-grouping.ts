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
    };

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
      groups.push({
        kind: "run",
        run_id: event.run_id,
        crew: event.crew,
        project: event.project,
        role: event.role,
        events: block,
        startTs,
        endTs,
        durationMs: new Date(endTs).getTime() - new Date(startTs).getTime(),
        live: liveIds.has(event.run_id),
        failed: block.some((item) => item.event === "crew_failed" || item.error),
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

export type FeedGroup = EventGroup | RitualGroup;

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

export function formatDuration(ms: number): string {
  if (ms < 1000) return "instant";
  const seconds = Math.round(ms / 1000);
  if (seconds < 60) return `${seconds}s`;
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes}m`;
  const hours = Math.round(minutes / 60);
  return `${hours}h`;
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
