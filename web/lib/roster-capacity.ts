type RosterSeat = {
  role: string;
  seats: number;
  project: string | null;
  in_flight: boolean;
  status?: string;
  live_run?: unknown;
  last_event_at?: string | null;
};

type RosterBucket = "executive" | "specialist" | "delivery" | "audit";

export type RosterCapacity = {
  bucket: RosterBucket;
  total: number;
  assigned: number;
  available: number;
};

export const EXECUTIVE_ROLES = new Set(["ceo", "cto", "managing_director", "org_owner"]);
export const SPECIALIST_ROLES = new Set([
  "principal_engineer",
  "team_architect",
  "cloud_devops",
  "senior_devops",
  "devsecops",
  "security_champion",
  "qa_engineer",
]);
export const DELIVERY_POOL_ROLES = new Set([
  "senior_engineer",
  "engineer",
  "intern",
  "data_engineer",
  "documentation_engineer",
]);
export const AUDIT_ROLES = new Set([
  "chief_auditor",
  "process_auditor",
  "code_auditor",
  "cost_auditor",
  "devils_advocate",
  "test_architect",
  "performance_engineer",
]);

export function countSeats(agents: ReadonlyArray<{ seats: number }>): number {
  return agents.reduce((total, agent) => total + agent.seats, 0);
}

/**
 * Current assignment — and ONLY current assignment. An agent is assigned
 * right now when a run is in flight / live, or when its live presence
 * status says so (running, blocked, reviewing, assigned). Recorded
 * history is NOT assignment: an experienced engineer whose last event
 * was weeks ago and whose status is "available" is available, however
 * much work they have done in the past (#791 / Dot HOLD on #797).
 * Project membership alone is not assignment either — a seat named on
 * a project but currently "available" can still be loaned elsewhere;
 * the shared bench and a project pod read the same way. Rows that carry
 * no status at all (legacy callers) fall back to the pre-status proxy:
 * in flight, or named on a project.
 */
export function agentIsCurrentlyAssigned(agent: RosterSeat): boolean {
  if (agent.in_flight) return true;
  if (agent.live_run != null) return true;
  if (typeof agent.status === "string") return agent.status !== "available";
  return agent.project != null;
}

/**
 * Seat capacity, a dimension SEPARATE from the #791 directory count.
 *
 * Directory counts (crewCounts in lively-home) count members — one per
 * agent row — split by recorded work: acted vs dormant. That is a
 * historical, per-member statistic, and every surface that prints a
 * directory total renders it from crewCounts.
 *
 * This function answers a different question: how many SEATS are
 * currently assigned vs available, bucketed by role. Totals here are
 * seat totals (a never-acted placeholder configured with 3 seats
 * contributes 3 seats of capacity), and "assigned" is current
 * assignment (agentIsCurrentlyAssigned), never recorded history. The
 * two dimensions are labelled as such where they render, and neither
 * is derived from the other.
 */
export function buildRosterCapacity(agents: readonly RosterSeat[]): RosterCapacity[] {
  const total = {
    executive: 0,
    specialist: 0,
    delivery: 0,
    audit: 0,
  };
  const assigned = {
    executive: 0,
    specialist: 0,
    delivery: 0,
    audit: 0,
  };

  for (const agent of agents) {
    const bucket = bucketForRole(agent.role);
    total[bucket] += agent.seats;
    if (agentIsCurrentlyAssigned(agent)) assigned[bucket] += agent.seats;
  }

  return (Object.keys(total) as Array<keyof typeof total>).map((bucket) => ({
    bucket,
    total: total[bucket],
    assigned: Math.min(total[bucket], assigned[bucket]),
    available: Math.max(0, total[bucket] - assigned[bucket]),
  }));
}

/**
 * The Floor allocation readout, derived from CURRENT seat capacity.
 * Available seats are loanable capacity; an agent with recorded work
 * who is currently available counts here, so the readout never claims
 * "all capacity is assigned" over an idle experienced engineer. The
 * loan target is the most recently active project — read from the rows
 * as given, so in Replay the snapshot rows (already cut off at the
 * scrubbed time by the caller) decide it; no wall clock is consulted.
 */
export function buildAllocationRecommendations(
  agents: ReadonlyArray<{ project: string | null; last_event_at?: string | null }>,
  capacity: ReadonlyArray<{ bucket: string; total: number; assigned: number; available: number }>,
): string[] {
  const delivery = capacity.find((item) => item.bucket === "delivery");
  const specialist = capacity.find((item) => item.bucket === "specialist");
  const projectActivity = new Map<string, number>();
  for (const agent of agents) {
    if (!agent.project || !agent.last_event_at) continue;
    const ts = new Date(agent.last_event_at).getTime();
    if (Number.isNaN(ts)) continue;
    projectActivity.set(agent.project, Math.max(projectActivity.get(agent.project) ?? 0, ts));
  }
  const activeProject = [...projectActivity.entries()].sort((a, b) => b[1] - a[1])[0]?.[0];
  const items: string[] = [];
  if (delivery && delivery.available > 0) {
    items.push(
      activeProject
        ? `${delivery.available} delivery crew member${delivery.available === 1 ? "" : "s"} can be loaned into ${activeProject} or the next approved sprint item.`
        : `${delivery.available} delivery crew member${delivery.available === 1 ? "" : "s"} are available for the next approved sprint item.`,
    );
  }
  if (specialist && specialist.available > 0) {
    items.push(
      `${specialist.available} senior specialist crew member${specialist.available === 1 ? "" : "s"} can cover architecture, deployment, QA, or security investigations across projects.`,
    );
  }
  if (items.length === 0) {
    items.push("All visible capacity is currently assigned or monitoring active work.");
  }
  return items.slice(0, 2);
}

function bucketForRole(role: string): RosterBucket {
  if (EXECUTIVE_ROLES.has(role)) return "executive";
  if (SPECIALIST_ROLES.has(role)) return "specialist";
  if (DELIVERY_POOL_ROLES.has(role)) return "delivery";
  if (AUDIT_ROLES.has(role)) return "audit";
  return "delivery";
}
