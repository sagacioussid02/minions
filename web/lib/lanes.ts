/**
 * Lanes (openspec always-busy-crew, task 1): what each of a project's nine
 * lanes is doing, from records only.
 *
 * A lane is `working` only when a task is in progress, an initiative item was
 * started, or a PR is under crew review. It is `queued` when ready work is
 * waiting. Otherwise it is `idle` and says why, from the sweep record or from
 * what the project's own tables hold. No timer, no guess: a lane that has
 * never been swept says so.
 *
 * Pure derivations here; `loadLaneBoard` is the one read. The Python side
 * (src/minions/lanes/model.py) owns the sweep record and the same mapping;
 * scripts/lanes-test.cjs fails if the two drift.
 */

import { timeAgo } from "./lively-home";

export const LANES = [
  "feature",
  "bug",
  "review",
  "security",
  "devops",
  "maintainability",
  "infrastructure",
  "incident",
  "enhancement",
] as const;
export type Lane = (typeof LANES)[number];

export const LANE_LABEL: Record<Lane, string> = {
  feature: "Features",
  bug: "Bug fixes",
  review: "Review",
  security: "Security",
  devops: "DevOps",
  maintainability: "Maintainability",
  infrastructure: "Infrastructure",
  incident: "Incidents",
  enhancement: "Enhancements",
};

/** Which lane each initiative collector sweeps. Mirrors COLLECTOR_LANE in Python. */
export const COLLECTOR_LANE: Record<string, Lane> = {
  health: "incident",
  ci: "devops",
  workflows: "devops",
  dependabot: "infrastructure",
  hotspots: "maintainability",
  todo: "maintainability",
  hygiene: "maintainability",
  learning: "maintainability",
  preflight: "bug",
  docs: "enhancement",
  security: "security",
};

const TASK_CATEGORY_LANE: Record<string, Lane> = {
  feature: "feature",
  bug: "bug",
  tech_debt: "maintainability",
  ops: "devops",
  docs: "enhancement",
};

const ITEM_KIND_LANE: Record<string, Lane> = {
  feature: "feature",
  bug: "bug",
  tech_debt: "maintainability",
  ops: "devops",
  docs: "enhancement",
  chore: "maintainability",
};

export function laneOfTask(category: string, ownerRole?: string | null): Lane {
  if (ownerRole === "security_champion") return "security";
  return TASK_CATEGORY_LANE[category] ?? "maintainability";
}

export function laneOfItem(kind: string, source?: string | null): Lane {
  if (source && COLLECTOR_LANE[source]) return COLLECTOR_LANE[source];
  return ITEM_KIND_LANE[kind] ?? "maintainability";
}

/** Lanes some sweep or review job actually covers today. */
const SWEPT_LANES: ReadonlySet<Lane> = new Set(Object.values(COLLECTOR_LANE));

export type LaneTask = {
  project: string;
  category: string;
  owner_role: string | null;
  title: string;
  status: string;
  updated_at: string;
};
export type LaneItem = {
  project: string;
  kind: string;
  source: string | null;
  title: string;
  state: string;
  tier: string;
};
export type LaneReview = {
  project: string;
  pr_url: string | null;
  pr_number: number | null;
  review_status: string;
  updated_at: string | null;
};
export type LaneSweepRow = {
  project: string;
  lane: string;
  swept_at: string;
  signals_found: number;
  outcome: string;
  detail: string | null;
};

export type IdleReason =
  | "swept_nothing_found"
  | "swept_signals_waiting"
  | "sweep_failed"
  | "waiting_owner"
  | "paused"
  | "budget_hold"
  | "no_source"
  | "never_swept";

export type LaneWork = { title: string; since: string | null; href: string | null };

export type LaneRow = {
  lane: Lane;
  state: "working" | "queued" | "idle";
  working: LaneWork[];
  queued: number;
  idle: { reason: IdleReason; sweptAt: string | null; detail: string | null } | null;
};

