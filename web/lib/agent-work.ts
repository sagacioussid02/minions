/**
 * A crew member's own work, for the activity profile (#335).
 *
 * The activity feed lists what happened in runs the member sat in on, which
 * every participant shares. This is the other half: what this member built,
 * proposed or was assigned, with the sprint or issue, the effort and what
 * came of it.
 *
 * Pure: no database, no React. Tested by scripts/agent-work-test.cjs.
 */

export type WorkKind = "built" | "proposed" | "assigned";

export type WorkRow = {
  kind: WorkKind;
  at: string;
  project: string;
  decision_id: string | null;
  summary: string | null;
  task_title: string | null;
  sprint_number: number | null;
  estimated_effort: string | null;
  status: string | null;
  pr_url: string | null;
  /** Engineer-run payload fields; null for proposals and assignments. */
  run: Record<string, unknown> | null;
  cost_usd: number | null;
};

export type WorkLine = {
  kind: WorkKind;
  at: string;
  project: string;
  title: string;
  /** "Sprint 9" or "Issue #114"; null when neither is recorded. */
  sprint: string | null;
  issue: string | null;
  outcome: string;
  tone: "good" | "open" | "bad" | "plain";
  /** Why a run stopped. */
  detail: string | null;
  /** Effort: the estimate, then what it actually took. */
  facts: string[];
  pr_url: string | null;
  decision_id: string | null;
  /** An open PR's merge requirements, as the review loop last recorded them (engineer-loop D4). */
  requirements: Requirement[];
};

export type Requirement = {
  name: string;
  label: string;
  /** null: not decided yet. */
  met: boolean | null;
  detail: string;
};

const REQUIREMENT_LABEL: Record<string, string> = {
  peer: "Peer review",
  qa: "QA",
  verification: "Self-verification",
  permission: "Merge permission",
};

/** The requirements recorded on an engineer run; malformed entries are dropped. */
export function requirementsOf(run: Record<string, unknown> | null): Requirement[] {
  const raw = run?.requirements;
  if (!Array.isArray(raw)) return [];
  const out: Requirement[] = [];
  for (const r of raw) {
    if (!r || typeof r !== "object") continue;
    const o = r as Record<string, unknown>;
    const name = text(o.name);
    if (!name) continue;
    out.push({
      name,
      label: REQUIREMENT_LABEL[name] ?? name,
      met: o.met === true ? true : o.met === false ? false : null,
      detail: text(o.detail) ?? "",
    });
  }
  return out;
}

const EFFORT: Record<string, string> = { xs: "XS", s: "S", m: "M", l: "L", xl: "XL" };

function text(v: unknown): string | null {
  return typeof v === "string" && v.trim() ? v.trim() : null;
}

function num(v: unknown): number | null {
  const n = typeof v === "string" && v.trim() ? Number(v) : v;
  return typeof n === "number" && Number.isFinite(n) ? n : null;
}

function plural(n: number, one: string, many = `${one}s`): string {
  return `${n} ${n === 1 ? one : many}`;
}

function titleAndIssue(row: WorkRow): { title: string; issue: string | null } {
  const raw = text(row.task_title) ?? text(row.summary);
  const found = /^Issue #(\d+):\s*/.exec(row.summary ?? "");
  const issue = found ? `Issue #${found[1]}` : null;
  if (!raw) return { title: "Run with no recorded task or title", issue };
  return { title: raw.replace(/^Issue #\d+:\s*/, ""), issue };
}

type Outcome = { outcome: string; tone: WorkLine["tone"]; detail: string | null };

function runOutcome(row: WorkRow): Outcome {
  const run = row.run ?? {};
  const pr = num(run.pr_number);
  const name = pr !== null ? `PR #${pr}` : "PR";
  const state = text(run.pr_state);
  if (state === "merged" || text(run.merged_at)) {
    return { outcome: `${name} merged`, tone: "good", detail: null };
  }
  if (state === "closed") {
    return { outcome: `${name} closed without merging`, tone: "bad", detail: null };
  }
  if (run.skipped === true || run.skipped === "true") {
    return { outcome: "Stopped before a PR", tone: "bad", detail: text(run.skip_reason) };
  }
  if (pr !== null || row.pr_url) {
    const waits = text(run.waiting_on);
    return { outcome: `${name} open`, tone: "open", detail: waits ? `Waits on: ${waits}` : null };
  }
  return { outcome: "No PR recorded", tone: "plain", detail: null };
}

function proposalOutcome(status: string | null): Outcome {
  switch (status) {
    case "executed":
      return { outcome: "Approved and built", tone: "good", detail: null };
    case "approved":
      return { outcome: "Approved", tone: "good", detail: null };
    case "pending":
      return { outcome: "Waiting for your approval", tone: "open", detail: null };
    case "rejected":
      return { outcome: "Rejected", tone: "bad", detail: null };
    case "timed_out":
      return { outcome: "Timed out without an answer", tone: "bad", detail: null };
    default:
      return {
        outcome: status ? status.replaceAll("_", " ") : "Unknown",
        tone: "plain",
        detail: null,
      };
  }
}

function assignedOutcome(status: string | null): Outcome {
  return {
    outcome: status ? status.replaceAll("_", " ") : "assigned",
    tone: status === "blocked" ? "bad" : status === "done" ? "good" : "open",
    detail: null,
  };
}

export function workLine(row: WorkRow): WorkLine {
  const { title, issue } = titleAndIssue(row);
  const { outcome, tone, detail } =
    row.kind === "built"
      ? runOutcome(row)
      : row.kind === "proposed"
        ? proposalOutcome(row.status)
        : assignedOutcome(row.status);

  const facts: string[] = [];
  const effort = row.estimated_effort ? EFFORT[row.estimated_effort.toLowerCase()] : null;
  if (effort) facts.push(`estimated ${effort}`);
  if (row.run) {
    const files = Array.isArray(row.run.files_changed) ? row.run.files_changed.length : 0;
    if (files) facts.push(plural(files, "file"));
    const rounds = num(row.run.iteration_count);
    if (rounds) facts.push(plural(rounds, "rework round"));
    const retries = num(row.run.preflight_retries);
    if (retries) facts.push(plural(retries, "preflight retry", "preflight retries"));
  }
  if (row.cost_usd && row.cost_usd > 0) {
    facts.push(row.cost_usd < 0.01 ? "under $0.01" : `$${row.cost_usd.toFixed(2)}`);
  }

  return {
    kind: row.kind,
    at: row.at,
    project: row.project,
    title,
    sprint: row.sprint_number !== null ? `Sprint ${row.sprint_number}` : null,
    issue,
    outcome,
    tone,
    detail,
    facts,
    // A URL that failed the repo check is never linked.
    pr_url: row.run?.pr_url_unverified ? null : row.pr_url,
    decision_id: row.decision_id,
    requirements: row.kind === "built" && tone === "open" ? requirementsOf(row.run) : [],
  };
}

/** Newest first, at most `limit`. */
export function workLines(rows: WorkRow[], limit = 12): WorkLine[] {
  return [...rows]
    .sort((a, b) => b.at.localeCompare(a.at))
    .slice(0, limit)
    .map(workLine);
}
