/**
 * Launch on Home (openspec always-busy-crew, task 9): where a project is in its
 * launch, the order to review its pull requests in, and what the crew did
 * without the owner.
 *
 * Everything here is read from records the crew already wrote. Nothing is
 * inferred: a number with no record behind it is shown as missing, not zero.
 * The pure functions are tested in scripts/launch-home-test.cjs.
 */

import type { sql as SqlFn } from "./db";
import type { OpenPr } from "./queries";
import { canonicalPrKey } from "./pr-verification";

export const LAUNCH_SPRINTS = 3;

// ---------- Launch progress

export type LaunchProgressRow = {
  project: string; // slug
  name: string;
  /** Approved or executed sprint decisions, the same count the planner uses. */
  sprints_approved: number;
  launch_mode: "auto" | "off";
  extended: boolean;
  budget_usd: number | null; // null: the owner has not set one (the default applies)
  /** The newest hold event says spend is held, with the question it asked. */
  held: boolean;
  hold_question: string | null;
  /**
   * Each approved launch sprint and where its work stands, oldest first
   * (review of #602: approval is not completion). Absent on rows built
   * before this field existed; the line then says only what was approved.
   */
  sprints?: SprintLifecycle[];
};

/**
 * Where one approved sprint's work stands, from its decisions and their
 * engineer runs:
 * - "approved": approved, and the crew has not started any of it;
 * - "running": some work is started and some is still open or unstarted;
 * - "idle": all started, nothing open, nothing merged (runs that opened no PR);
 * - "done": all started, nothing open, and at least one PR merged.
 */
export type SprintLifecycle = { number: number; state: "approved" | "running" | "idle" | "done" };

export function sprintState(f: { decisions: number; not_started: number; open_prs: number; merged: number }): SprintLifecycle["state"] {
  if (f.not_started >= f.decisions) return "approved";
  if (f.not_started > 0 || f.open_prs > 0) return "running";
  return f.merged > 0 ? "done" : "idle";
}

export type LaunchState = "off" | "planning" | "running" | "over";

/** Which launch sprint the project is in, or why it is not in one. */
export function launchPosition(row: Pick<LaunchProgressRow, "sprints_approved" | "launch_mode" | "extended">): {
  state: LaunchState;
  sprint: number; // the sprint in progress or next to plan, 1-based
  of: number;
} {
  const of = LAUNCH_SPRINTS + (row.extended ? 1 : 0);
  if (row.launch_mode === "off") return { state: "off", sprint: row.sprints_approved, of };
  if (row.sprints_approved >= of) return { state: "over", sprint: of, of };
  return {
    state: row.sprints_approved === 0 ? "planning" : "running",
    sprint: row.sprints_approved + 1,
    of,
  };
}

const STATE_WORDS: Record<SprintLifecycle["state"], string> = {
  approved: "is approved, and the crew has not started it yet",
  running: "is under way",
  idle: "has no open pull request and nothing merged yet",
  done: "is done: its work is merged",
};

export function launchLine(row: LaunchProgressRow): string {
  const p = launchPosition(row);
  if (p.state === "off") return "Launch mode is off for this project. It plans on its normal cadence.";
  if (p.state === "planning") return `Launch sprint 1 of ${p.of}: the first sprint has not been approved yet.`;
  const sprints = row.sprints ?? [];
  const latest = sprints.length ? sprints[sprints.length - 1] : null;
  const done = sprints.filter((s) => s.state === "done").length;
  if (p.state === "over") {
    // The planner's launch ends when enough sprints are approved; that is not
    // the same as the work being finished, and the line says which it is.
    if (sprints.length >= p.of && done === sprints.length) {
      return `Launch finished: all ${p.of} launch sprints are done and their work is merged. The project is back on its normal cadence.`;
    }
    const doneWords = done === 0 ? "none is done yet" : `${done} of ${sprints.length || p.of} ${done === 1 ? "is" : "are"} done`;
    return (
      `All ${p.of} launch sprints are approved, so launch planning has ended; ${doneWords}.` +
      (latest ? ` Sprint ${latest.number} ${STATE_WORDS[latest.state]}.` : "")
    );
  }
  // First-user test M3: name the sprint that is approved and say what its
  // work is doing, and the next one as not yet planned.
  const current = p.sprint - 1;
  const word = latest ? STATE_WORDS[latest.state] : "is approved";
  return `Launch sprint ${current} of ${p.of} ${word}. Sprint ${p.sprint} has not been planned yet.`;
}

type Sql = ReturnType<typeof SqlFn>;

