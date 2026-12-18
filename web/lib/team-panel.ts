/**
 * The Team panel on the project page (team-presets D5, D7): who works on the
 * project now, seat by seat, and who used to. Pure: the page passes the
 * project's team and the stored profiles (listAgentProfiles).
 *
 * Former crew are members with a stored profile on this project whose seat
 * the team no longer has. Their profile, activity and transcripts stay; the
 * panel only stops counting them as crew. Nobody is "former" while the owner
 * has not chosen a team: the project still runs today's crew (D4).
 */
import WORDS from "./generated/project-settings-wording.json";
import { prettyRole } from "./roles";
import type { TeamSettings } from "./settings";
import { isAdjusted, seatsFor, type Seat } from "./team";

type Profile = { agent_id: string; role: string; display_name: string | null };

export type TeamMember = {
  id: string;
  title: string;
  name: string | null;
  shared: boolean;
};

export type TeamPanelData =
  | { chosen: false; notice: string }
  | { chosen: true; label: string; members: TeamMember[]; former: TeamMember[] };

/** The agent name the runtime gives a seat (MinionAgent.for_role). */
export function seatAgentId(seat: Seat): string {
  return `${seat.role}@${seat.project ?? "org"}${seat.index > 0 ? `#${seat.index}` : ""}`;
}

/** "Lean", or "Lean, adjusted" when the seats differ from the preset's. */
export function teamLabel(team: TeamSettings): string {
  const words = WORDS.team as Record<string, string>;
  const name = words[team.preset] ?? team.preset;
  return isAdjusted(team) ? `${name}, ${words.adjusted}` : name;
}

function nameFor(seat: Seat, byId: Map<string, Profile>): string | null {
  const ids =
    seat.project === null ? [`${seat.role}@shared`, `${seat.role}@org`] : [seatAgentId(seat)];
  for (const id of ids) {
    const name = byId.get(id)?.display_name;
    if (name) return name;
  }
  return null;
}

export function teamPanel(project: string, team: TeamSettings | null, profiles: Profile[]): TeamPanelData {
  if (!team) return { chosen: false, notice: (WORDS.team as Record<string, string>).not_chosen };
  const byId = new Map(profiles.map((p) => [p.agent_id, p]));
  const seats = seatsFor(team, project);
  const engineers = seats.filter((s) => s.kind === "engineer").length;
  const members = seats.map((seat) => ({
    id: seatAgentId(seat),
    title: seat.kind === "engineer" && engineers > 1 ? `${seat.title} ${seat.index + 1}` : seat.title,
    name: nameFor(seat, byId),
    shared: seat.scope === "shared",
  }));
  const current = new Set(members.map((m) => m.id));
  const former = profiles
    .filter((p) => p.agent_id.split("#")[0].endsWith(`@${project}`) && !current.has(p.agent_id))
    .map((p) => ({ id: p.agent_id, title: prettyRole(p.role), name: p.display_name, shared: false }))
    .sort((a, b) => a.id.localeCompare(b.id));
  return { chosen: true, label: teamLabel(team), members, former };
}
