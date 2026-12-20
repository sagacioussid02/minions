/**
 * One launch-state story for a project that has no numbered sprint yet
 * (#533). Before the first sprint, the project's surfaces — Home, Decisions,
 * Crew and the Sprint board — each derived "where is this project" on their
 * own, and disagreed: the queue showed a planning job a week out (the
 * recurring slot), the board showed "Sprint ?", and only Decisions showed
 * the dossier ask that actually gates everything.
 *
 * The gate itself lives in the Python scheduler (DOSSIER_WAITING_REASON in
 * src/minions/scheduled/scheduler.py): first planning waits on the dossier
 * decision and is scheduled from its resolution. This module is the display
 * half of the same derivation — the wording below and the ritual state in
 * lib/job-queries.ts are written to agree with it.
 *
 * The pure functions are tested in scripts/launch-state-533-test.cjs.
 */
import type { SprintCard } from "./schemas";

/** The scheduler's blocked reason for a gated first planning run, verbatim. */
export const DOSSIER_WAITING_LINE = "waiting on your decision on the project dossier";

/**
 * What a pending dossier decision gates, for the decision page: the blocker
 * is the owner's, and either answer starts the first planning run.
 */
export const DOSSIER_DECISION_LINE =
  "Sprint planning waits on this decision. Approving starts it from the merge; " +
  "declining closes the pull request, the crew still plans from the dossier, " +
  "and planning starts the same way.";

export type LaunchHeader = { label: string; line: string };

type LaunchCard = Pick<SprintCard, "type" | "decision_status" | "sprint_number">;

/**
 * The Sprint board header for a project with no numbered sprint: what stage
 * setup is in, instead of a placeholder "Sprint ?". Returns null when the
 * project has a numbered sprint — the caller keeps the regular header.
 */
export function launchHeaderFor(cards: LaunchCard[]): LaunchHeader | null {
  if (cards.some((c) => c.sprint_number !== null)) return null;
  const dossier = cards.filter((c) => c.type === "dossier_merge");
  if (dossier.some((c) => c.decision_status === "pending")) {
    return {
      label: "Setting up",
      line:
        "The crew has written the project dossier and opened its pull request. " +
        "The first sprint planning starts once you decide it — approving merges " +
        "the dossier; declining closes the pull request and the crew plans from " +
        "the dossier either way.",
    };
  }
  if (dossier.length > 0) {
    return {
      label: "Setting up",
      line: "The dossier is decided — the first sprint planning runs from that decision.",
    };
  }
  return {
    label: "Setting up",
    line: "The crew is still analysing the repo. The project dossier comes before the first sprint.",
  };
}
