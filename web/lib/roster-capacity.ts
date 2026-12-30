type RosterSeat = {
  role: string;
  seats: number;
  project: string | null;
  in_flight: boolean;
};

type RosterBucket = "executive" | "specialist" | "delivery" | "audit" | "unknown";

export type RosterCapacity = {
  bucket: RosterBucket;
  /**
   * Directory dimension (#791): members (directory rows) in this bucket.
   * Bucket totals sum to crewCounts().total on every surface.
   */
  total: number;
  /** Directory dimension: members with recorded work, ever (history). */
  acted: number;
  /** Directory dimension: members with no recorded work yet (total − acted). */
  dormant: number;
  /**
   * Live dimension: members assigned RIGHT NOW — a project assignment or
   * work in flight. Deliberately NOT the acted predicate: an experienced
   * member whose last work is in the past is available, not assigned.
   */
  assigned: number;
  /** Live dimension: members free right now (total − assigned). */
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
 * The Floor / Replay bench capacity. The population is the #791 crew
 * definition — directory MEMBERS (one per agent row), never seats — so
 * bucket totals sum to crewCounts().total and the bench agrees with the
 * Home strip and the Roster instead of reporting a third, seat-based
 * total. Two dimensions ride on that population, kept separate because
 * they answer different questions:
 *
 * - Directory (history): `acted` / `dormant` split the members by the
 *   shared recorded-work predicate the caller injects (agentHasActivity
 *   from lively-home — injected so this module stays dependency-free).
 *   Bucket acted sums to crewCounts().acted.
 * - Live (right now): `assigned` counts a member with a project
 *   assignment or work in flight — the pre-#791 capacity inputs — and
 *   `available` is the rest. Round 1 of #791 derived these from the
 *   acted predicate, which filed an idle experienced member as
 *   "assigned" and starved the allocation readout (Dot HOLD on #797);
 *   history must never stand in for current assignment.
 *
 * Pure over the rows as given — no clock — so a Replay snapshot yields
 * the capacity of the moment it captured.
 *
 * Roles in no known pool land in the `unknown` bucket, never in
 * `delivery` (see bucketForRole), so the allocation readout's delivery
 * numbers only ever count the delivery pool.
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
    unknown: 0,
  };
  const acted = {
    executive: 0,
    specialist: 0,
    delivery: 0,
    audit: 0,
    unknown: 0,
  };
  const assigned = {
    executive: 0,
    specialist: 0,
    delivery: 0,
    audit: 0,
    unknown: 0,
  };

  for (const agent of agents) {
    const bucket = bucketForRole(agent.role);
    total[bucket] += 1;
    if (hasRecordedWork(agent)) acted[bucket] += 1;
    if (agent.project || agent.in_flight) assigned[bucket] += 1;
  }

  return (Object.keys(total) as Array<keyof typeof total>).map((bucket) => ({
    bucket,
    total: total[bucket],
    acted: acted[bucket],
    dormant: total[bucket] - acted[bucket],
    assigned: assigned[bucket],
    available: total[bucket] - assigned[bucket],
  }));
}

function bucketForRole(role: string): RosterBucket {
  if (EXECUTIVE_ROLES.has(role)) return "executive";
  if (SPECIALIST_ROLES.has(role)) return "specialist";
  if (DELIVERY_POOL_ROLES.has(role)) return "delivery";
  if (AUDIT_ROLES.has(role)) return "audit";
  // Neutral handling for roles in no known pool (Dot r2 HOLD on #797):
  // a placeholder (legal / marketing / HR) or pod role must NOT fall
  // back to "delivery" — that made the allocation readout claim
  // "N delivery crew members are available" for people who cannot do
  // delivery work. Unknown roles keep their directory/live counts in
  // their own bucket (bucket totals still sum to crewCounts().total),
  // but they are never delivery capacity.
  return "unknown";
}
