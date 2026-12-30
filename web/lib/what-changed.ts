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
  /** How many of the tenant's project rows resolve to this project's
   * display name. Above 1, spend recorded under the name is the shared
   * aggregate, not this project's own (#772 follow-up, Dot #784 r2). */
  shared_projects?: number;
  /** The display name spend is recorded under (for the shared line). */
  recorded_name?: string;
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

/** Mirror of lib/unattributed.ts roundCents and usd; kept local because
 * this module is pure and import-free. A test pins the pairs equal. */
export function roundCents(usd: number): number {
  if (!Number.isFinite(usd)) return 0;
  const r = (Math.sign(usd) * Math.round(Math.abs(usd) * 100 + 1e-9)) / 100;
  return r === 0 ? 0 : r;
}

export function usd(value: number): string {
  const r = roundCents(value);
  const abs = "$" + Math.abs(r).toFixed(2);
  return r < 0 ? "-" + abs : abs;
}

export function numbersLine(n: ProjectNumbers): string {
  const parts = [`${plural(n.sprints_proposed, "sprint")} proposed`, `${n.sprints_approved} approved`];
  if (n.sprints_held > 0) parts.push(`${n.sprints_held} held or withdrawn`);
  parts.push(`${plural(n.prs_merged, "PR")} merged`);
  parts.push(`${plural(n.questions, "question")} asked`);
  const loose = n.unattributed_usd ?? 0;
  if (n.shared_projects !== undefined && n.shared_projects > 1) {
    // The name is shared: what is recorded under it is the aggregate, and
    // this project's own share is unknown. Say that, never "spent".
    const where = n.recorded_name ? ` under the shared name ${n.recorded_name}` : " under a shared name";
    parts.push(
      `${usd(n.spend_usd)} recorded${where} (${n.shared_projects} projects; this project's own spend is unverified)`,
    );
    return parts.join(" · ");
  }
  parts.push(
    // Signed (#772 follow-up), cents by the same policy as
    // lib/unattributed.ts (a test pins the two equal).
    roundCents(loose) !== 0
      ? `${usd(n.spend_usd)} spent (${usd(loose)} with no run recorded${roundCents(loose) < 0 ? " (corrections)" : ""})`
      : `${usd(n.spend_usd)} spent`,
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
