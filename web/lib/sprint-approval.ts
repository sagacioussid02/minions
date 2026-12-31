/**
 * Optimistic card state right after the owner approves (#227).
 *
 * The approval request saves the decision and queues its engineer run. Until
 * the board refetches, the card would keep its pre-approval look, which a
 * first user reads as "my approval didn't work". This is the state the
 * server will report: in the Approved column, with a queued execute job.
 * The refetch that follows replaces it with the server's truth.
 */
import type { SprintBoard, SprintCard } from "./schemas";

export function approvedCard(card: SprintCard, now: Date = new Date()): SprintCard {
  return {
    ...card,
    // The state line (#293) reads these, so the optimistic card must flip
    // them too or it would keep saying "Waiting for your approval".
    decision_status: "approved",
    resolved_at: now.toISOString(),
    column: "approved",
    review_status: "not_started",
    review_status_label: "Approved · queued",
    crew_last_action: "Approved; the engineer run is queued.",
    // The "owner wasn't notified" warning (#226) only applies while pending.
    notification_error: null,
    execution_job: card.execution_job ?? {
      status: "pending",
      run_at: now.toISOString(),
      attempts: 0,
      last_error: null,
    },
  };
}

export function withApproved(
  board: SprintBoard | undefined,
  decisionId: string,
  now: Date = new Date(),
): SprintBoard | undefined {
  if (!board) return board;
  return {
    ...board,
    cards: board.cards.map((c) => (c.decision_id === decisionId ? approvedCard(c, now) : c)),
  };
}
