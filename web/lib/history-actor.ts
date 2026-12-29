/**
 * Who a settings-history row names (first-user test M2).
 *
 * The history said "you" for every change not made by the migration, so
 * the planning crew dropping a planned sprint goal ("crew:planning") read
 * as the owner editing their own goals.
 */
export function historyActor(by: string | null | undefined): string {
  if (by === "migration") return "set up by Minions";
  if (by && by.startsWith("crew:")) {
    const what = by.slice("crew:".length).replace(/_/g, " ").trim();
    return what ? `the crew (${what})` : "the crew";
  }
  return "you";
}
