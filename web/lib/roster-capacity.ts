type RosterSeat = {
  role: string;
  seats: number;
  project: string | null;
  in_flight: boolean;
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
 * The Floor / Replay bench capacity, on the #791 crew definition: count
 * directory MEMBERS (one per agent row), never seats, and "assigned" is
 * the shared recorded-work predicate the caller injects (agentHasActivity
 * from lively-home — injected so this module stays dependency-free).
 * Bucket totals therefore sum to crewCounts().total and bucket assigned
 * sums to crewCounts().acted, so the bench agrees with the Home strip
 * and the Roster instead of reporting a third, seat-based total.
 */
export function buildRosterCapacity<T extends RosterSeat>(
  agents: readonly T[],
  hasRecordedWork: (agent: T) => boolean,
): RosterCapacity[] {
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
    total[bucket] += 1;
    if (hasRecordedWork(agent)) assigned[bucket] += 1;
  }

  return (Object.keys(total) as Array<keyof typeof total>).map((bucket) => ({
    bucket,
    total: total[bucket],
    assigned: Math.min(total[bucket], assigned[bucket]),
    available: Math.max(0, total[bucket] - assigned[bucket]),
  }));
}

function bucketForRole(role: string): RosterBucket {
  if (EXECUTIVE_ROLES.has(role)) return "executive";
  if (SPECIALIST_ROLES.has(role)) return "specialist";
  if (DELIVERY_POOL_ROLES.has(role)) return "delivery";
  if (AUDIT_ROLES.has(role)) return "audit";
  return "delivery";
}