export async function loadLaunchProgress(db: Sql, tenantId: string): Promise<LaunchProgressRow[] | null> {
  try {
    const rows = (await db`
      SELECT project,
             COALESCE(manifest_json->>'name', project) AS name,
             manifest_json->>'launch_mode' AS launch_mode,
             manifest_json->>'launch_extended' AS extended,
             manifest_json->>'launch_budget_usd' AS budget
      FROM tenant_projects
      WHERE tenant_id = ${tenantId} AND manifest_json->>'launch_eligible' = 'true'
      ORDER BY created_at
    `) as {
      project: string;
      name: string;
      launch_mode: string | null;
      extended: string | null;
      budget: string | null;
    }[];
    if (rows.length === 0) return [];
    // One row per approved sprint: the same rule as the planner's launch
    // count (scheduler.py, launch/mode.py sprints_counted): distinct sprint
    // numbers, approved or executed, no dossier merges, no dry runs.
    const lifecycle = (await db`
      SELECT d.project,
             d.sprint_number::int AS sprint,
             COUNT(*)::int AS decisions,
             COUNT(*) FILTER (WHERE d.status = 'approved' AND er.decision_id IS NULL)::int AS not_started,
             COUNT(*) FILTER (
               WHERE er.pr_url IS NOT NULL AND (er.pr_state IS NULL OR er.pr_state = 'open')
             )::int AS open_prs,
             COUNT(*) FILTER (WHERE er.pr_state = 'merged')::int AS merged
      FROM decisions d
      LEFT JOIN engineer_runs er ON er.decision_id = d.id::text AND er.tenant_id = ${tenantId}
      WHERE d.tenant_id = ${tenantId} AND d.status IN ('approved', 'executed')
        AND d.sprint_number IS NOT NULL
        AND d.type <> 'dossier_merge'
        AND COALESCE(d.payload->>'summary', '') NOT LIKE '%[DRY RUN]%'
      GROUP BY d.project, d.sprint_number
      ORDER BY d.project, d.sprint_number
    `) as { project: string; sprint: number; decisions: number; not_started: number; open_prs: number; merged: number }[];
    const holds = (await db`
      SELECT DISTINCT ON (project) project,
             payload->>'held' AS held, payload->>'question' AS question
      FROM activity_log
      WHERE tenant_id = ${tenantId} AND event = 'launch_budget_hold'
      ORDER BY project, ts DESC
    `) as { project: string; held: string | null; question: string | null }[];
    const sprintsBy = new Map<string, SprintLifecycle[]>();
    for (const l of lifecycle) {
      const arr = sprintsBy.get(l.project) ?? [];
      arr.push({ number: Number(l.sprint), state: sprintState({
        decisions: Number(l.decisions), not_started: Number(l.not_started),
        open_prs: Number(l.open_prs), merged: Number(l.merged),
      }) });
      sprintsBy.set(l.project, arr);
    }
    const hold = new Map(holds.map((h) => [h.project, h]));
    return rows.map((r) => {
      const budget = r.budget === null ? NaN : Number(r.budget);
      const h = hold.get(r.name);
      return {
        project: r.project,
        name: r.name,
        sprints_approved: (sprintsBy.get(r.name) ?? []).length,
        sprints: sprintsBy.get(r.name) ?? [],
        launch_mode: r.launch_mode === "off" ? "off" : "auto",
        extended: r.extended === "true",
        budget_usd: Number.isFinite(budget) ? budget : null,
        held: h?.held === "true",
        hold_question: h?.held === "true" ? h.question : null,
      };
    });
  } catch (err) {
    console.error("[launch-progress]", err);
    return null; // unavailable: the card says nothing rather than guess
  }
}

// ---------- Review queue

export type QueueItem = {
  project: string;
  pr_url: string;
  pr_number: number | null;
  title: string | null;
  wave: number | null;
  risk: string | null; // the planner's label; the gates may raise it
  opened_at: string | null;
  review_status: string | null;
  ci: string | null;
  blocked_reason: string | null;
};

const RISK_RANK: Record<string, number> = { high: 0, medium: 1, low: 2 };

/**
 * The order to look at pull requests in: earlier waves first (a later wave
 * cannot start until they merge), then higher risk first (the ones autonomy
 * will not take), then oldest first. A PR with no wave or no risk label comes
 * after the ones that have one.
 */
