/**
 * The crew says hello (team-presets D6). When a team change saves, every
 * member who joined the project posts one intro on its feed. A shared seat
 * says hello once per workspace: only when no other project's team had it.
 * The intro is composed from stored fields: no model is consulted.
 */
import type { TeamSettings } from "./settings";
import { SEATS, seatsFor, type Seat } from "./team";

export type Hello = {
  /** The roster card key the intro belongs to (`engineer@app`, `qa_engineer@shared`). */
  roster_key: string;
  agent_id: string;
  role: string;
  title: string;
  project: string;
  shared: boolean;
  name: string | null;
  intro: string;
};

function agentId(seat: Seat): string {
  return `${seat.role}@${seat.project ?? "org"}${seat.index > 0 ? `#${seat.index}` : ""}`;
}

/**
 * The seats that joined with this change. A project choosing its first team
 * gets every seat (the whole crew introduces itself). Shared seats count as
 * joining only if no other project's team already has them.
 */
export function joinedSeats(
  project: string,
  before: TeamSettings | null,
  after: TeamSettings,
  otherTeams: Record<string, TeamSettings>,
): Seat[] {
  const had = new Set(before ? seatsFor(before, project).map(agentId) : []);
  const sharedElsewhere = new Set(
    Object.entries(otherTeams)
      .filter(([p]) => p !== project)
      .flatMap(([p, t]) => seatsFor(t, p))
      .filter((s) => s.scope === "shared")
      .map((s) => s.kind),
  );
  return seatsFor(after, project).filter(
    (s) => !had.has(agentId(s)) && !(s.scope === "shared" && sharedElsewhere.has(s.kind)),
  );
}

/** One member's hello, in the first person, from their seat and name. */
export function helloFor(seat: Seat, project: string, name: string | null): Hello {
  const spec = SEATS[seat.kind] as { does?: string };
  const who = name ? `I'm ${name}, ` : "I'm ";
  const where = seat.scope === "shared" ? "across your projects" : `on ${project}`;
  // By sound: "an Engineer", "a UI Healthchecker".
  const article = /^[AEIO]/.test(seat.title) ? "an" : "a";
  const role = name ? `${article} ${seat.title}` : `the new ${seat.title}`;
  return {
    roster_key: `${seat.role}@${seat.scope === "shared" ? "shared" : project}`,
    agent_id: agentId(seat),
    role: seat.role,
    title: seat.title,
    project,
    shared: seat.scope === "shared",
    name,
    intro: `Hi, ${who}${role} ${where}. ${spec.does ?? ""}`.trim(),
  };
}

/** The intros a saved team change posts, names from the stored profiles. */
export function hellosFor(
  project: string,
  before: TeamSettings | null,
  after: TeamSettings,
  otherTeams: Record<string, TeamSettings>,
  names: Map<string, string>,
): Hello[] {
  return joinedSeats(project, before, after, otherTeams).map((seat) => {
    const id = agentId(seat);
    const name =
      names.get(id) ?? (seat.scope === "shared" ? names.get(`${seat.role}@shared`) : undefined) ?? null;
    return helloFor(seat, project, name);
  });
}

/**
 * Meet your crew after a team change: which members to show. Never seen:
 * everyone. Seen before: only members whose hello is newer than that.
 */
export function crewToShow<M extends { agentId: string }>(
  members: M[],
  hellos: Array<{ roster_key: string; at: string }>,
  seenAt: string | null,
): M[] {
  if (seenAt === null) return members;
  const seen = Date.parse(seenAt);
  if (!Number.isFinite(seen)) return members;
  const fresh = new Set(hellos.filter((h) => Date.parse(h.at) > seen).map((h) => h.roster_key));
  return members.filter((m) => fresh.has(m.agentId));
}
