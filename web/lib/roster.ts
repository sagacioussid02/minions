import type { TeamSettings } from "./settings";
import { projectSeats, workspaceSharedSeats } from "./team";

/**
 * Static org display roster.
 *
 * The public console intentionally presents the company as a shared, dynamic
 * org: executives and senior specialists span the portfolio, while project
 * pods stay lightweight and borrow capacity from shared pools.
 *
 * Python may still run project-scoped roles internally. This file is the
 * investor-facing shape of the org, not a one-card-per-runtime-worker mirror.
 *
 * team-presets D7: a project whose owner chose a team shows exactly that
 * team's seats (lib/team.ts, the same seats the runtime builds), and each
 * shared seat once. The layers below are shown only for projects that have
 * no team yet (D4).
 */

export const PER_PROJECT_ROLES: Array<{ role: string; seats: number }> = [
  { role: "product_owner", seats: 1 },
  { role: "manager", seats: 1 },
  { role: "tech_team_lead", seats: 1 },
];

export const SHARED_EXECUTIVE: string[] = [
  "ceo",
  "cto",
  "managing_director",
  "org_owner",
];

export const SHARED_SPECIALIST: Array<{ role: string; seats: number }> = [
  { role: "principal_engineer", seats: 1 },
  { role: "team_architect", seats: 1 },
  { role: "cloud_devops", seats: 1 },
  { role: "senior_devops", seats: 1 },
  { role: "devsecops", seats: 1 },
  { role: "security_champion", seats: 1 },
  { role: "qa_engineer", seats: 1 },
];

export const SHARED_ENGINEERING_POOL: Array<{ role: string; seatsPerProject: number }> = [
  { role: "senior_engineer", seatsPerProject: 1 },
  { role: "engineer", seatsPerProject: 2 },
  { role: "intern", seatsPerProject: 0.5 },
];

export const AUDIT: string[] = [
  "chief_auditor",
  "process_auditor",
  "code_auditor",
  "cost_auditor",
  "devils_advocate",
];

export type ConfiguredAgentSeat = {
  project: string | null;
  role: string;
  seats: number;
};

/** Build the complete display roster for a tenant's project set. */
export function configuredAgentRoster(
  projects: string[],
  teams: Record<string, TeamSettings> = {},
): ConfiguredAgentSeat[] {
  const configured: ConfiguredAgentSeat[] = [];
  const legacy = projects.filter((p) => !teams[p]);
  const chosen = projects.filter((p) => teams[p]);
  for (const project of projects) {
    const team = teams[project];
    if (team) {
      // One card per seat role; engineers are one card with their seat count.
      const counts = new Map<string, number>();
      for (const seat of projectSeats(team, project)) counts.set(seat.role, (counts.get(seat.role) ?? 0) + 1);
      for (const [role, seats] of counts) configured.push({ project, role, seats });
      continue;
    }
    for (const { role, seats } of PER_PROJECT_ROLES) {
      configured.push({ project, role, seats });
    }
  }
  for (const role of SHARED_EXECUTIVE) {
    configured.push({ project: null, role, seats: 1 });
  }
  const shared = workspaceSharedSeats(Object.fromEntries(chosen.map((p) => [p, teams[p]])));
  for (const seat of shared) configured.push({ project: null, role: seat.role, seats: 1 });
  if (legacy.length === 0 && chosen.length > 0) return configured;
  const taken = new Set(shared.map((s) => s.role));
  for (const { role, seats } of SHARED_SPECIALIST) {
    if (!taken.has(role)) configured.push({ project: null, role, seats });
  }
  for (const { role, seatsPerProject } of SHARED_ENGINEERING_POOL) {
    configured.push({
      project: null,
      role,
      seats: Math.max(1, Math.ceil(seatsPerProject * legacy.length)),
    });
  }
  for (const role of AUDIT) {
    if (!taken.has(role)) configured.push({ project: null, role, seats: 1 });
  }
  return configured;
}

/** Total agent count given a list of active projects. Layman headline. */
export function totalConfiguredAgents(projectCount: number): number {
  const perProject = PER_PROJECT_ROLES.reduce((n, r) => n + r.seats, 0);
  const sharedSpecialists = SHARED_SPECIALIST.reduce((n, r) => n + r.seats, 0);
  const sharedPool = SHARED_ENGINEERING_POOL.reduce(
    (n, r) => n + Math.ceil(r.seatsPerProject * projectCount),
    0,
  );
  const shared = SHARED_EXECUTIVE.length + sharedSpecialists + sharedPool + AUDIT.length;
  return perProject * projectCount + shared;
}
