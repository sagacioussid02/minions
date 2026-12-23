/**
 * What a sprint card says it is waiting on, and who has to act.
 *
 * A red chip on a card ("CI is failing", "changes requested") means nothing
 * to an owner unless the card also says what happens next. This builds that
 * line from the card's own fields, and says plainly when the facts behind it
 * are old, because a 9-day-old "CI is failing" is a statement about the last
 * time anyone looked, not about now.
 *
 * Pure; tested in scripts/card-plan-test.cjs.
 */

export type PlanCard = {
  pr_state: string | null;
  pr_url: string | null;
  column: string | null;
  ci_conclusion: string | null;
  ci_checked_at?: string | null;
  review_status: string;
  iteration_count: number;
  last_failure_kind: string | null;
  merge_blocked_reason: string | null;
  human_handoff_posted_at: string | null;
  live_crew?: unknown;
  /** GitHub's own review state for the PR (an owner's "Request changes" lands here). */
  gh_review_state?: string | null;
  /** Since when the PR has waited on a repair (the last crew push, or review start). */
  repair_waiting_since?: string | null;
};

export type CardPlan = {
  /** "owner": the owner has to do something. "crew": the crew has it. "wait": nothing is wrong. */
  who: "owner" | "crew" | "wait";
  line: string;
  /** Set when the CI status the card shows has not been refreshed lately. */
  staleNote: string | null;
};

/** A CI status older than this is called out as old. */
export const STALE_AFTER_HOURS = 24;

/**
 * A changes-requested PR with no fix pushed for longer than this is called
 * stalled (first-user test B3: PR #5 waited 2 h 46 min while the card said
 * "The engineer addresses them on the next sweep. Nothing is needed from
 * you yet."). Two review passes plus one engineer run fit well inside it.
 */
export const REPAIR_STALL_HOURS = 3;

function ago(iso: string, nowMs: number): string {
  const h = Math.floor((nowMs - Date.parse(iso)) / 3_600_000);
  if (h < 48) return `${Math.max(h, 1)} hours ago`;
  return `${Math.floor(h / 24)} days ago`;
}

export function isOpenPr(card: Pick<PlanCard, "pr_state" | "pr_url">): boolean {
  return card.pr_url !== null && card.pr_state === "open";
}