export function orderReviewQueue(items: QueueItem[]): QueueItem[] {
  const wave = (i: QueueItem) => i.wave ?? Number.MAX_SAFE_INTEGER;
  const risk = (i: QueueItem) => (i.risk && i.risk in RISK_RANK ? RISK_RANK[i.risk] : 3);
  const opened = (i: QueueItem) => (i.opened_at ? Date.parse(i.opened_at) : Number.MAX_SAFE_INTEGER);
  return [...items].sort(
    (a, b) => wave(a) - wave(b) || risk(a) - risk(b) || opened(a) - opened(b) || a.pr_url.localeCompare(b.pr_url),
  );
}

/**
 * Per project, the earliest wave that still has an open PR. A later wave is
 * held until that one merges, so the queue says it is waiting on the owner.
 */
export function heldWaves(items: QueueItem[]): Map<string, number> {
  const first = new Map<string, number>();
  for (const i of items) {
    if (i.wave === null) continue;
    const cur = first.get(i.project);
    if (cur === undefined || i.wave < cur) first.set(i.project, i.wave);
  }
  return first;
}

/** Why a PR is where it is in the queue, in one plain line. */
export function queueNote(item: QueueItem, held: Map<string, number>): string {
  const first = held.get(item.project);
  if (item.wave !== null && first !== undefined && item.wave > first) {
    return `Wave ${item.wave} is waiting for wave ${first} to merge.`;
  }
  if (item.blocked_reason) return item.blocked_reason;
  if (item.ci === "failure") return "CI is failing.";
  if (item.review_status === "changes_requested") return "The crew asked for changes.";
  if (item.review_status === "approved") return "The crew approved it; it needs a merge.";
  return "";
}

export async function loadReviewQueue(db: Sql, tenantId: string, prs: readonly OpenPr[]): Promise<QueueItem[] | null> {
  try {
    const rows = (await db`
      SELECT e.project, e.pr_url, e.completed_at,
             e.payload->>'pr_number' AS pr_number,
             e.payload->>'review_status' AS review_status,
             e.payload->>'ci_conclusion' AS ci,
             COALESCE(e.payload->>'merge_blocked_reason', e.payload->>'merge_gate_reason') AS blocked,
             d.risk AS risk, COALESCE(t.title, d.payload->>'summary') AS title,
             t.payload->>'wave' AS wave
      FROM engineer_runs e
      LEFT JOIN decisions d ON d.id::text = e.decision_id AND d.tenant_id = ${tenantId}
      LEFT JOIN tasks t ON t.id::text = e.payload->>'task_id' AND t.tenant_id = ${tenantId}
      WHERE e.tenant_id = ${tenantId} AND e.pr_state = 'open' AND e.pr_url IS NOT NULL
    `) as {
      project: string;
      pr_url: string;
      completed_at: unknown;
      pr_number: string | null;
      review_status: string | null;
      ci: string | null;
      blocked: string | null;
      risk: string | null;
      title: string | null;
      wave: string | null;
    }[];
    const verified = new Map(prs.filter(pr => pr.kind === "implementation" && pr.syncConfirmed)
      .map(pr => [canonicalPrKey(pr.prUrl), pr]));
    // Queue is only the verified implementation subset of the same set
    // Home counts. An unsynced or duplicated row never becomes another PR.
    const seen = new Set<string>();
    return rows.filter(r => {
      const key = canonicalPrKey(r.pr_url);
      if (!key || verified.get(key)?.project !== r.project || seen.has(key)) return false;
      seen.add(key);
      return true;
    }).map((r) => {
      const wave = r.wave === null ? NaN : Number(r.wave);
      const m = /\/pull\/(\d+)/.exec(r.pr_url);
      return {
        project: r.project,
        pr_url: r.pr_url,
        pr_number: m ? Number(m[1]) : r.pr_number ? Number(r.pr_number) : null,
        title: verified.get(canonicalPrKey(r.pr_url))?.title ?? null,
        wave: Number.isInteger(wave) && wave >= 1 ? wave : null,
        risk: r.risk,
        opened_at: r.completed_at ? new Date(String(r.completed_at)).toISOString() : null,
        review_status: r.review_status,
        ci: r.ci,
        blocked_reason: r.blocked,
      };
    });
  } catch (err) {
    console.error("[review-queue]", err);
    return null;
  }
}

// ---------- Done without you

export type LedgerGate = { gate: string; passed: boolean; detail: string; deferred: boolean };

export type LedgerRow = {
  at: string;
  project: string;
  action: string; // merge | conflict_resolution
  outcome: string;
  shadow: boolean;
  pr_number: number | null;
  pr_url: string | null;
  risk: string | null;
  gates: LedgerGate[];
  undo: string | null;
  error: string | null;
  /**
   * #801: when the PR sync recorded this PR merged (engineer_runs, the same
   * records Home's "PRs merged" counts), else null. A merge action whose PR
   * never merged is an attempt, not something done.
   */
  merged_at?: string | null;
};

