/**
 * "Meet your crew" (#347 follow-on, owner direction Dec 16, 2026): the
 * one-time overlay on Home that introduces the crew. Pure derivations
 * over the same two reads Home already makes — listActiveAgents (who
 * the roster is; presenceStrip is the strip's own derivation over it)
 * and listAgentProfiles (the stored specialties) — so the overlay can
 * never list someone the roster doesn't, or describe them with words
 * no record carries.
 *
 * The overlay mirrors the org's real shape (lib/roster.ts): a pod of
 * dedicated seats per project (product owner, manager, tech lead, and
 * the engineering pool), plus the shared bench — leadership and the
 * specialists every project borrows. Members are grouped that way, and
 * each intro is composed here, deterministically, from stored fields:
 * the member's name, their role, the project or projects their scope
 * actually covers, and their recorded specialties. A per-project
 * member's hello names their one project; a shared member's names the
 * projects they support. No model is consulted and nothing is fetched
 * per member.
 *
 * Two identity repairs live here, because the roster synthesis surfaces
 * runtime attribution strings the taxonomy never named:
 *  - crew-prefixed roles: the initiative crew attributes its work as
 *    "initiative:<role>" (src/minions/initiative/triage.py), so a seat
 *    arrives as initiative:manager@<project> — the same Manager seat,
 *    wearing its crew's prefix;
 *  - shorthand roles: question sweeps attribute the product owner's
 *    seat as "po" (src/minions/questions/sweep.py), so it arrives as
 *    po@<project>.
 * Both resolve to the canonical role before naming, labelling, grouping
 * or portrait assignment, so no raw agent id or raw role key ever
 * reaches the overlay. agent_profiles.persona is deliberately NOT used
 * for names or intros: it is the agent's chat system persona ("You are
 * Pavi."), not a member-written tagline, and quoting it at the owner
 * would read as a prompt leaking, not an introduction.
 */
import { AVATAR_CAST, AVATAR_POOL, hashSeed } from "./avatar";
import { presenceStrip } from "./lively-home";
import { prettyRole } from "./roles";
import {
  PER_PROJECT_ROLES,
  SHARED_ENGINEERING_POOL,
  SHARED_EXECUTIVE,
} from "./roster";
import type { AgentProfile, AgentState } from "./schemas";

export type CrewScope = "project" | "leadership" | "shared";

export type CrewIntro = {
  /** The raw seat id (role@project[#seat]) — the roster link target. */
  agentId: string;
  /** The member's persona name; never a raw agent id. */
  name: string;
  /** The canonical role (see normalizeCrewRole), e.g. "product_owner". */
  role: string;
  /** The project this seat is attached to; null for shared org crew. */
  project: string | null;
  /** Which section of the overlay the member belongs in. */
  scope: CrewScope;
  /**
   * The portrait this member renders with in the overlay. Assigned per
   * person (see assignPortraits): distinct members never share one,
   * and the same member's assignment is stable across loads.
   */
  portrait: string;
  intro: string;
};

export type CrewSection =
  | { kind: "project"; project: string; members: CrewIntro[] }
  | { kind: "leadership"; members: CrewIntro[] }
  | { kind: "shared"; members: CrewIntro[] };

/** Roles whose seat belongs to exactly one project (lib/roster.ts). */
const PER_PROJECT_ROLE_SET: ReadonlySet<string> = new Set([
  ...PER_PROJECT_ROLES.map((r) => r.role),
  ...SHARED_ENGINEERING_POOL.map((r) => r.role),
]);

/** Executives: shared scope, but presented as leadership, not specialists. */
const EXECUTIVE_ROLE_SET: ReadonlySet<string> = new Set(SHARED_EXECUTIVE);

/** Runtime shorthand for canonical roles, as written by the crews. */
const ROLE_ALIASES: Record<string, string> = {
  po: "product_owner",
};