/** The plan for a card with an open PR, or null when there is nothing to say. */
export function cardPlan(card: PlanCard, nowMs: number): CardPlan | null {
  if (!isOpenPr(card)) return null;

  let staleNote: string | null = null;
  if (card.ci_checked_at) {
    const hours = (nowMs - Date.parse(card.ci_checked_at)) / 3_600_000;
    if (Number.isFinite(hours) && hours > STALE_AFTER_HOURS) {
      staleNote = `CI was last checked ${ago(card.ci_checked_at, nowMs)}. What you see may be out of date, and the crew's PR checks may not be running.`;
    }
  } else if (card.ci_conclusion && card.ci_conclusion !== "none") {
    staleNote = "When CI was last checked is not recorded, so this status may be out of date.";
  }

  const handedOff =
    card.human_handoff_posted_at !== null ||
    /operator must intervene|owner/i.test(card.merge_blocked_reason ?? "");
  if (handedOff) {
    return {
      who: "owner",
      line:
        "Needs you. The crew has used its fix rounds on this PR and has stopped. " +
        "Open the PR and fix it, or close it if you no longer want the change.",
      staleNote,
    };
  }
  if (card.live_crew) {
    return { who: "crew", line: "The crew is working on this right now.", staleNote };
  }
  if (card.ci_conclusion === "failure") {
    return {
      who: "crew",
      line:
        "CI is failing. The crew retries a fix on its next sweep and hands the PR to you if its fix rounds run out. " +
        (card.iteration_count > 0 ? `Fix attempts so far: ${card.iteration_count}. ` : "") +
        "Nothing is needed from you yet.",
      staleNote,
    };
  }
  const ownerAsked = card.gh_review_state === "changes_requested";
  if (ownerAsked || card.review_status === "changes_requested") {
    const who = ownerAsked ? "You asked for changes on GitHub" : "A crew reviewer asked for changes";
    const since = card.repair_waiting_since ? Date.parse(card.repair_waiting_since) : NaN;
    const waitedHours = Number.isFinite(since) ? (nowMs - since) / 3_600_000 : 0;
    if (waitedHours > REPAIR_STALL_HOURS) {
      // Never "nothing is needed" over a repair that has not happened: say
      // it is late, plainly, so the owner is not told all is well.
      return {
        who: "crew",
        line:
          `${who}, and no fix has been pushed in ${ago(card.repair_waiting_since as string, nowMs)}. ` +
          "That is longer than a repair should take; the crew's repair has stalled.",
        staleNote,
      };
    }
    return {
      who: "crew",
      line: ownerAsked
        ? "You asked for changes on GitHub. The crew queues an engineer to push a fix to this PR, answering your review first."
        : "A crew reviewer asked for changes. An engineer is queued to push a fix to this PR.",
      staleNote,
    };
  }
  if (card.last_failure_kind === "merge_conflict") {
    return {
      who: "crew",
      line: "This PR conflicts with its base branch. The crew resolves it on the next sweep.",
      staleNote,
    };
  }
  if (card.ci_conclusion === "pending") {
    return { who: "wait", line: "CI is running.", staleNote };
  }
  if (card.ci_conclusion === "success") {
    return {
      who: card.column === "review" ? "owner" : "wait",
      line:
        card.column === "review"
          ? "CI is green. Waiting for a merge."
          : "CI is green. The crew is reviewing it.",
      staleNote,
    };
  }
  return { who: "wait", line: "Waiting for the crew's review.", staleNote };
}

export type OpenPrBreakdown = {
  total: number;
  readyToMerge: number; // Review column: CI green, waiting on a merge
  beingFixed: number; // CI failing or changes requested
  other: number; // running CI, in review, not yet checked, or no CI configured
  noCi: number; // subset of `other`: the repo has no CI workflows (#318)
};

/** How the open PRs split across the board's columns, so the count matches the sidebar's. */
export function openPrBreakdown(
  cards: Array<
    Pick<PlanCard, "pr_state" | "pr_url" | "column" | "ci_conclusion" | "review_status" | "gh_review_state">
  >,
): OpenPrBreakdown {
  const open = cards.filter(isOpenPr);
  const readyToMerge = open.filter((c) => c.column === "review").length;
  const beingFixed = open.filter(
    (c) =>
      c.column !== "review" &&
      (c.ci_conclusion === "failure" ||
        c.review_status === "changes_requested" ||
        c.gh_review_state === "changes_requested"),
  ).length;
  const other = open.length - readyToMerge - beingFixed;
  const noCi = open.filter(
    (c) =>
      c.column !== "review" &&
      c.ci_conclusion === "none" &&
      c.review_status !== "changes_requested",
  ).length;
  return { total: open.length, readyToMerge, beingFixed, other, noCi: Math.min(noCi, other) };
}

export function breakdownLine(b: OpenPrBreakdown): string {
  if (b.total === 0) return "";
  const parts: string[] = [];
  if (b.readyToMerge) parts.push(`${b.readyToMerge} ready to merge (Review)`);
  if (b.beingFixed) parts.push(`${b.beingFixed} being fixed (In Progress: CI failing or changes requested)`);
  const noCi = b.noCi ?? 0;
  if (b.other - noCi > 0) parts.push(`${b.other - noCi} in review or waiting on CI`);
  if (noCi) parts.push(`${noCi} with no CI configured`);
  return `${b.total} open ${b.total === 1 ? "PR" : "PRs"}: ${parts.join(", ")}.`;
}
