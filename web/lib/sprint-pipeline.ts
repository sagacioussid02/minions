/**
 * The Sprint page's pipeline view (#347 Phase 4): every sprint card placed
 * at the stage its own record has actually reached — Proposed → Approved →
 * Building → PR opened → In review → Merged — plus a Blocked placement for
 * the #410 case (an engineer run that stopped and opened no PR) and no
 * placement at all for sprints that never entered the pipeline (rejected,
 * expired, or a PR closed without merging; the board views still show
 * those, the pipeline says they aren't in it rather than inventing a stage).
 *
 * Pure functions of the SprintCard fields listSprintBoard already derives —
 * no new queries, no new state. The stage for a card comes from the same
 * sources the board card reads: the Decision's status, the board column,
 * and the synced PR state. "PR opened" requires a PR number or URL, for
 * the same reason #410 gave the board: a stage a card lands in only when
 * the thing it names exists.
 */
import type { SprintCard } from "./schemas";

export type PipelineStage =
  | "proposed"
  | "approved"
  | "building"
  | "pr_opened"
  | "in_review"
  | "merged";

export type PipelinePlacement =
  | { stage: PipelineStage }
  | { stage: "blocked"; reason: string }
  | { stage: null };

/** The card fields the placement reads — a SprintCard always satisfies it. */
export type PipelineCard = Pick<
  SprintCard,
  | "decision_status"
  | "column"
  | "pr_state"
  | "pr_url"
  | "pr_number"
  | "ci_conclusion"
  | "review_status_label"
  | "crew_last_action"
>;

export const PIPELINE_STAGES: ReadonlyArray<{
  stage: PipelineStage;
  label: string;
  /** Shown in the stage box when it holds no cards — honest, never filler. */
  empty: string;
}> = [
  {
    stage: "proposed",
    label: "Proposed",
    empty: "Nothing is waiting on a decision. When the crew drafts a plan, it lands here first.",
  },
  {
    stage: "approved",
    label: "Approved",
    empty: "Nothing approved is waiting to start. Approved sprints pass through here on their way to the crew.",
  },
  {
    stage: "building",
    label: "Building",
    empty: "Nobody is building right now — the crew is idle, and this column says so.",
  },
  {
    stage: "pr_opened",
    label: "PR opened",
    empty: "No open PR right now. A card only lands here when a real PR exists — never on a promise.",
  },
  {
    stage: "in_review",
    label: "In review",
    empty: "No PR is in review. A card lands here when its PR is open and waiting on merge.",
  },
  {
    stage: "merged",
    label: "Merged",
    empty: "Nothing has shipped in this window yet. Merged PRs land here.",
  },
];

/**
 * The #410 condition, restated on the card's own fields: the Decision was
 * executed and the card sits in a working column, yet no PR exists — no
 * URL, no number, no CI result, no synced PR state. sprintReviewState
 * derives the "No PR opened" label from exactly this; the label is the
 * primary signal and this is the fallback for payloads that predate it.
 */
export function isNoPrRun(card: PipelineCard): boolean {
  return (
    card.decision_status === "executed" &&
    card.pr_url === null &&
    card.pr_number === null &&
    card.ci_conclusion === null &&
    card.pr_state === null &&
    (card.column === "in_progress" || card.column === "review")
  );
}

function blockedReason(card: PipelineCard): string {
  // crew_last_action is sprintReviewState's sentence for this card; for the
  // no-PR case it already names the recorded reason and the way out.
  const action = card.crew_last_action?.trim();
  if (action && /no PR/i.test(action)) return action;
  return "The engineer run stopped and opened no PR. Check Crew Jobs for the reason, then re-plan.";
}

/** Where one card sits in the pipeline — or that it is blocked, or not in it. */
export function pipelinePlacement(card: PipelineCard): PipelinePlacement {
  // Blocked first: a run that opened no PR sits in a working column and
  // would otherwise masquerade as Building or In review.
  if (card.review_status_label === "No PR opened" || isNoPrRun(card)) {
    return { stage: "blocked", reason: blockedReason(card) };
  }
  if (card.pr_state === "merged") return { stage: "merged" };
  // Never entered the pipeline, or left it without shipping: no stage.
  if (card.decision_status === "rejected" || card.decision_status === "timed_out") {
    return { stage: null };
  }
  if (card.pr_state === "closed") return { stage: null };
  switch (card.column) {
    case "awaiting_you":
    case "backlog":
      return { stage: "proposed" };
    case "approved":
      return { stage: "approved" };
    case "review":
      return { stage: "in_review" };
    case "in_progress":
      return card.pr_number !== null || card.pr_url !== null
        ? { stage: "pr_opened" }
        : { stage: "building" };
    default:
      // "done" without a merged PR (closed unmerged, rejected, expired).
      return { stage: null };
  }
}

export type PipelineGroups = {
  stages: Record<PipelineStage, SprintCard[]>;
  blocked: Array<{ card: SprintCard; reason: string }>;
  /** Cards with no pipeline stage — counted and named, never hidden. */
  unplaced: SprintCard[];
};

/** Place every card; stage arrays keep the board's card order. */
export function groupPipeline(cards: SprintCard[]): PipelineGroups {
  const stages: Record<PipelineStage, SprintCard[]> = {
    proposed: [],
    approved: [],
    building: [],
    pr_opened: [],
    in_review: [],
    merged: [],
  };
  const blocked: PipelineGroups["blocked"] = [];
  const unplaced: SprintCard[] = [];
  for (const card of cards) {
    const placement = pipelinePlacement(card);
    if (placement.stage === "blocked") {
      blocked.push({ card, reason: placement.reason });
    } else if (placement.stage === null) {
      unplaced.push(card);
    } else {
      stages[placement.stage].push(card);
    }
  }
  return { stages, blocked, unplaced };
}
