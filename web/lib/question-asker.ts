/**
 * Who is asking a question, in words the owner reads (project-direction C).
 *
 * A question is from a crew member only when `asker_role` is a crew role in
 * `src/minions/models/roles.py` (copied to `generated/role-teams.json`, drift
 * tested). Anything else is a system process and is never shown as a person.
 * Mirrors `src/minions/questions/attribution.py`.
 */
import roleTeams from "./generated/role-teams.json";

type RoleEntry = { title: string; team: string };
// The generated file carries a `_generated` provenance stamp (PR 5
// task 8) alongside the role entries; it is not a role.
const ROLES = Object.fromEntries(
  Object.entries(roleTeams).filter(([key]) => key !== "_generated"),
) as Record<string, RoleEntry>;

export const SYSTEM_PROCESS_LABELS: Record<string, string> = {
  pr_review_loop: "PR review",
  pr_owner_sweep: "PR follow-up",
  engineer_guardrail: "Engineer guardrail",
  scrum: "Scrum follow-up",
};

export type Asker =
  | { kind: "crew"; name: string | null; title: string; team: string; line: string }
  | { kind: "system"; process: string; line: string };

export function askerOf(asker_role: string, display_name?: string | null): Asker {
  const entry = ROLES[asker_role];
  if (!entry) {
    const process = SYSTEM_PROCESS_LABELS[asker_role] ?? asker_role.replace(/_/g, " ");
    return { kind: "system", process, line: `Raised by the system · ${process}` };
  }
  const name = display_name?.trim() || null;
  const who = name ? `${name} · ${entry.title}` : entry.title;
  return { kind: "crew", name, title: entry.title, team: entry.team, line: `${who}, ${entry.team} asks` };
}