/** Actions the crew took (or, in shadow, would have) on its own. */
const ACTION_OUTCOMES: Record<string, string[]> = {
  merge: ["merge", "would_merge"],
  conflict_resolution: ["resolve", "would_resolve"],
};

export function ledgerLine(r: LedgerRow): string {
  const pr = r.pr_number !== null ? `PR #${r.pr_number}` : "a PR";
  if (r.action === "conflict_resolution") {
    return r.shadow ? `Would have resolved the conflict on ${pr}` : `Resolved the conflict on ${pr}`;
  }
  if (r.shadow) return `Would have merged ${pr}`;
  // #801: "Merged" only when the PR sync recorded the merge; an attempt that
  // GitHub refused (or that is not confirmed yet) says so. A row read
  // without the merge record (merged_at undefined) keeps the old wording.
  if (r.merged_at === null) return `Tried to merge ${pr}; it is not merged`;
  return `Merged ${pr}`;
}

/**
 * #801: the PRs Home counts as merged, from the same records: one per PR
 * the sync recorded merged. "Done without you" lists the crew's own merges
 * among these; the "PRs merged" tile counts these since the last visit.
 */
export function lastMergedAt(mergedAt: readonly string[]): string | null {
  let best: number | null = null;
  for (const t of mergedAt) {
    const ms = new Date(t).getTime();
    if (Number.isFinite(ms) && (best === null || ms > best)) best = ms;
  }
  return best === null ? null : new Date(best).toISOString();
}

/** Done by the crew vs. recorded in shadow mode, which did nothing. */
export function splitLedger(rows: LedgerRow[]): { done: LedgerRow[]; shadow: LedgerRow[] } {
  return { done: rows.filter((r) => !r.shadow), shadow: rows.filter((r) => r.shadow) };
}

function gatesOf(raw: unknown): LedgerGate[] {
  if (!Array.isArray(raw)) return [];
  return raw
    .filter((g): g is Record<string, unknown> => !!g && typeof g === "object")
    .map((g) => ({
      gate: String(g.gate ?? ""),
      passed: g.passed === true,
      detail: String(g.detail ?? ""),
      deferred: g.deferred === true,
    }));
}

export async function loadLedger(db: Sql, tenantId: string, limit = 30): Promise<LedgerRow[] | null> {
  try {
    // #801: each merge row carries the PR sync's own merge record for its
    // PR (engineer_runs, the records the "PRs merged" tile counts), so the
    // list never says "Merged" for a PR that is still open.
    const rows = (await db`
      SELECT a.ts, a.project, a.payload, m.merged_at
      FROM activity_log a
      LEFT JOIN LATERAL (
        SELECT MIN(e.payload->>'merged_at') AS merged_at
        FROM engineer_runs e
        WHERE e.tenant_id = a.tenant_id AND e.pr_state = 'merged'
          AND e.pr_url = a.payload->>'pr_url'
      ) m ON true
      WHERE a.tenant_id = ${tenantId} AND a.event = 'autonomous_action'
        AND a.payload->>'action' IN ('merge', 'conflict_resolution')
      ORDER BY a.ts DESC
      LIMIT ${limit}
    `) as {
      ts: unknown;
      project: string;
      payload: Record<string, unknown> | null;
      merged_at?: unknown;
    }[];
    const out: LedgerRow[] = [];
    for (const r of rows) {
      const p = r.payload ?? {};
      const action = String(p.action ?? "");
      const outcome = String(p.outcome ?? "");
      // Only what was done (or would have been). "Left for the owner" is not
      // something the crew did without them.
      if (!(ACTION_OUTCOMES[action] ?? []).includes(outcome)) continue;
      out.push({
        at: new Date(String(r.ts)).toISOString(),
        project: r.project,
        action,
        outcome,
        shadow: p.shadow === true,
        pr_number: typeof p.pr_number === "number" ? p.pr_number : null,
        pr_url: typeof p.pr_url === "string" ? p.pr_url : null,
        risk: typeof p.risk === "string" ? p.risk : null,
        gates: gatesOf(p.gates),
        undo: typeof p.undo === "string" && p.undo ? p.undo : null,
        error: typeof p.error === "string" && p.error ? p.error : null,
        merged_at:
          action === "merge" && !(p.shadow === true)
            ? r.merged_at
              ? new Date(String(r.merged_at)).toISOString()
              : null
            : undefined,
      });
    }
    return out;
  } catch (err) {
    console.error("[ledger]", err);
    return null;
  }
}