/**
 * The canonical role a seat's recorded role string names: strip the
 * attributing crew's prefix ("initiative:manager" is the Manager seat
 * doing initiative work) and expand shorthand ("po" is the product
 * owner). Canonical roles pass through unchanged.
 */
export function normalizeCrewRole(role: string): string {
  const bare = role.trim().toLowerCase().replace(/^initiative:/, "");
  return ROLE_ALIASES[bare] ?? bare;
}

/** Which part of the org a seat belongs to, from its role and project. */
export function crewScope(role: string, project: string | null): CrewScope {
  if (project !== null && PER_PROJECT_ROLE_SET.has(role)) return "project";
  if (EXECUTIVE_ROLE_SET.has(role)) return "leadership";
  return "shared";
}

/** "a" / "a and b" / "a, b and c" — the list voice the intros use. */
function joinList(items: string[]): string {
  if (items.length <= 1) return items.join("");
  if (items.length === 2) return `${items[0]} and ${items[1]}`;
  return `${items.slice(0, -1).join(", ")} and ${items[items.length - 1]}`;
}

/** What a dedicated seat does for its one project, in the intro voice. */
const PROJECT_FOCUS: Record<string, (project: string) => string> = {
  manager: (p) => `I run ${p}'s sprints day to day.`,
  product_owner: (p) => `I own ${p}'s backlog and roadmap.`,
  tech_team_lead: (p) => `I lead ${p}'s engineering day to day.`,
  senior_engineer: (p) => `I build ${p}'s hardest pieces.`,
  engineer: (p) => `I build and ship ${p}'s features.`,
  intern: (p) => `I help ${p}'s engineers ship.`,
};

/** What a shared member brings, before the projects they support. */
const SHARED_FOCUS: Record<string, string> = {
  // The shared bench's own seats of the per-project roles.
  manager: "I run sprints",
  product_owner: "I own backlogs and roadmaps",
  tech_team_lead: "I lead engineering",
  senior_engineer: "I build the hardest pieces",
  engineer: "I build and ship features",
  intern: "I help the engineers ship",
  principal_engineer: "I weigh in on the hard technical calls",
  team_architect: "I keep the architecture coherent",
  cloud_devops: "I keep the infrastructure running",
  senior_devops: "I keep deployments smooth",
  devsecops: "I keep security inside the pipeline",
  security_champion: "I watch for security risks",
  qa_engineer: "I test what ships",
  test_architect: "I design how the crew tests",
  ui_healthchecker: "I check your sites are up",
  performance_engineer: "I keep things fast",
  data_engineer: "I look after the data",
  documentation_engineer: "I keep the docs honest",
  chief_auditor: "I audit how the crew works",
  process_auditor: "I audit the crew's process",
  code_auditor: "I audit the code the crew ships",
  cost_auditor: "I audit what the crew spends",
  devils_advocate: "I challenge the crew's plans",
};

/** Executives speak for the whole org; their line needs no project list. */
const LEADERSHIP_LINE: Record<string, string> = {
  ceo: "I set the direction for the whole crew.",
  cto: "I own the technical strategy for the whole crew.",
  managing_director: "I keep the whole org running day to day.",
  org_owner: "I keep the org's house in order.",
};

/**
 * One member's hello: a greeting in first person plus what they bring
 * to the table, scoped to where they actually work. A dedicated seat
 * names its project ("sidspace's Manager"); a shared member names the
 * projects they support — the tenant's real project list, supplied by
 * the caller — and only a member whose scope is the org itself (or a
 * caller that knows no projects) gets the org-wide phrasing. Stored
 * specialties lead when the profile records any. Always non-empty for
 * a named member — the overlay never renders a row with nothing to say.
 */
