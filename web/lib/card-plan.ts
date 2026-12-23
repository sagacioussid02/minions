/**
 * What a sprint card says it is waiting on, and who has to act.
 *
 * A red chip on a card ("CI is failing", "changes requested") means nothing
 * to an owner unless the card also says what happens next. This builds that
 * line from the card's own fields, and says plainly when the facts behind it
 * are old, because a 9-day-old "CI is failing" is a statement about the last
 * time anyone looked, not about now.
 *
 * One readiness rule (`prReadiness`) feeds the card line, the open-PR
 * breakdown and the board's labels, so one PR cannot be "ready to merge" in
 * one place and "being fixed" in another (review of #602). A standing
 * request for changes outranks green CI and the Review column. The board's
 * SQL column rule in queries.ts mirrors it.
 *
 * Pure; tested in scripts/card-plan-test.cjs.
 */

export type RepairEvidence = {
  /** "queued": a fix decision is approved and waiting to run; "ran": it ran. */
  status: "queued" | "ran";
  at: string;
};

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
  /** GitHub's standing review state, from the PR sync's replay of every review. */
  gh_review_state?: string | null;
  /** When the standing GitHub change request was submitted, and on which commit. */
  gh_changes_requested_at?: string | null;
  gh_changes_requested_commit?: string | null;
  /** The PR's head at the last sync. */
  gh_head_sha?: string | null;
  /** A review event arrived after the last sync: HQ is still reading it. */
  gh_review_event_at?: string | null;
  last_synced_at?: string | null;
  /** When the crew's reviewers last asked for changes. */
  crew_changes_requested_at?: string | null;
  /** The repair queue's own record for this PR, or null when there is none. */
  repair?: RepairEvidence | null;
};

export type CardPlan = {
  /** "owner": the owner has to do something. "crew": the crew has it. "wait": nothing is wrong. */
  who: "owner" | "crew" | "wait";
  line: string;
  /** Set when the status the card shows may be out of date. */
  staleNote: string | null;
};

export type Readiness =
  | "handed_off"
  | "changes_requested"
  | "ci_failing"
  | "conflict"
  | "ci_running"
  | "ready_to_merge"
  | "in_review"
  | "waiting";

/** A CI status older than this is called out as old. */
export const STALE_AFTER_HOURS = 24;

/**
 * A standing change request with no fix queued or pushed for longer than
 * this is called stalled (first-user test B3: PR #5 waited 2 h 46 min while
 * the card said "Nothing is needed from you yet"). Two review passes plus
 * one engineer run fit well inside it.
 */
export const REPAIR_STALL_HOURS = 3;

function hoursSince(iso: string, nowMs: number): number {
  return (nowMs - Date.parse(iso)) / 3_600_000;
}

function validTime(iso: string | null | undefined): iso is string {
  return typeof iso === "string" && Number.isFinite(Date.parse(iso));
}

function ago(iso: string, nowMs: number): string {
  const h = Math.floor(hoursSince(iso, nowMs));
  if (h < 1) return "less than an hour ago";
  if (h < 48) return `${h} hour${h === 1 ? "" : "s"} ago`;
  return `${Math.floor(h / 24)} days ago`;
}

export function isOpenPr(card: Pick<PlanCard, "pr_state" | "pr_url">): boolean {
  return card.pr_url !== null && card.pr_state === "open";
}

function handedOff(card: Pick<PlanCard, "human_handoff_posted_at" | "merge_blocked_reason">): boolean {
  return (
    card.human_handoff_posted_at !== null ||
    /operator must intervene|owner/i.test(card.merge_blocked_reason ?? "")
  );
}

/** Is a request for changes standing, on GitHub or from the crew? */
export function changesStanding(card: Pick<PlanCard, "gh_review_state" | "review_status">): boolean {
  return card.gh_review_state === "changes_requested" || card.review_status === "changes_requested";
}

type ReadinessCard = Pick<
  PlanCard,
  | "column"
  | "ci_conclusion"
  | "review_status"
  | "gh_review_state"
  | "last_failure_kind"
  | "human_handoff_posted_at"
  | "merge_blocked_reason"
>;

/**
 * The one readiness rule. Order matters: a hand-off, then a standing request
 * for changes (it outranks green CI and the Review column), then CI.
 */
export function prReadiness(card: ReadinessCard): Readiness {
  if (handedOff(card)) return "handed_off";
  if (changesStanding(card)) return "changes_requested";
  if (card.ci_conclusion === "failure") return "ci_failing";
  if (card.last_failure_kind === "merge_conflict") return "conflict";
  if (card.ci_conclusion === "pending") return "ci_running";
  if (card.ci_conclusion === "success") return card.column === "review" ? "ready_to_merge" : "in_review";
  return "waiting";
}

/** The newest standing request time that is actually recorded, or null. */
function standingSince(card: PlanCard): string | null {
  const times = [
    card.gh_review_state === "changes_requested" ? card.gh_changes_requested_at : null,
    card.review_status === "changes_requested" ? card.crew_changes_requested_at : null,
  ].filter(validTime);
  if (times.length === 0) return null;
  return times.reduce((a, b) => (Date.parse(a) > Date.parse(b) ? a : b));
}

