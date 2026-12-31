type RosterStatus = "running" | "blocked" | "reviewing" | "assigned" | "available";

type RosterSeat = {
  role: string;
  seats: number;
  project: string | null;
  in_flight: boolean;
  /**
   * The authoritative presence status (the server's precedence-ranked
   * answer to "what is this member doing right now"), plus the active
   * evidence it is derived from. The live capacity dimension reads
   * THESE — never project membership alone (#797 r4).
   */
  status: RosterStatus;
  live_run: { started_at: string } | null;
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
   * Live dimension: members busy RIGHT NOW — the authoritative status
   * says running / blocked / reviewing / assigned, or active evidence
   * (work in flight, a live run record) says so. Deliberately NOT the
   * acted predicate (history is not assignment — round 1's error) and
   * NOT project membership (a pod seat is a reservation, not current
   * work — #797 r4). This is the same availability answer the status
   * pool rollup (lib/pools) gives for the same member, so the bench
   * and the pools cannot contradict each other.
   */
  assigned: number;
  /** Live dimension: members not busy right now (total − assigned). */
  available: number;
  /**
   * Reservation dimension: members holding a seat in a project pod
   * (project set), busy or not. A reserved member may be momentarily
   * available, but their seat belongs to the pod — they are never
   * loanable.
   */
  reserved: number;
  /**
   * Loanable dimension: members the allocation readout may offer as
   * loans — available right now, holding no pod seat, and in a pool
   * the readout actually loans from (delivery / specialist). Every
   * other bucket reports 0: executives, audit and unpooled roles are
   * never loaned, so a free placeholder must not read as loanable.
   */
  loanable: number;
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
 *   shared recorded-work predicate the caller injects (agentHasRecordedWork
 *   from lively-home — injected so this module stays dependency-free).
 *   Bucket acted sums to crewCounts().acted.
 * - Live (right now): `assigned` counts a member who is busy per the
 *   authoritative presence status (running / blocked / reviewing /
 *   assigned) or the active evidence behind it (work in flight, a
 *   live run) — and `available` is the rest. Round 1 of #791 derived
 *   these from the acted predicate, which filed an idle experienced
 *   member as "assigned" and starved the allocation readout (Dot HOLD
 *   on #797); round 3 derived them from project membership / in-flight
 *   alone, which filed a status-busy shared member (status derived
 *   server-side from standup / PR / question evidence, with no
 *   project and no run) as "available" and offered her as a loan while
 *   the status pool rollup counted her busy (Dot r3 HOLD on #797).
 *   Availability now follows status + active evidence only, which is
 *   the pool rollup's own input, so the two surfaces agree member by
 *   member. Project membership is reported separately as `reserved`
 *   (a pod seat, committed to the pod whether or not its holder is
 *   busy this minute) and only unreserved available members of the
 *   loanable pools count as `loanable` — the number the allocation
 *   readout offers.
 *
 * Pure over the rows as given — no clock — so a Replay snapshot yields
 * the capacity of the moment it captured.
 *
 * Roles in no known pool land in the `unknown` bucket, never in
 * `delivery` (see bucketForRole), so the allocation readout's delivery
 * numbers only ever count the delivery pool.
 */
/** Statuses that mean "busy right now" — every status but the resting one. */
const BUSY_STATUSES: ReadonlySet<RosterStatus> = new Set([
  "running",
  "blocked",
  "reviewing",
  "assigned",
]);

/**
 * Busy right now, from the authoritative status plus the active
 * evidence it is derived from. Project membership is NOT evidence of
 * current work — it is a reservation (see `reserved` in the capacity
 * result) — so a pod member whose status is resting is available
 * (though never loanable), and a shared member whose status is busy
 * is assigned even with no project and no run in flight.
 */
function isBusyNow(agent: RosterSeat): boolean {
  return BUSY_STATUSES.has(agent.status) || agent.in_flight || agent.live_run != null;
}

/** Buckets whose free, unreserved members the allocation readout may loan. */
const LOANABLE_BUCKETS: ReadonlySet<RosterBucket> = new Set(["delivery", "specialist"]);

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
  const reserved = {
    executive: 0,
    specialist: 0,
    delivery: 0,
    audit: 0,
    unknown: 0,
  };
  const loanable = {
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
    const busy = isBusyNow(agent);
    if (busy) assigned[bucket] += 1;
    if (agent.project != null) reserved[bucket] += 1;
    if (!busy && agent.project == null && LOANABLE_BUCKETS.has(bucket)) {
      loanable[bucket] += 1;
    }
  }

  return (Object.keys(total) as Array<keyof typeof total>).map((bucket) => ({
    bucket,
    total: total[bucket],
    acted: acted[bucket],
    dormant: total[bucket] - acted[bucket],
    assigned: assigned[bucket],
    available: total[bucket] - assigned[bucket],
    reserved: reserved[bucket],
    loanable: loanable[bucket],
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
