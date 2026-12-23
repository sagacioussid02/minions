/**
 * How HQ tells sprint proposals apart (issue #199). Plans from successive
 * sprints can read almost alike, so every surface names the sprint and the
 * time it was proposed, and a header never pairs one sprint's number with
 * another sprint's goal.
 */
import type { SprintCard } from "./schemas";
import { formatLocalDateTime } from "./time-format";

/** The goal of the highest-numbered sprint among a project's cards. */
export function latestSprintGoal(
  cards: Pick<SprintCard, "sprint_number" | "structured_plan">[],
  sprint: number | undefined,
): string | undefined {
  const pool =
    sprint === undefined ? cards : cards.filter((card) => card.sprint_number === sprint);
  return pool.find((card) => card.structured_plan?.goal)?.structured_plan?.goal;
}

/** "Sprint 2 · proposed Dec 4, 2:50 PM MST": who this proposal is, fixed per decision. */
export function proposalIdentity(
  card: Pick<SprintCard, "sprint_number" | "proposed_at">,
): string {
  const when = formatLocalDateTime(card.proposed_at);
  const sprint = card.sprint_number === null ? "Unnumbered sprint" : `Sprint ${card.sprint_number}`;
  return `${sprint} · proposed ${when}`;
}