export type LaneInputs = {
  tasks: LaneTask[];
  items: LaneItem[];
  reviews: LaneReview[];
  sweeps: LaneSweepRow[];
  paused: boolean;
  /** The launch budget has put this project's spend on hold (its newest hold event). */
  budgetHeld?: boolean;
};

const WORKING_REVIEWS = new Set(["reviewing", "changes_requested"]);

/** The nine rows for one project, from that project's records. */
export function buildLaneRows(input: LaneInputs): LaneRow[] {
  const working = new Map<Lane, LaneWork[]>();
  const queued = new Map<Lane, number>();
  const ownerWaiting = new Set<Lane>();
  const push = (lane: Lane, w: LaneWork) => working.set(lane, [...(working.get(lane) ?? []), w]);
  const bump = (lane: Lane) => queued.set(lane, (queued.get(lane) ?? 0) + 1);

  for (const t of input.tasks) {
    const lane = laneOfTask(t.category, t.owner_role);
    if (t.status === "in_progress") push(lane, { title: t.title, since: t.updated_at, href: null });
    else if (t.status === "queued") bump(lane);
  }
  for (const i of input.items) {
    const lane = laneOfItem(i.kind, i.source);
    if (i.state === "started") push(lane, { title: i.title, since: null, href: null });
    else if (i.state === "proposed") {
      if (i.tier === "owner") ownerWaiting.add(lane);
      else bump(lane);
    }
  }
  for (const r of input.reviews) {
    if (!WORKING_REVIEWS.has(r.review_status)) continue;
    push("review", {
      title: r.pr_number !== null ? `PR #${r.pr_number}` : "a pull request",
      since: r.updated_at,
      href: r.pr_url,
    });
  }

  const sweepOf = new Map(input.sweeps.map((s) => [s.lane, s]));
  return LANES.map((lane): LaneRow => {
    const w = working.get(lane) ?? [];
    const q = queued.get(lane) ?? 0;
    if (w.length > 0) return { lane, state: "working", working: w, queued: q, idle: null };
    if (q > 0) return { lane, state: "queued", working: [], queued: q, idle: null };
    return { lane, state: "idle", working: [], queued: 0, idle: idleOf(lane, input, sweepOf, ownerWaiting) };
  });
}

function idleOf(
  lane: Lane,
  input: LaneInputs,
  sweepOf: Map<string, LaneSweepRow>,
  ownerWaiting: Set<Lane>,
): NonNullable<LaneRow["idle"]> {
  const sweep = sweepOf.get(lane);
  const at = sweep?.swept_at ?? null;
  if (input.paused) return { reason: "paused", sweptAt: at, detail: null };
  if (input.budgetHeld) return { reason: "budget_hold", sweptAt: at, detail: null };
  if (ownerWaiting.has(lane)) return { reason: "waiting_owner", sweptAt: at, detail: null };
  if (!SWEPT_LANES.has(lane)) return { reason: "no_source", sweptAt: null, detail: null };
  if (!sweep) return { reason: "never_swept", sweptAt: null, detail: null };
  if (sweep.outcome === "nothing_found") {
    return { reason: "swept_nothing_found", sweptAt: at, detail: null };
  }
  if (sweep.outcome === "found") {
    return { reason: "swept_signals_waiting", sweptAt: at, detail: `${sweep.signals_found} found` };
  }
  return { reason: "sweep_failed", sweptAt: at, detail: sweep.detail };
}

/** The one plain line a lane shows. */
export function laneLine(row: LaneRow, nowMs: number): string {
  if (row.state === "working") {
    const first = row.working[0];
    const more = row.working.length > 1 ? ` (+${row.working.length - 1} more)` : "";
    const when = first.since ? ` · ${timeAgo(first.since, nowMs)}` : "";
    return `Working on ${first.title}${more}${when}`;
  }
  if (row.state === "queued") {
    return `${row.queued} ready, not started`;
  }
  const idle = row.idle;
  if (!idle) return "Idle";
  const ago = idle.sweptAt ? timeAgo(idle.sweptAt, nowMs) : null;
  switch (idle.reason) {
    case "swept_nothing_found":
      return `Swept ${ago}, nothing found`;
    case "swept_signals_waiting":
      return `Swept ${ago}, ${idle.detail ?? "signals"} waiting to be triaged`;
    case "sweep_failed":
      return `Couldn't sweep (${ago})${idle.detail ? `: ${idle.detail}` : ""}`;
    case "waiting_owner":
      return "Waiting on you";
    case "paused":
      return "Paused";
    case "budget_hold":
      return "Waiting: launch spend is on hold";
    case "no_source":
      return "Nothing looks at this lane yet";
    case "never_swept":
      return "Not swept yet";
  }
}

