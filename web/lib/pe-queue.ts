/**
 * The Principal Engineer's queue (leadership-kpis D3): design questions that
 * stay with the PE and off the owner's surfaces. The owner-facing queries
 * exclude them with the same rule; Python's is `questions.sweep.pe_held`.
 */

export type PeQuestion = {
  id: string;
  question: string;
  status: string;
  answer: string | null;
  pr_url: string | null;
};

type Sql = (strings: TemplateStringsArray, ...values: unknown[]) => Promise<unknown>;

/** Open ones first, then the latest answered or closed. */
export async function loadPeQueue(db: Sql, tenantId: string, project: string): Promise<PeQuestion[]> {
  return (await db`
    SELECT id::text AS id, status, payload->>'question' AS question,
           payload->>'answer' AS answer, payload->>'related_pr_url' AS pr_url
    FROM questions
    WHERE tenant_id = ${tenantId}::uuid AND project = ${project}
      AND payload->>'target_role' = 'principal_engineer'
      AND payload->>'escalated_at' IS NULL
      AND COALESCE(payload->>'authority', '') NOT IN ('cto', 'owner')
    ORDER BY (status IN ('open', 'asked')) DESC, created_at DESC
    LIMIT 10
  `) as PeQuestion[];
}

export function peStateWords(q: PeQuestion): string {
  if (q.status === "open" || q.status === "asked") return "Waiting on the Principal Engineer";
  if (q.status === "answered") return "Answered";
  return "Closed, the default stood";
}