export function crewIntroLine(member: {
  name: string;
  role: string;
  specialties: string[];
  /** The seat's own project, when it is dedicated to one. */
  project?: string | null;
  /** Every project the tenant runs — a shared member's support list. */
  projects?: string[];
}): string {
  const role = normalizeCrewRole(member.role);
  const label = prettyRole(role);
  const specialties = member.specialties.map((s) => s.trim()).filter(Boolean);
  const project = member.project ?? null;
  if (project !== null && PER_PROJECT_ROLE_SET.has(role)) {
    if (specialties.length > 0) {
      return `Hi, I'm ${member.name} — ${project}'s ${label}. I bring ${joinList(specialties)} to ${project}.`;
    }
    const focus = PROJECT_FOCUS[role]?.(project) ?? `I work on ${project} day to day.`;
    return `Hi, I'm ${member.name} — ${project}'s ${label}. ${focus}`;
  }
  if (specialties.length > 0) {
    const where =
      member.projects && member.projects.length > 0
        ? joinList(member.projects)
        : "all your projects";
    return `Hi, I'm ${member.name} — your ${label}. I bring ${joinList(specialties)} to ${where}.`;
  }
  const leadership = LEADERSHIP_LINE[role];
  if (leadership) {
    return `Hi, I'm ${member.name} — your ${label}. ${leadership}`;
  }
  const focus = SHARED_FOCUS[role] ?? "I pitch in where I'm needed";
  const where =
    member.projects && member.projects.length > 0
      ? ` across ${joinList(member.projects)}`
      : " across all your projects";
  return `Hi, I'm ${member.name} — your ${label}. ${focus}${where}.`;
}

/**
 * One portrait per person in the overlay. lib/avatar.ts keys portraits
 * by role alone, so every seat of a role — four projects' initiative
 * managers, three projects' engineers — renders as the same face,
 * which reads as one person cloned across the org. Here each member
 * is a distinct person: the canonical seat of a role keeps the role's
 * cast portrait (the same photo that member shows on every other
 * surface), and everyone else is dealt a distinct portrait from the
 * pool, keyed by their agent id.
 *
 * Assignment is a pure function of the member set: claimants are
 * ordered deterministically (canonical seats before crew-prefixed or
 * shorthand ones, the shared bench before project seats, then agent
 * id), never by display order, so the same roster always deals the
 * same portraits. The same agent id therefore always gets the same
 * portrait, in the full list and in any subset of it. Only when the
 * roster outnumbers every cast and pool portrait combined does a
 * portrait repeat, dealt by the same identity hash.
 */
function assignPortraits(
  members: Array<{ agentId: string; role: string; canonical: boolean; project: string | null }>,
): Map<string, string> {
  const claimants = [...members].sort((a, b) => {
    if (a.canonical !== b.canonical) return a.canonical ? -1 : 1;
    const aShared = a.project === null ? 0 : 1;
    const bShared = b.project === null ? 0 : 1;
    if (aShared !== bShared) return aShared - bShared;
    return a.agentId.localeCompare(b.agentId);
  });
  const used = new Set<string>();
  const assigned = new Map<string, string>();
  for (const m of claimants) {
    const cast = AVATAR_CAST[m.role];
    if (cast && !used.has(cast)) {
      assigned.set(m.agentId, cast);
      used.add(cast);
      continue;
    }
    const start = hashSeed(m.agentId) % AVATAR_POOL.length;
    let chosen = AVATAR_POOL[start];
    for (let step = 0; step < AVATAR_POOL.length; step += 1) {
      const candidate = AVATAR_POOL[(start + step) % AVATAR_POOL.length];
      if (!used.has(candidate)) {
        chosen = candidate;
        break;
      }
    }
    assigned.set(m.agentId, chosen);
    used.add(chosen);
  }
  return assigned;
}

/**
 * The overlay's member list: one intro per roster member, in the
 * presence strip's own order (busiest first), with specialties joined
 * from the stored profiles. A profile matches by agent id, then by the
 * bare role@project seat id (profile rows can predate seat suffixes),
 * then by the seat's canonical role — a profile filed under
 * manager@<project> names the seat the initiative crew attributes as
 * initiative:manager@<project>, and the shared bench's profile covers a
 * project seat that has none of its own (the same fallback the Python
 * name registry documents). The strip falls back to the raw agent id
 * for a name; the stored profile's display name outranks that, and the
 * pretty role is the last resort — the overlay never greets the owner
 * with a raw id.
 */