function changesLine(card: PlanCard, nowMs: number): string {
  const onGitHub = card.gh_review_state === "changes_requested";
  // Neutral on purpose: HQ does not verify which person submitted a GitHub
  // review, so it never says "you".
  const who = onGitHub ? "A reviewer on GitHub asked for changes" : "A crew reviewer asked for changes";

  // A fix pushed after the GitHub request now waits on that reviewer.
  if (
    onGitHub &&
    card.gh_head_sha &&
    card.gh_changes_requested_commit &&
    card.gh_head_sha !== card.gh_changes_requested_commit
  ) {
    return `${who} on an earlier commit. A fix has been pushed since, and the reviewer has not looked at it yet.`;
  }

  const since = standingSince(card);
  const when = since ? ` ${ago(since, nowMs)}` : "";
  const repair = card.repair ?? null;
  if (repair && validTime(repair.at) && (!since || Date.parse(repair.at) >= Date.parse(since))) {
    if (repair.status === "queued") {
      return `${who}${when}. A fix for the crew was queued ${ago(repair.at, nowMs)} and has not run yet.`;
    }
    return `${who}${when}. The crew's fix ran ${ago(repair.at, nowMs)}, but no new commit has shown up on the PR yet.`;
  }
  if (!since) {
    return `${who}. HQ has no record of when, and no fix is queued yet.`;
  }
  if (hoursSince(since, nowMs) > REPAIR_STALL_HOURS) {
    return `${who}${when}, and no fix has been queued or pushed since. The repair has stalled.`;
  }
  return `${who}${when}. No fix is queued yet.`;
}

/** The plan for a card with an open PR, or null when there is nothing to say. */
export function cardPlan(card: PlanCard, nowMs: number): CardPlan | null {
  if (!isOpenPr(card)) return null;

  const notes: string[] = [];
  if (card.ci_checked_at) {
    const hours = hoursSince(card.ci_checked_at, nowMs);
    if (Number.isFinite(hours) && hours > STALE_AFTER_HOURS) {
      notes.push(
        `CI was last checked ${ago(card.ci_checked_at, nowMs)}. What you see may be out of date, and the crew's PR checks may not be running.`,
      );
    }
  } else if (card.ci_conclusion && card.ci_conclusion !== "none") {
    notes.push("When CI was last checked is not recorded, so this status may be out of date.");
  }
  if (
    validTime(card.gh_review_event_at) &&
    (!validTime(card.last_synced_at) || Date.parse(card.gh_review_event_at) > Date.parse(card.last_synced_at))
  ) {
    notes.push("A new review arrived on GitHub and HQ has not read it yet, so the review state here may change.");
  }
  const staleNote = notes.length ? notes.join(" ") : null;

  const readiness = prReadiness(card);
  if (readiness === "handed_off") {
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
  switch (readiness) {
    case "changes_requested":
      return { who: "crew", line: changesLine(card, nowMs), staleNote };
    case "ci_failing":
      return {
        who: "crew",
        line:
          "CI is failing. The crew retries a fix on its next sweep and hands the PR to you if its fix rounds run out. " +
          (card.iteration_count > 0 ? `Fix attempts so far: ${card.iteration_count}. ` : "") +
          "Nothing is needed from you yet.",
        staleNote,
      };
    case "conflict":
      return {
        who: "crew",
        line: "This PR conflicts with its base branch. The crew resolves it on the next sweep.",
        staleNote,
      };
    case "ci_running":
      return { who: "wait", line: "CI is running.", staleNote };
    case "ready_to_merge":
      return { who: "owner", line: "CI is green. Waiting for a merge.", staleNote };
    case "in_review":
      return { who: "wait", line: "CI is green. The crew is reviewing it.", staleNote };
    default:
      return { who: "wait", line: "Waiting for the crew's review.", staleNote };
  }
}

export type OpenPrBreakdown = {
  total: number;
  readyToMerge: number; // CI green, nothing standing against it, waiting on a merge
  beingFixed: number; // CI failing or changes requested
  other: number; // running CI, in review, not yet checked, handed off, or no CI configured
  noCi: number; // subset of `other`: the repo has no CI workflows (#318)
};

type BreakdownCard = ReadinessCard & Pick<PlanCard, "pr_state" | "pr_url">;

/** How the open PRs split, by the same readiness rule the cards use. */
export function openPrBreakdown(cards: BreakdownCard[]): OpenPrBreakdown {
  const open = cards.filter(isOpenPr).map((c) => ({ c, r: prReadiness(c) }));
  const readyToMerge = open.filter((x) => x.r === "ready_to_merge").length;
  const beingFixed = open.filter((x) => x.r === "changes_requested" || x.r === "ci_failing").length;
  const other = open.length - readyToMerge - beingFixed;
  const noCi = open.filter((x) => x.r === "waiting" && x.c.ci_conclusion === "none").length;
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
