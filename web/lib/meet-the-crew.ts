/**
 * "Meet your crew" (#347 follow-on, owner direction Dec 16, 2026): the
 * one-time overlay on Home that introduces the org's crew. Pure
 * derivations over the same two reads Home already makes —
 * listActiveAgents (who the roster is; presenceStrip is the strip's own
 * derivation over it) and listAgentProfiles (the stored specialties) —
 * so the overlay can never list someone the roster doesn't, or describe
 * them with words no record carries.
 *
 * The intro line is composed here, deterministically, from stored
 * fields: the member's name, their role, and their recorded specialties.
 * agent_profiles.persona is deliberately NOT used: it is the agent's
 * chat system persona ("You are Pavi."), not a member-written tagline,
 * and quoting it at the owner would read as a prompt leaking, not an
 * introduction. No model is consulted and nothing is fetched per member.
 */
import { presenceStrip } from "./lively-home";
import { prettyRole } from "./roles";
import type { AgentProfile, AgentState } from "./schemas";

export type CrewIntro = {
  agentId: string;
  name: string;
  role: string;
  /** The project this seat is attached to; null for shared org crew. */
  project: string | null;
  intro: string;
};

/** "a" / "a and b" / "a, b and c" — the list voice the intros use. */
function joinList(items: string[]): string {
  if (items.length <= 1) return items.join("");
  if (items.length === 2) return `${items[0]} and ${items[1]}`;
  return `${items.slice(0, -1).join(", ")} and ${items[items.length - 1]}`;
}

/**
 * One member's hello: a greeting in first person plus what they bring
 * to the table, from their stored specialties when the profile records
 * any, and from the role alone when it doesn't. Always non-empty for a
 * named member — the overlay never renders a row with nothing to say.
 */
export function crewIntroLine(member: {
  name: string;
  role: string;
  specialties: string[];
}): string {
  const role = prettyRole(member.role);
  const specialties = member.specialties.map((s) => s.trim()).filter(Boolean);
  if (specialties.length > 0) {
    return `Hi, I'm ${member.name} — your ${role}. I bring ${joinList(specialties)} to the table.`;
  }
  return `Hi, I'm ${member.name} — your ${role}. I pitch in across every project in the org.`;
}

/**
 * The overlay's member list: one intro per roster member, in the
 * presence strip's own order (busiest first), with specialties joined
 * from the stored profiles. A profile matches by agent id, then by the
 * bare role@project seat id (profile rows can predate seat suffixes) —
 * the same fallback the crew dashboard uses to join the two sources.
 */
export function crewIntros(
  agents: AgentState[],
  profiles: AgentProfile[],
): CrewIntro[] {
  const byId = new Map(profiles.map((p) => [p.agent_id, p]));
  const profileFor = (agentId: string, role: string, project: string | null) =>
    byId.get(agentId) ??
    byId.get(agentId.split("#")[0]) ??
    byId.get(`${role}@${project ?? "shared"}`);
  return presenceStrip(agents).map((e) => {
    const profile = profileFor(e.agentId, e.role, e.project);
    // The strip falls back to the raw agent id for a name; when the
    // stored profile knows a display name, the intro uses it instead.
    const name =
      e.name === e.agentId && profile?.display_name
        ? profile.display_name
        : e.name;
    return {
      agentId: e.agentId,
      name,
      role: e.role,
      project: e.project,
      intro: crewIntroLine({
        name,
        role: e.role,
        specialties: profile?.specialties ?? [],
      }),
    };
  });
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
