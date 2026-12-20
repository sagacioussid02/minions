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

export function toWaiting(row: { id: string; project: string; status: string; payload: Payload }): WaitingQuestion {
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
  };
}

/** Nearest deadline first; no deadline last; then oldest first. */
export function orderWaiting(qs: WaitingQuestion[]): WaitingQuestion[] {
  const t = (s: string | null) => (s ? Date.parse(s) : Number.POSITIVE_INFINITY);
  return [...qs].sort((a, b) => t(a.decide_at) - t(b.decide_at) || a.created_at.localeCompare(b.created_at));
}

/** Questions not put away this session. */
export function visible(qs: WaitingQuestion[], hidden: string[]): WaitingQuestion[] {
  const h = new Set(hidden);
  return qs.filter((q) => !h.has(q.id));
}

type Sql = (strings: TemplateStringsArray, ...values: unknown[]) => Promise<unknown>;

export async function loadWaiting(db: Sql, tenantId: string): Promise<WaitingQuestion[]> {
  const rows = (await db`
    SELECT id::text AS id, project, status, payload FROM questions
    WHERE tenant_id = ${tenantId}::uuid AND status IN ('asked', 'escalated')
      AND payload->>'answer' IS NULL
      AND NOT (COALESCE(payload->>'target_role', '') = 'principal_engineer'
        AND payload->>'escalated_at' IS NULL
        AND COALESCE(payload->>'authority', '') NOT IN ('cto', 'owner'))
    ORDER BY created_at
    LIMIT 50
  `) as Array<{ id: string; project: string; status: string; payload: Payload | string }>;
  return orderWaiting(
    rows.map((r) => toWaiting({ ...r, payload: typeof r.payload === "string" ? JSON.parse(r.payload) : r.payload })),
  );
}