export type ProjectLanes = { project: string; rows: LaneRow[] };

type Sql = (strings: TemplateStringsArray, ...values: unknown[]) => Promise<unknown>;

const iso = (v: unknown): string => (v instanceof Date ? v.toISOString() : String(v));

/**
 * Every project's lanes for one tenant. One read per table, all scoped by
 * tenant. Never throws: the board is an extra on Home, and a table that isn't
 * there yet (the sweep migration not applied) must not take Home down.
 */
export async function loadLaneBoard(db: Sql, tenantId: string): Promise<ProjectLanes[] | null> {
  try {
    const [projects, tasks, items, reviews, sweeps, pauses, holds] = await Promise.all([
      db`
        SELECT COALESCE(manifest_json->>'name', project) AS name
        FROM tenant_projects WHERE tenant_id = ${tenantId} ORDER BY 1
      ` as Promise<Array<{ name: string }>>,
      db`
        SELECT project, category, owner_role, title, status, updated_at
        FROM tasks
        WHERE tenant_id = ${tenantId} AND status IN ('in_progress', 'queued')
      ` as Promise<Array<Omit<LaneTask, "updated_at"> & { updated_at: unknown }>>,
      db`
        SELECT project, kind, source, title, state, tier
        FROM initiative_items
        WHERE tenant_id = ${tenantId} AND state IN ('proposed', 'started')
      ` as Promise<LaneItem[]>,
      db`
        SELECT project, pr_url, payload->>'review_status' AS review_status,
               (payload->>'pr_number')::int AS pr_number,
               payload->>'last_synced_at' AS updated_at
        FROM engineer_runs
        WHERE tenant_id = ${tenantId} AND pr_state = 'open'
          AND payload->>'review_status' IN ('reviewing', 'changes_requested')
      ` as Promise<LaneReview[]>,
      db`
        SELECT DISTINCT ON (project, lane) project, lane, swept_at, signals_found, outcome, detail
        FROM lane_sweeps
        WHERE tenant_id = ${tenantId}
        ORDER BY project, lane, swept_at DESC
      ` as Promise<Array<Omit<LaneSweepRow, "swept_at"> & { swept_at: unknown }>>,
      db`
        SELECT project FROM initiative_pauses WHERE tenant_id = ${tenantId}
      ` as Promise<Array<{ project: string }>>,
      db`
        SELECT DISTINCT ON (project) project, payload->>'held' AS held
        FROM activity_log
        WHERE tenant_id = ${tenantId} AND event = 'launch_budget_hold'
        ORDER BY project, ts DESC
      ` as Promise<Array<{ project: string; held: string | null }>>,
    ]);
    const paused = new Set(pauses.map((p) => p.project));
    const budgetHeld = new Set(holds.filter((h) => h.held === "true").map((h) => h.project));
    return projects.map(({ name }) => ({
      project: name,
      rows: buildLaneRows({
        tasks: tasks
          .filter((t) => t.project === name)
          .map((t) => ({ ...t, updated_at: iso(t.updated_at) })),
        items: items.filter((i) => i.project === name),
        reviews: reviews.filter((r) => r.project === name),
        sweeps: sweeps
          .filter((s) => s.project === name)
          .map((s) => ({ ...s, swept_at: iso(s.swept_at) })),
        paused: paused.has(name),
        budgetHeld: budgetHeld.has(name),
      }),
    }));
  } catch (err) {
    console.error("[lanes] could not load the lane board", err);
    return null;
  }
}
