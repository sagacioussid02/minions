/**
 * Who is working a project's sprint, with load and capacity (#294).
 *
 * Everything here is derived from data the Sprint board already loads: the
 * cards' tasks carry the owner agent, the effort size and the status. Points
 * are the effort sizes on the usual Fibonacci scale. Capacity mirrors the
 * planner's own rule — refinement hands one agent at most
 * MAX_WIP_PER_AGENT open tasks (src/minions/crews/refinement.py, env
 * MINIONS_MAX_WIP_PER_AGENT, default 3) — so what the page calls "at
 * capacity" is what the planner will actually refuse to add to.
 */
import type { AgentState, SprintCard, Task } from "./schemas";

export const EFFORT_POINTS: Record<Task["estimated_effort"], number> = {
  xs: 1,
  s: 2,
  m: 3,
  l: 5,
  xl: 8,
};

export function effortPoints(effort: Task["estimated_effort"]): number {
  return EFFORT_POINTS[effort] ?? 3;
}

/** Mirror of MAX_WIP_PER_AGENT in src/minions/crews/refinement.py. */
export const MAX_OPEN_TASKS_PER_AGENT = 3;

const OPEN_STATUSES: ReadonlySet<Task["status"]> = new Set([
  "queued",
  "in_progress",
  "review",
  "blocked",
]);

export type SprintCrewTask = {
  title: string;
  status: Task["status"];
  points: number;
};

export type SprintCrewMember = {
  agent_id: string;
  display_name: string;
  role: string;
  /** Model tier (opus/sonnet/haiku) when the agent has recent activity. */
  model_tier: string | null;
  role_tier: AgentState["role_tier"] | null;
  /** The live roster row when one exists; null for quiet agents. */
  agent: AgentState | null;
  points_taken: number;
  points_done: number;
  done: number;
  in_review: number;
  blocked: number;
  open_tasks: number;
  slots_left: number;
  at_capacity: boolean;
  tasks: SprintCrewTask[];
};

export type SprintCrew = {
  members: SprintCrewMember[];
  unassigned_count: number;
  unassigned_points: number;
};

/**
 * Every task of these cards once (#764). One sprint decision can appear as
 * several cards (one per PR it opened), and every such card carries the
 * decision's whole task list, so flattening the cards counted each task once
 * per card: AaaG's 5 tasks read as 25 in review and 50 points. A task is one
 * task by its id, whichever card it came through.
 */
export function uniqueTasks(cards: SprintCard[]): Task[] {
  const seen = new Map<string, Task>();
  for (const card of cards) {
    for (const t of card.tasks) {
      if (!seen.has(t.id)) seen.set(t.id, t);
    }
  }
  return [...seen.values()];
}

/** A model tier worth showing: "unknown" says nothing, so it is left out. */
function shownTier(tier: string | null | undefined): string | null {
  return tier && tier !== "unknown" ? tier : null;
}

export function buildSprintCrew(cards: SprintCard[], agents: AgentState[]): SprintCrew {
  const byId = new Map(agents.map((a) => [a.id, a]));
  const groups = new Map<string, { tasks: Task[]; role: string; name: string | null }>();
  let unassigned_count = 0;
  let unassigned_points = 0;

  {
    for (const t of uniqueTasks(cards)) {
      if (t.status === "cancelled") continue;
      if (!t.owner_agent_id) {
        if (t.status === "unassigned") {
          unassigned_count += 1;
          unassigned_points += effortPoints(t.estimated_effort);
        }
        continue;
      }
      const g = groups.get(t.owner_agent_id) ?? {
        tasks: [],
        role: t.owner_role,
        name: t.owner_display_name,
      };
      g.tasks.push(t);
      groups.set(t.owner_agent_id, g);
    }
  }

  const members: SprintCrewMember[] = [...groups.entries()]
    .map(([agent_id, g]) => {
      const agent = byId.get(agent_id) ?? null;
      const tasks = g.tasks.map((t) => ({
        title: t.title,
        status: t.status,
        points: effortPoints(t.estimated_effort),
      }));
      const open = g.tasks.filter((t) => OPEN_STATUSES.has(t.status)).length;
      return {
        agent_id,
        display_name: agent?.display_name?.trim() || g.name || agent_id,
        role: agent?.role ?? g.role,
        model_tier: shownTier(agent?.tier),
        role_tier: agent?.role_tier ?? null,
        agent,
        points_taken: tasks.reduce((n, t) => n + t.points, 0),
        points_done: tasks
          .filter((t) => t.status === "done")
          .reduce((n, t) => n + t.points, 0),
        done: g.tasks.filter((t) => t.status === "done").length,
        in_review: g.tasks.filter((t) => t.status === "review").length,
        blocked: g.tasks.filter((t) => t.status === "blocked").length,
        open_tasks: open,
        slots_left: Math.max(0, MAX_OPEN_TASKS_PER_AGENT - open),
        at_capacity: open >= MAX_OPEN_TASKS_PER_AGENT,
        tasks,
      };
    })
    .sort(
      (a, b) =>
        b.points_taken - a.points_taken || a.display_name.localeCompare(b.display_name),
    );

  return { members, unassigned_count, unassigned_points };
}

/**
 * The context note a Talk click hands the agent's chat (#294): the project,
 * the sprint goal, and the agent's own cards with their statuses, so its
 * first answer can refer to them without the owner explaining anything.
 * Sent only with the first message of a new thread; capped well under the
 * chat body's context_note limit.
 */
export function sprintContextNote(args: {
  project: string;
  sprint_number: number | null;
  goal: string | null;
  member: SprintCrewMember;
}): string {
  const lines = [
    `The operator opened this chat from the Sprint page for project ${args.project}${
      args.sprint_number ? `, Sprint ${args.sprint_number}` : ""
    }.`,
  ];
  if (args.goal) lines.push(`Sprint goal: ${args.goal}`);
  lines.push(
    `${args.member.display_name} (${args.member.role}) holds ${args.member.points_taken} points on this sprint, ${args.member.points_done} of them done. Their cards:`,
  );
  for (const t of args.member.tasks) {
    lines.push(`- ${t.title} — ${t.status} (${t.points} pts)`);
  }
  lines.push(
    "Answer about these cards from this context first; if something is not covered here, say so plainly instead of guessing.",
  );
  const note = lines.join("\n");
  return note.length > 1800 ? note.slice(0, 1800) : note;
}

/**
 * A chat-ready AgentState for a member with no recent activity (the roster
 * query is activity-based, so a quiet agent has no row). The chat panel only
 * reads identity fields; the rest are neutral defaults.
 */
export function memberAsAgent(member: SprintCrewMember, project: string): AgentState {
  if (member.agent) return member.agent;
  return {
    id: member.agent_id,
    display_name: member.display_name,
    role: member.role,
    role_tier: member.role_tier ?? "engineering",
    project,
    tier: member.model_tier ?? "unknown",
    seats: 1,
    last_event_at: null,
    last_event: null,
    last_error: null,
    last_output: null,
    last_decision_id: null,
    in_flight: false,
    errored: false,
    cost_today_usd: 0,
    status: "available",
    detail: null,
    recent_events: [],
    live_run: null,
  };
}
