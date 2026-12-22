/** First-sprint display. A dossier decision controls the PR only (#541). */
import type { SprintCard } from "./schemas";

export const DOSSIER_DECISION_LINE =
  "This decision only controls the dossier pull request. The crew can draft the first sprint " +
  "plan while you decide. Starting sprint work needs its own approval.";

export type LaunchHeader = { label: string; line: string };
type LaunchCard = Pick<SprintCard, "type" | "decision_status" | "sprint_number">;

export function launchHeaderFor(cards: LaunchCard[]): LaunchHeader | null {
  if (cards.some((c) => c.sprint_number !== null)) return null;
  const pendingDossier = cards.some((c) => c.type === "dossier_merge" && c.decision_status === "pending");
  return {
    label: "Setting up",
    line: pendingDossier
      ? "Dossier PR awaits your decision. The crew can draft the first sprint plan without waiting."
      : "No first sprint proposal yet. Check Crew → Jobs for analysis and planning progress.",
  };
}
