/**
 * Crew-lead records (crew-lead-loop task 1, design D1). The Python lead
 * sweep (`sprint_audit/lead.py`) writes one `sprint_lead` activity
 * record per sprint — commitment, status copied from the floor record,
 * structured decisions, owner touches, and the templated close
 * assessment. The web only reads and displays the latest snapshot
 * record — it never recomputes anything. Entries with
 * `section = "decision"` are single decisions emitted by the deciding
 * code paths; the snapshot absorbs them, so only snapshots render.
 */

export type LeadDecisionView = {
  kind: string;
  actor: string;
  object: Record<string, unknown>;
  source_records: string[];
};

export type SprintLeadView = {
  decision_id: string;
  sprint_number: number | null;
  commitment: { target: number; basis: string; approver: string | null } | null;
  crew_ready: number;
  merged: number;
  waiting_on_owner: number;
  target: number;
  basis: string;
  verdict: string;
  closed: boolean;
  decisions: LeadDecisionView[];
  owner_touches_total: number;
  owner_touches_per_pr: Record<string, number>;
  owner_touches_per_merged_pr: number | null;
  close_assessment: string | null;
  sprint_review: string | null;
  created_at: string;
};

type Db = (strings: TemplateStringsArray, ...values: unknown[]) => Promise<unknown>;

function asJson(v: unknown): Record<string, unknown> | null {
  if (typeof v === "string") {
    try {
      const parsed: unknown = JSON.parse(v);
      return parsed && typeof parsed === "object" ? (parsed as Record<string, unknown>) : null;
    } catch {
      return null;
    }
  }
  return v && typeof v === "object" ? (v as Record<string, unknown>) : null;
}

function count(v: unknown): number {
  const n = Number(v);
  return Number.isFinite(n) && n >= 0 ? Math.trunc(n) : 0;
}

function decisionView(raw: unknown): LeadDecisionView | null {
  const d = asJson(raw);
  if (!d || typeof d.kind !== "string" || typeof d.actor !== "string") return null;
  const obj = asJson(d.object);
  return {
    kind: d.kind,
    actor: d.actor,
    object: obj ?? {},
    source_records: Array.isArray(d.source_records) ? d.source_records.map(String) : [],
  };
}

/** A stored lead snapshot payload in the shape the UI shows; null for
 * anything malformed and for non-snapshot (decision) entries. */
export function toLeadView(r: Record<string, unknown>): SprintLeadView | null {
  const p = asJson(r.payload ?? r);
  if (!p) return null;
  if (p.section !== "snapshot") return null;
  if (typeof p.verdict !== "string" || !p.verdict) return null;
  const commitment = asJson(p.commitment);
  const touches = asJson(p.owner_touches);
  const perPrRaw = touches ? asJson(touches.per_pr) : null;
  const perPr: Record<string, number> = {};
  if (perPrRaw) {
    for (const [k, v] of Object.entries(perPrRaw)) perPr[k] = count(v);
  }
  const perMerged =
    touches && typeof touches.per_merged_pr === "number" && Number.isFinite(touches.per_merged_pr)
      ? touches.per_merged_pr
      : null;
  const at = r.ts instanceof Date ? r.ts.toISOString() : String(p.timestamp ?? r.ts ?? "");
  return {
    decision_id: String(p.decision_id ?? ""),
    sprint_number: p.sprint_number == null ? null : Number(p.sprint_number),
    commitment: commitment
      ? {
          target: count(commitment.target),
          basis: String(commitment.basis ?? ""),
          approver:
            typeof commitment.approver === "string" && commitment.approver
              ? commitment.approver
              : null,
        }
      : null,
    crew_ready: count(p.crew_ready),
    merged: count(p.merged),
    waiting_on_owner: count(p.waiting_on_owner),
    target: count(p.target),
    basis: String(p.basis ?? ""),
    verdict: String(p.verdict),
    closed: p.closed === true,
    decisions: Array.isArray(p.decisions)
      ? p.decisions.map(decisionView).filter((d): d is LeadDecisionView => d !== null)
      : [],
    owner_touches_total: touches ? count(touches.total) : 0,
    owner_touches_per_pr: perPr,
    owner_touches_per_merged_pr: perMerged,
    close_assessment:
      typeof p.close_assessment === "string" && p.close_assessment ? p.close_assessment : null,
    sprint_review: typeof p.sprint_review === "string" && p.sprint_review ? p.sprint_review : null,
    created_at: at,
  };
}

/** The project's latest lead snapshot, or null when no sprint has one yet. */
export async function latestSprintLead(
  db: Db,
  tenantId: string,
  project: string,
): Promise<SprintLeadView | null> {
  const rows = (await db`
    SELECT payload, ts FROM activity_log
    WHERE tenant_id = ${tenantId} AND project = ${project} AND event = 'sprint_lead'
    ORDER BY ts DESC
    LIMIT 50
  `) as Record<string, unknown>[];
  for (const row of rows) {
    const view = toLeadView(row);
    if (view) return view;
  }
  return null;
}

/** The commitment line: the floor the PO committed to, and who approved it. */
export function leadLine(lead: SprintLeadView): string {
  if (!lead.commitment) return "No plan approval recorded for this sprint yet.";
  const basis = lead.commitment.basis === "merged" ? "merged" : "crew-ready";
  const approver =
    lead.commitment.approver === "owner"
      ? "approved by the owner"
      : lead.commitment.approver === "within_policy"
        ? "approved within policy"
        : lead.commitment.approver
          ? `approved by ${lead.commitment.approver}`
          : "approver not recorded";
  return `Lead commitment: floor of ${lead.commitment.target} ${basis}, ${approver}.`;
}

/** One decision, compactly: its kind, its actor, and its object ids. */
export function decisionLine(d: LeadDecisionView): string {
  const obj = Object.entries(d.object)
    .map(([k, v]) => `${k}=${String(v)}`)
    .join(", ");
  return obj ? `${d.kind} (${d.actor}): ${obj}` : `${d.kind} (${d.actor})`;
}

/** Owner touches, as recorded: total asks across the sprint's merged PRs. */
export function ownerTouchesLine(lead: SprintLeadView): string {
  const per = lead.owner_touches_per_merged_pr;
  const perText = per == null ? "no merged PRs yet" : `${per} per merged PR`;
  return `Owner touches: ${lead.owner_touches_total} ask${lead.owner_touches_total === 1 ? "" : "s"} on merged PRs (${perText}).`;
}
