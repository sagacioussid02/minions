/**
 * "What changed" on a project page (project-direction A3). Pure: the loader
 * in `project-page.ts` reads, these decide what is said.
 *
 * Only merged work counts as a change; the points come from
 * `project_summaries`, written from merged PRs' diffs. In progress and the
 * numbers line are computed here from records, never by a model.
 */

export type SummaryPoint = { text: string; prs: number[]; area: string };

export type Summary = {
  generated_at: string;
  through_merged_at: string | null;
  functional: SummaryPoint[];
  non_functional: SummaryPoint[];
  writer: "model" | "fallback";
};

export type MergedPr = { number: number; url: string | null; merged_at: string };

export type ProjectNumbers = {
  sprints_proposed: number;
  sprints_approved: number;
  sprints_held: number;
  prs_merged: number;
  questions: number;
  spend_usd: number;
  /** Spend recorded before runs existed, or by work not yet tied to a run. */
  unattributed_usd?: number;
};

export type InProgressInput = {
  open_prs: number;
  pending_sprint: number | null;
  approved_not_started: number | null;
};

const MAX_POINTS = 5;

function plural(n: number, one: string, many = one + "s"): string {
  return `${n} ${n === 1 ? one : many}`;
}

/** Showing the summary as current would be wrong once a newer merge exists. */
export function summaryIsStale(summary: Summary | null, newestMergeAt: string | null): boolean {
  if (!newestMergeAt) return false;
  if (!summary?.through_merged_at) return true;
  return Date.parse(newestMergeAt) > Date.parse(summary.through_merged_at);
}

export function capped(points: SummaryPoint[] | undefined): SummaryPoint[] {
  return (points ?? []).slice(0, MAX_POINTS);
}

/** At most two points, each a fact from a record. */
export function inProgressPoints(i: InProgressInput): string[] {
  const out: string[] = [];
  if (i.open_prs > 0) out.push(`${plural(i.open_prs, "pull request")} open for review`);
  if (i.approved_not_started !== null) {
    out.push(`Sprint ${i.approved_not_started} approved; the engineer hasn't opened its PR yet`);
  } else if (i.pending_sprint !== null) {
    out.push(`Sprint ${i.pending_sprint} is waiting on your approval`);
  }
  return out.slice(0, 2);
}

/** Mirror of lib/unattributed.ts roundCents; kept local because this
 * module is pure and import-free. A test pins the two equal. */
export function roundCents(usd: number): number {
  if (!Number.isFinite(usd)) return 0;
  const r = (Math.sign(usd) * Math.round(Math.abs(usd) * 100 + 1e-9)) / 100;
  return r === 0 ? 0 : r;
}

export function numbersLine(n: ProjectNumbers): string {
  const parts = [`${plural(n.sprints_proposed, "sprint")} proposed`, `${n.sprints_approved} approved`];
  if (n.sprints_held > 0) parts.push(`${n.sprints_held} held or withdrawn`);
  parts.push(`${plural(n.prs_merged, "PR")} merged`);
  parts.push(`${plural(n.questions, "question")} asked`);
  const loose = n.unattributed_usd ?? 0;
  parts.push(
    // Signed (#772 follow-up), cents by the same policy as
    // lib/unattributed.ts (a test pins the two equal).
    roundCents(loose) !== 0
      ? `$${n.spend_usd.toFixed(2)} spent (${roundCents(loose) < 0 ? "-" : ""}$${Math.abs(roundCents(loose)).toFixed(2)} unattributed${roundCents(loose) < 0 ? " corrections" : ""})`
      : `$${n.spend_usd.toFixed(2)} spent`,
  );
  return parts.join(" · ");
}

/** The PRs a point cites; a number with no record still shows, unlinked. */
export function evidenceFor(point: SummaryPoint, merged: MergedPr[]): MergedPr[] {
  const byNumber = new Map(merged.map((m) => [m.number, m]));
  return point.prs.map((n) => byNumber.get(n) ?? { number: n, url: null, merged_at: "" });
}

/** What the card says when nothing has merged yet. */
export function emptyChangesLine(i: InProgressInput): string {
  if (i.pending_sprint !== null) {
    return `Nothing merged yet. Sprint ${i.pending_sprint} is waiting on your approval.`;
  }
  if (i.open_prs > 0) return "Nothing merged yet. The crew's first pull requests are open for review.";
  return "Nothing merged yet.";
}
