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

export function buildRosterCapacity(agents: RosterSeat[]): RosterCapacity[] {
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
    if (agent.project || agent.in_flight) assigned[bucket] += agent.seats;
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
