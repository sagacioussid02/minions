/**
 * Everything the crew is waiting on its owner for, in one place (#287,
 * part D): sprint approvals, escalations (what the crew could not resolve
 * itself), and the crew's questions. Presentation of rows that already
 * exist — pending decisions and open questions.
 */
import type { Question } from "./schemas";

type Sql = (strings: TemplateStringsArray, ...values: unknown[]) => Promise<unknown>;

export type ApprovalItem = {
  decision_id: string;
  project: string;
  summary: string;
  sprint_number: number | null;
  risk: string | null;
  created_at: string;
};

export async function listPendingApprovals(db: Sql, tenantId: string): Promise<ApprovalItem[]> {
  const rows = (await db`
    SELECT id::text AS decision_id, project,
           COALESCE(payload->>'summary', '(no summary)') AS summary,
           sprint_number, risk, created_at
    FROM decisions
    WHERE tenant_id = ${tenantId}::uuid AND status = 'pending'
      AND COALESCE(payload->>'summary', '') NOT LIKE '%[DRY RUN]%'
    ORDER BY created_at DESC
  `) as Array<Omit<ApprovalItem, "created_at"> & { created_at: Date | string }>;
  return rows.map((r) => ({
    ...r,
    created_at: r.created_at instanceof Date ? r.created_at.toISOString() : String(r.created_at),
  }));
}

/**
 * Approving means reading the plan, which lives on the Sprint board: link
 * straight to the proposal's project and sprint there.
 */
export function approvalHref(a: Pick<ApprovalItem, "project" | "sprint_number">): string {
  const sprint = a.sprint_number !== null ? `&sprint=${a.sprint_number}` : "";
  return `/hq/sprint?project=${encodeURIComponent(a.project)}${sprint}`;
}

/** Escalations first-class; everything else the crew asked is a question. */
export function splitQuestions(qs: Question[]): { escalations: Question[]; questions: Question[] } {
  return {
    escalations: qs.filter((q) => q.status === "escalated"),
    questions: qs.filter((q) => q.status !== "escalated"),
  };
}
