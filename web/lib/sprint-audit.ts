/**
 * Sprint audit verdicts (openspec sprint-audit task 5). One row per closed
 * sprint, written by the Python audit (`sprint_audit/close.py`); the web
 * only reads. The Sprint board and the project page read the same rows.
 */

export type AuditVerdict = "valid" | "thin" | "invalid";

export type SprintAuditView = {
  decision_id: string;
  sprint_number: number | null;
  verdict: AuditVerdict;
  reasons: { code: string; text: string; prs: number[] }[];
  closed_by: "all_tasks_ended" | "next_plan_approved";
  created_at: string;
};

type Db = (strings: TemplateStringsArray, ...values: unknown[]) => Promise<unknown>;

const VERDICTS = new Set<AuditVerdict>(["valid", "thin", "invalid"]);

function asJson(v: unknown): unknown {
  if (typeof v !== "string") return v;
  try {
    return JSON.parse(v);
  } catch {
    return null;
  }
}

/** A stored row in the shape the UI shows; null for anything malformed. */
export function toAuditView(r: Record<string, unknown>): SprintAuditView | null {
  const verdict = String(r.verdict ?? "") as AuditVerdict;
  if (!VERDICTS.has(verdict)) return null;
  const rawReasons = asJson(r.reasons);
  const reasons = Array.isArray(rawReasons)
    ? rawReasons
        .filter((x): x is Record<string, unknown> => !!x && typeof x === "object")
        .map((x) => ({
          code: String(x.code ?? ""),
          text: String(x.text ?? ""),
          prs: Array.isArray(x.prs) ? x.prs.map(Number).filter(Number.isFinite) : [],
        }))
        .filter((x) => x.text)
    : [];
  const at = r.created_at instanceof Date ? r.created_at.toISOString() : String(r.created_at ?? "");
  return {
    decision_id: String(r.decision_id ?? ""),
    sprint_number: r.sprint_number == null ? null : Number(r.sprint_number),
    verdict,
    reasons,
    closed_by: r.closed_by === "next_plan_approved" ? "next_plan_approved" : "all_tasks_ended",
    created_at: at,
  };
}

/** The latest verdict per sprint decision for the tenant (optionally one project). */
export async function loadSprintAudits(
  db: Db,
  tenantId: string,
  project?: string | null,
): Promise<Record<string, SprintAuditView>> {
  const rows = (await db`
    SELECT DISTINCT ON (decision_id)
      decision_id, sprint_number, verdict, reasons, closed_by, created_at
    FROM sprint_audits
    WHERE tenant_id = ${tenantId}
      AND (${project ?? null}::text IS NULL OR project = ${project ?? null})
    ORDER BY decision_id, created_at DESC
    LIMIT 500
  `) as Record<string, unknown>[];
  const out: Record<string, SprintAuditView> = {};
  for (const r of rows) {
    const v = toAuditView(r);
    if (v) out[v.decision_id] = v;
  }
  return out;
}

/** The project's most recent verdict, or null when no sprint has been audited. */
export async function lastSprintAudit(
  db: Db,
  tenantId: string,
  project: string,
): Promise<SprintAuditView | null> {
  const rows = (await db`
    SELECT decision_id, sprint_number, verdict, reasons, closed_by, created_at
    FROM sprint_audits
    WHERE tenant_id = ${tenantId} AND project = ${project}
    ORDER BY created_at DESC
    LIMIT 1
  `) as Record<string, unknown>[];
  return rows[0] ? toAuditView(rows[0]) : null;
}

export const VERDICT_LABEL: Record<AuditVerdict, string> = {
  valid: "Audit: valid",
  thin: "Audit: thin",
  invalid: "Audit: invalid",
};

/** One line for the verdict: which sprint, the verdict, why it closed. */
export function auditLine(a: SprintAuditView): string {
  const which = a.sprint_number != null ? `Sprint ${a.sprint_number}` : "The last sprint";
  const closed =
    a.closed_by === "next_plan_approved"
      ? "closed when the next plan was approved"
      : "closed when its tasks ended";
  return `${which} was judged ${a.verdict} (${closed}).`;
}
