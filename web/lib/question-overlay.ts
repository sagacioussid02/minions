/**
 * The owner's waiting questions, for the overlay (question-overlays D3):
 * asked or escalated, not answered, nearest deadline first, each with what
 * it holds up. `blocksOf` mirrors `questions.ask.blocks_of` in Python.
 */

export type WaitingQuestion = {
  id: string;
  project: string;
  status: string;
  question: string;
  why: string | null;
  default_answer: string | null;
  decide_at: string | null;
  created_at: string;
  authority: string | null;
  direction_id: string | null;
  blocks: string;
  /** merge_pr for a merge request waiting on the owner; counted apart (#789). */
  kind?: string | null;
  /** Its place in the one waiting priority (lib/questions-waiting). */
  cursor?: string;
};

type Payload = Record<string, unknown>;

function str(p: Payload, k: string): string | null {
  const v = p[k];
  return typeof v === "string" && v.length > 0 ? v : v === null || v === undefined ? null : String(v);
}

export function blocksOf(p: Payload): string {
  const stored = str(p, "blocks");
  if (stored) return stored;
  if (p.kind === "sprint_goal" && p.goal_sprint !== null && p.goal_sprint !== undefined) {
    return `sprint_goal:${p.goal_sprint}`;
  }
  const direction = str(p, "direction_id");
  if (direction) return `direction:${direction}`;
  const pr = str(p, "related_pr_url");
  if (pr) return `pr:${pr}`;
  const decision = str(p, "related_decision_id");
  if (decision) return `decision:${decision}`;
  return "nothing";
}

/** "What waits", in words. */
export function blocksWords(blocks: string): string {
  if (blocks.startsWith("pr:")) {
    const n = /\/pull\/(\d+)/.exec(blocks)?.[1];
    return n ? `Pull request #${n} does not merge until this is settled.` : "One pull request waits.";
  }
  if (blocks.startsWith("decision:")) return "One sprint plan's blocked work waits.";
  if (blocks.startsWith("sprint_goal:")) return `The goal for sprint ${blocks.slice(12)} waits; planning goes on.`;
  if (blocks.startsWith("direction:")) return "The project direction waits; sprints go on.";
  return "Nothing waits: the crew carries on.";
}

export function toWaiting(row: {
  id: string;
  project: string;
  status: string;
  payload: Payload;
  cursor?: string;
}): WaitingQuestion {
  const p = row.payload ?? {};
  return {
    id: row.id,
    project: row.project,
    status: row.status,
    question: str(p, "question") ?? "",
    why: str(p, "why"),
    default_answer: str(p, "default_answer"),
    decide_at: str(p, "decide_at"),
    created_at: str(p, "created_at") ?? "",
    authority: str(p, "authority"),
    direction_id: str(p, "direction_id"),
    blocks: blocksOf(p),
    kind: str(p, "kind"),
    ...(row.cursor ? { cursor: row.cursor } : {}),
  };
}

/**
 * Nearest deadline first; no deadline last; then oldest first, then id: the
 * one waiting priority. Rows from the server carry its cursor and are
 * ordered exactly as the SQL orders them (#804, Dot); rows without one fall
 * back to their fields.
 */
export function orderWaiting(qs: WaitingQuestion[]): WaitingQuestion[] {
  if (qs.every((q) => q.cursor)) return [...qs].sort((a, b) => byPriority(a as { cursor: string }, b as { cursor: string }));
  const t = (s: string | null) => (s ? Date.parse(s) : Number.POSITIVE_INFINITY);
  return [...qs].sort(
    (a, b) => t(a.decide_at) - t(b.decide_at) || a.created_at.localeCompare(b.created_at) || a.id.localeCompare(b.id),
  );
}

/**
 * A merge prompt: a merge request waiting on the owner, not a question
 * (#789). A pending prompt alone doesn't prove its PR is still ready.
 */
export function isMergePrompt(q: Pick<WaitingQuestion, "kind">): boolean {
  return q.kind === "merge_pr";
}

/**
 * The overlay's "1 of N" (#789): N is the same count Home shows, questions
 * apart from merge requests, from the server's count, not the rows the
 * overlay happens to hold or the ones put away this session.
 */
export function positionWords(
  q: Pick<WaitingQuestion, "kind">,
  counts: { total: number; mergeRequests?: number } | null,
): string | null {
  if (!counts) return null;
  const n = isMergePrompt(q) ? (counts.mergeRequests ?? 0) : counts.total;
  if (n <= 1) return null;
  return isMergePrompt(q) ? `1 of ${n} merge requests` : `1 of ${n} questions`;
}

/** Questions not put away this session. */
export function visible(qs: WaitingQuestion[], hidden: string[]): WaitingQuestion[] {
  const h = new Set(hidden);
  return qs.filter((q) => !h.has(q.id));
}

import { byPriority, type QuestionsWaiting, waitingSnapshot } from "./questions-waiting";

type Sql = (strings: TemplateStringsArray, ...values: unknown[]) => Promise<unknown>;

/** What the overlay loads: rows, counts and where each kind continues, from one snapshot. */
export type WaitingLoad = {
  questions: WaitingQuestion[];
  counts: QuestionsWaiting;
  remaining: { questions: number; merges: number };
  next: { questions: string | null; merges: string | null };
};

export async function loadWaiting(
  db: Sql,
  tenantId: string,
  after: { questions?: string | null; merges?: string | null } = {},
): Promise<WaitingLoad> {
  // #789 / #804: the counts and both kinds' pages are one statement, so
  // they can't disagree (lib/questions-waiting).
  const snap = await waitingSnapshot(db, tenantId, {
    afterQuestion: after.questions ?? null,
    afterMerge: after.merges ?? null,
  });
  const rows = [...snap.questions.rows, ...snap.merges.rows].map((r) =>
    toWaiting({ ...r, payload: (typeof r.payload === "string" ? JSON.parse(r.payload) : r.payload) as Payload }),
  );
  return {
    questions: orderWaiting(rows),
    counts: snap.counts,
    remaining: { questions: snap.questions.remaining, merges: snap.merges.remaining },
    next: { questions: snap.questions.next, merges: snap.merges.next },
  };
}
