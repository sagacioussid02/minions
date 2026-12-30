/**
 * The one definition of "waiting on you" for the crew's questions (#789).
 *
 * Home's "Questions for you" line, the "Needs you" tile, the question
 * overlay's "1 of N" and the Decisions page all count from here. A question
 * waits on the owner when it is open, asked or escalated, has no answer yet,
 * and isn't a Principal Engineer design question the crew settles itself (one
 * the PE escalated, or that the CTO or owner holds, does wait). A merge
 * prompt (kind merge_pr) waits too, but it is a PR ready for the owner to
 * merge, not a question, so every surface counts it apart. Both functions
 * below use exactly the same WHERE, so the count and the rows can't drift; a
 * native test runs both against Postgres.
 *
 * Imports nothing but types, so a native test can load it on its own
 * (web/scripts/hq-sql-dump.cjs).
 */

export type QuestionsWaiting = {
  total: number;
  /** When the PO decides the next one, unless the owner answers (ISO). */
  nextDecide: string | null;
  /** High-risk ones only the owner can decide, and when the next is dropped. */
  highRisk: number;
  nextDrop: string | null;
  /**
   * Crew-approved, green PRs waiting for the owner to merge (beta design
   * section 3): merge_pr questions, counted apart from the questions above.
   */
  readyToMerge?: number;
};

export const NO_QUESTIONS: QuestionsWaiting = {
  total: 0,
  nextDecide: null,
  highRisk: 0,
  nextDrop: null,
  readyToMerge: 0,
};

/** A waiting row as the overlay reads it. */
export type WaitingRow = {
  id: string;
  project: string;
  status: string;
  created_at: string | Date;
  payload: Record<string, unknown> | string;
};

type Sql = (strings: TemplateStringsArray, ...values: unknown[]) => Promise<unknown>;

/** The most rows a surface lists; the counts are never capped. */
export const WAITING_ROW_LIMIT = 200;

/** Every waiting question and merge prompt's counts, from one statement. */
export async function waitingQuestionCounts(db: Sql, tenantId: string): Promise<QuestionsWaiting> {
  const rows = (await db`
    SELECT count(*) FILTER (WHERE COALESCE(payload->>'kind', '') <> 'merge_pr')::int AS total,
           min((payload->>'decide_at')::timestamptz)
             FILTER (WHERE COALESCE(payload->>'authority', 'po') <> 'owner'
               AND COALESCE(payload->>'kind', '') <> 'merge_pr') AS next_decide,
           count(*) FILTER (WHERE payload->>'authority' = 'owner'
             AND COALESCE(payload->>'kind', '') <> 'merge_pr')::int AS high_risk,
           min((payload->>'decide_at')::timestamptz)
             FILTER (WHERE payload->>'authority' = 'owner'
               AND COALESCE(payload->>'kind', '') <> 'merge_pr') AS next_drop,
           count(*) FILTER (WHERE payload->>'kind' = 'merge_pr')::int AS ready_to_merge
    FROM questions
    WHERE tenant_id = ${tenantId}::uuid
      AND status IN ('open', 'escalated', 'asked')
      AND payload->>'answer' IS NULL
      AND NOT (COALESCE(payload->>'target_role', '') = 'principal_engineer'
        AND payload->>'escalated_at' IS NULL
        AND COALESCE(payload->>'authority', '') NOT IN ('cto', 'owner'))
  `) as Array<{
    total: number;
    next_decide: Date | string | null;
    high_risk: number;
    next_drop: Date | string | null;
    ready_to_merge: number;
  }>;
  const r = rows[0];
  if (!r) return NO_QUESTIONS;
  const iso = (v: Date | string | null) => (v == null ? null : new Date(v).toISOString());
  return {
    total: Number(r.total),
    nextDecide: iso(r.next_decide),
    highRisk: Number(r.high_risk),
    nextDrop: iso(r.next_drop),
    readyToMerge: Number(r.ready_to_merge ?? 0),
  };
}

/** The waiting rows themselves (questions and merge prompts), oldest first. */
export async function waitingQuestionRows(db: Sql, tenantId: string): Promise<WaitingRow[]> {
  return (await db`
    SELECT id::text AS id, project, status, created_at, payload FROM questions
    WHERE tenant_id = ${tenantId}::uuid
      AND status IN ('open', 'escalated', 'asked')
      AND payload->>'answer' IS NULL
      AND NOT (COALESCE(payload->>'target_role', '') = 'principal_engineer'
        AND payload->>'escalated_at' IS NULL
        AND COALESCE(payload->>'authority', '') NOT IN ('cto', 'owner'))
    ORDER BY created_at, id
    LIMIT ${WAITING_ROW_LIMIT}
  `) as WaitingRow[];
}

/** "33 questions" / "6 PRs ready for you to merge", the same words everywhere. */
export function countWords(q: Pick<QuestionsWaiting, "total" | "readyToMerge">): string | null {
  const parts: string[] = [];
  const ready = q.readyToMerge ?? 0;
  if (q.total > 0) parts.push(`${q.total} question${q.total === 1 ? "" : "s"} waiting on you`);
  if (ready > 0) parts.push(`${ready} PR${ready === 1 ? "" : "s"} ready for you to merge`);
  return parts.length ? parts.join(" · ") : null;
}
