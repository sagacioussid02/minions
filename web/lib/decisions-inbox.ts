/**
 * Everything the crew is waiting on its owner for, in one place (#287,
 * part D): sprint approvals, escalations (what the crew could not resolve
 * itself), and the crew's questions. Presentation of rows that already
 * exist — pending decisions and open questions.
 */
import {
  StructuredSprintPlanSchema,
  type Question,
  type StructuredSprintPlan,
} from "./schemas";

type Sql = (strings: TemplateStringsArray, ...values: unknown[]) => Promise<unknown>;

/** One plan item of a pending proposal, with the planner's provenance stamp. */
export type ApprovalPlanItem = {
  title: string;
  /** "instruction" | "crew" when the planner stamped it (#347 Phase 2); null = unstamped. */
  origin: "instruction" | "crew" | null;
};

export type ApprovalItem = {
  decision_id: string;
  project: string;
  summary: string;
  sprint_number: number | null;
  risk: string | null;
  created_at: string;
  /** The decision's type; a dossier ask is answered on its own page. */
  type?: string | null;
  /** Top-level items of the proposal's structured plan, in section order. */
  plan_items: ApprovalPlanItem[];
};

const PLAN_SECTIONS = ["features", "bugs", "tech_debt", "ops", "docs"] as const;

/**
 * Flatten a structured plan to its top-level items with their origin
 * stamps. Unparseable / absent plans yield no items — the caller renders
 * the summary alone, exactly as before the stamp existed.
 */
export function planItemsOf(raw: unknown): ApprovalPlanItem[] {
  if (!raw) return [];
  let value: unknown = raw;
  if (typeof raw === "string") {
    try {
      value = JSON.parse(raw);
    } catch {
      return [];
    }
  }
  const parsed = StructuredSprintPlanSchema.safeParse(value);
  if (!parsed.success) return [];
  const plan: StructuredSprintPlan = parsed.data;
  const out: ApprovalPlanItem[] = [];
  for (const section of PLAN_SECTIONS) {
    for (const item of plan[section]) {
      out.push({ title: item.title, origin: item.origin });
    }
  }
  return out;
}

/**
 * How long an undecided proposal has waited, for its card (#389): nothing
 * under an hour, hours up to two days, then days. A parked loop should be loud.
 */
export function waitingLabel(createdIso: string, nowMs: number): string | null {
  const ms = nowMs - new Date(createdIso).getTime();
  if (!Number.isFinite(ms) || ms < 60 * 60 * 1000) return null;
  const hours = Math.floor(ms / (60 * 60 * 1000));
  return hours < 48 ? `waiting ${hours}h` : `waiting ${Math.floor(hours / 24)}d`;
}

export async function listPendingApprovals(db: Sql, tenantId: string): Promise<ApprovalItem[]> {
  const rows = (await db`
    SELECT id::text AS decision_id, project,
           COALESCE(payload->>'summary', '(no summary)') AS summary,
           sprint_number, risk, created_at, type,
           COALESCE(structured_plan, payload->'structured_plan') AS structured_plan
    FROM decisions
    WHERE tenant_id = ${tenantId}::uuid AND status = 'pending'
      AND COALESCE(payload->>'summary', '') NOT LIKE '%[DRY RUN]%'
    ORDER BY created_at DESC
  `) as Array<
    Omit<ApprovalItem, "created_at" | "plan_items"> & {
      created_at: Date | string;
      structured_plan: unknown;
    }
  >;
  return rows.map((r) => ({
    decision_id: r.decision_id,
    project: r.project,
    summary: r.summary,
    sprint_number: r.sprint_number,
    risk: r.risk,
    type: r.type ?? null,
    created_at: r.created_at instanceof Date ? r.created_at.toISOString() : String(r.created_at),
    plan_items: planItemsOf(r.structured_plan),
  }));
}

/**
 * Approving means reading the plan, which lives on the Sprint board: link
 * straight to the proposal's project and sprint there.
 */
export function approvalHref(
  a: Pick<ApprovalItem, "project" | "sprint_number"> & Partial<Pick<ApprovalItem, "type" | "decision_id">>,
): string {
  if (a.type === "dossier_merge" && a.decision_id) return `/hq/decisions/${a.decision_id}`;
  const sprint = a.sprint_number !== null ? `&sprint=${a.sprint_number}` : "";
  return `/hq/sprint?project=${encodeURIComponent(a.project)}${sprint}`;
}

/**
 * Question statuses that count as "waiting on the owner" — THE canonical
 * set. loadNeedsYou's SQL counts exactly these, Home's digest filters the
 * /api/questions list by them (waitingQuestionTotal in lively-home.ts,
 * re-exported from here), and splitQuestions below splits by them. The
 * /api/questions list itself also carries recently settled rows (dropped /
 * decided — answering one reopens it, #287), so any surface that counts or
 * lists "waiting" questions MUST split by this set; counting the raw list
 * was the Home-vs-Decisions count mismatch (6 vs 8) behind the "no single
 * source of truth" reports. scripts/questions-waiting-consistency-test.cjs
 * pins every reader to this set.
 */
export const WAITING_QUESTION_STATUSES: ReadonlySet<string> = new Set([
  "open",
  "escalated",
  "asked",
]);

export function isWaitingQuestion(q: Pick<Question, "status">): boolean {
  return WAITING_QUESTION_STATUSES.has(q.status);
}

/**
 * Escalations first-class; other waiting questions next; settled rows
 * (decided / dropped / answered) apart — still listed, because answering
 * one reopens it, but never counted or headed as waiting.
 */
export function splitQuestions(qs: Question[]): {
  escalations: Question[];
  questions: Question[];
  merges: Question[];
  settled: Question[];
} {
  // #789: a merge prompt waits on the owner but is a PR ready to merge, not
  // a question, so it is listed and counted apart, as Home counts it.
  const merge = (q: Question) => q.kind === "merge_pr";
  return {
    escalations: qs.filter((q) => q.status === "escalated" && !merge(q)),
    questions: qs.filter((q) => q.status !== "escalated" && isWaitingQuestion(q) && !merge(q)),
    merges: qs.filter((q) => isWaitingQuestion(q) && merge(q)),
    settled: qs.filter((q) => !isWaitingQuestion(q)),
  };
}