export function crewIntros(
  agents: AgentState[],
  profiles: AgentProfile[],
): CrewIntro[] {
  const byId = new Map(profiles.map((p) => [p.agent_id, p]));
  // The tenant's projects, in the order the roster first shows them —
  // a shared member's intro names the projects they support.
  const projects = [...new Set(agents.map((a) => a.project).filter((p) => p !== null))];
  const entries = presenceStrip(agents);
  const portraits = assignPortraits(
    entries.map((e) => ({
      agentId: e.agentId,
      role: normalizeCrewRole(e.role),
      canonical: e.role.trim().toLowerCase() === normalizeCrewRole(e.role),
      project: e.project,
    })),
  );
  return entries.map((e) => {
    const role = normalizeCrewRole(e.role);
    const seat = `${role}@${e.project ?? "shared"}`;
    const profile =
      byId.get(e.agentId) ??
      byId.get(e.agentId.split("#")[0]) ??
      byId.get(seat) ??
      byId.get(`${role}@shared`) ??
      byId.get(`${e.role}@${e.project ?? "shared"}`);
    let name = e.name;
    if (name === e.agentId && profile?.display_name) {
      name = profile.display_name;
      // A name borrowed from the base or bench seat names this seat's
      // holder too; a multi-seat suffix keeps holders distinct, the
      // same convention as the Python name registry.
      const suffix = /#(\d+)$/.exec(e.agentId)?.[1];
      if (suffix && profile.agent_id !== e.agentId && !name.endsWith(`#${suffix}`)) {
        name = `${name} #${suffix}`;
      }
    }
    if (name === e.agentId) name = prettyRole(role);
    return {
      agentId: e.agentId,
      name,
      role,
      project: e.project,
      scope: crewScope(role, e.project),
      portrait: portraits.get(e.agentId) ?? AVATAR_POOL[0],
      intro: crewIntroLine({
        name,
        role,
        specialties: profile?.specialties ?? [],
        project: e.project,
        projects,
      }),
    };
  });
}

/**
 * The overlay's sections: one per project with that project's dedicated
 * crew, then leadership, then the shared specialists. Every member
 * lands in exactly one section; within a section the roster's
 * busiest-first order is kept.
 */
export function crewSections(members: CrewIntro[]): CrewSection[] {
  const byProject = new Map<string, CrewIntro[]>();
  const leadership: CrewIntro[] = [];
  const shared: CrewIntro[] = [];
  for (const m of members) {
    if (m.scope === "project" && m.project !== null) {
      const list = byProject.get(m.project) ?? [];
      list.push(m);
      byProject.set(m.project, list);
    } else if (m.scope === "leadership") {
      leadership.push(m);
    } else {
      shared.push(m);
    }
  }
  const sections: CrewSection[] = [...byProject].map(([project, ms]) => ({
    kind: "project" as const,
    project,
    members: ms,
  }));
  if (leadership.length > 0) sections.push({ kind: "leadership", members: leadership });
  if (shared.length > 0) sections.push({ kind: "shared", members: shared });
  return sections;
}

/**
 * localStorage key for "this browser has seen the crew intro". Namespaced
 * per tenant when the id is known, so two workspaces sharing a browser
 * each get their own first hello.
 */
export function meetCrewSeenKey(tenantId?: string | null): string {
  return tenantId
    ? `minions:meet-the-crew-seen:${tenantId}`
    : "minions:meet-the-crew-seen";
}

/**
 * The overlay auto-opens exactly once per tenant per browser: only when
 * it has never been seen AND there is a crew to meet. An empty roster
 * never auto-opens (and the reopen control doesn't render either).
 */
export function shouldAutoOpenCrewIntro(
  seen: boolean,
  memberCount: number,
): boolean {
  return !seen && memberCount > 0;
}
