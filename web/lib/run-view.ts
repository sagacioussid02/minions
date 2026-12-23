/**
 * How a run reads in the console (run-records D6). Pure, so the wording is
 * tested without a database.
 *
 * The honesty rule applies: a line says what is true now (running, waiting on
 * what and since when, stalled where) and never guesses when it will finish.
 */

export type RunState = "queued" | "running" | "waiting" | "succeeded" | "failed" | "cancelled";

export type WaitingOn = {
  kind: string;
  ref?: string | null;
  summary: string;
  since?: string | null;
};

export type Failure = {
  step: string;
  kind: "machinery" | "work" | "policy";
  summary: string;
  evidence?: string;
  attempt?: number;
};

export type RunRow = {
  id: string;
  project: string | null;
  kind: string;
  parent_id: string | null;
  title: string;
  actor: string | null;
  state: RunState;
  waiting_on: WaitingOn | null;
  failure: Failure | null;
  attempts: number;
  heartbeat_at: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  updated_at: string;
  /** The step of the newest event, when the query joined it. */
  last_step?: string | null;
};

export type RunEventRow = {
  id: number;
  at: string;
  step: string;
  status: "started" | "done" | "retried" | "adjusted" | "waiting" | "resumed" | "failed" | "note";
  detail: Record<string, unknown>;
};

/** A running run with no heartbeat for this long is shown as stalled. */
export const STALL_MS = 15 * 60 * 1000;

const ms = (iso: string | null | undefined): number | null => {
  if (!iso) return null;
  const t = Date.parse(iso);
  return Number.isFinite(t) ? t : null;
};

/** "just now", "12m", "3h", "2d": how long ago, never how long to go. */
export function ago(iso: string | null | undefined, now: number): string | null {
  const t = ms(iso);
  if (t === null) return null;
  const s = Math.max(0, Math.floor((now - t) / 1000));
  if (s < 60) return "just now";
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m`;
  const h = Math.floor(m / 60);
  if (h < 48) return `${h}h`;
  return `${Math.floor(h / 24)}d`;
}

/** A running run is stalled when its last sign of life is over 15 minutes old. */
export function isStalled(run: RunRow, now: number): boolean {
  if (run.state !== "running") return false;
  const alive = ms(run.heartbeat_at) ?? ms(run.started_at) ?? ms(run.updated_at);
  return alive !== null && now - alive > STALL_MS;
}

export type NowLine = { tone: "running" | "waiting" | "stalled" | "queued"; text: string };

/** One line for a live run: what it is doing, or what it waits on and since when. */
export function nowLine(run: RunRow, now: number): NowLine {
  if (isStalled(run, now)) {
    const step = run.last_step ?? run.failure?.step ?? null;
    const since = ago(run.heartbeat_at ?? run.started_at ?? run.updated_at, now);
    return {
      tone: "stalled",
      text: `Stalled${step ? ` at ${step}` : ""}${since ? ` · no sign of life for ${since}` : ""}`,
    };
  }
  if (run.state === "waiting" && run.waiting_on) {
    const since = ago(run.waiting_on.since ?? run.updated_at, now);
    return { tone: "waiting", text: `Waiting on ${run.waiting_on.summary}${since ? ` · ${since}` : ""}` };
  }
  if (run.state === "running") {
    const since = ago(run.started_at ?? run.updated_at, now);
    const step = run.last_step ? ` · ${run.last_step}` : "";
    return { tone: "running", text: `Running${step}${since ? ` · started ${since} ago` : ""}` };
  }
  // A run with no events yet says Queued, not a guess.
  return { tone: "queued", text: "Queued" };
}

/** What the strip says with nothing live. */
export function nothingRunningLine(lastFinishedAt: string | null, now: number): string {
  const since = ago(lastFinishedAt, now);
  if (!since) return "Nothing running.";
  return since === "just now"
    ? "Nothing running. The last run finished just now."
    : `Nothing running. The last run finished ${since} ago.`;
}

const STATE_LABEL: Record<RunState, string> = {
  queued: "Queued",
  running: "Running",
  waiting: "Waiting",
  succeeded: "Succeeded",
  failed: "Failed",
  cancelled: "Cancelled",
};

export function stateLabel(state: RunState): string {
  return STATE_LABEL[state] ?? state;
}

const FAILURE_KIND: Record<Failure["kind"], string> = {
  machinery: "Our side broke. Minions retries it; you don't need to act.",
  work: "The work itself failed.",
  policy: "A rule or gate stopped it.",
};

export function failureKindLine(kind: Failure["kind"]): string {
  return FAILURE_KIND[kind] ?? kind;
}

/** Live runs first by state (stalled and running, then waiting, then queued), newest first. */
export function orderLive(runs: RunRow[], now: number): RunRow[] {
  const rank = (r: RunRow) => (isStalled(r, now) ? 0 : r.state === "running" ? 1 : r.state === "waiting" ? 2 : 3);
  return [...runs].sort(
    (a, b) => rank(a) - rank(b) || (ms(b.updated_at) ?? 0) - (ms(a.updated_at) ?? 0),
  );
}

/** One event as a line on the run page. Detail keys match runs/api.py. */
export function eventLine(e: RunEventRow): string {
  const d = e.detail ?? {};
  const say = (k: string) => (typeof d[k] === "string" && d[k] ? String(d[k]) : null);
  const failure = d.failure && typeof d.failure === "object" ? (d.failure as Partial<Failure>) : null;
  switch (e.status) {
    case "started":
      return e.step === "run" ? "Started" : `Started ${e.step}`;
    case "done":
      return e.step === "run" ? "Finished" : `Finished ${e.step}`;
    case "retried":
      return `Retried after ${failure?.step ?? e.step} failed${failure?.summary ? `: ${failure.summary}` : ""}`;
    case "adjusted":
      return `Adjusted: ${say("note") ?? e.step}`;
    case "waiting":
      return `Waiting on ${say("summary") ?? e.step}`;
    case "resumed":
      return `Resumed ${e.step}`;
    case "failed": {
      const why = say("summary") ?? say("error");
      return `Failed at ${e.step}${why ? `: ${why}` : ""}`;
    }
    default:
      return say("text") ?? e.step;
  }
}
