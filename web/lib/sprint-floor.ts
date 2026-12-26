/**
 * Delivery floor records (delivery-floor-owner-feedback D2). The Python
 * floor sweep (`sprint_audit/floor.py`) writes one `sprint_floor` activity
 * record per sprint and verdict; the web only reads and displays the
 * latest one — it never recomputes the counts.
 */

export type FloorVerdict = "met" | "below_floor" | "waived";
export type FloorBasis = "crew_ready" | "merged";

export type SprintFloorView = {
  decision_id: string;
  sprint_number: number | null;
  crew_ready: number;
  merged: number;
  waiting_on_owner: number;
  target: number;
  basis: FloorBasis;
  verdict: FloorVerdict;
  closed: boolean;
  waiver_reason: string | null;
  created_at: string;
};

type Db = (strings: TemplateStringsArray, ...values: unknown[]) => Promise<unknown>;

const VERDICTS = new Set<FloorVerdict>(["met", "below_floor", "waived"]);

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

/** A stored activity payload in the shape the UI shows; null for anything malformed. */
export function toFloorView(r: Record<string, unknown>): SprintFloorView | null {
  const p = asJson(r.payload ?? r);
  if (!p) return null;
  const verdict = String(p.verdict ?? "") as FloorVerdict;
  if (!VERDICTS.has(verdict)) return null;
  const at = r.ts instanceof Date ? r.ts.toISOString() : String(p.timestamp ?? r.ts ?? "");
  return {
    decision_id: String(p.decision_id ?? ""),
    sprint_number: p.sprint_number == null ? null : Number(p.sprint_number),
    crew_ready: count(p.crew_ready),
    merged: count(p.merged),
    waiting_on_owner: count(p.waiting_on_owner),
    target: count(p.target),
    basis: p.basis === "merged" ? "merged" : "crew_ready",
    verdict,
    closed: p.closed === true,
    waiver_reason: typeof p.waiver_reason === "string" && p.waiver_reason ? p.waiver_reason : null,
    created_at: at,
  };
}

/** The project's latest floor record, or null when no sprint has one yet. */
export async function latestSprintFloor(
  db: Db,
  tenantId: string,
  project: string,
): Promise<SprintFloorView | null> {
  // One sweep stamps every record it writes with the same ts, so a closing
  // sprint and a new in-window sprint can tie on ts — the higher sprint
  // number wins the tie (a missing sprint_number never beats a present one).
  const rows = (await db`
    SELECT payload, ts FROM activity_log
    WHERE tenant_id = ${tenantId} AND project = ${project} AND event = 'sprint_floor'
    ORDER BY ts DESC, (payload->>'sprint_number')::int DESC NULLS LAST
    LIMIT 1
  `) as Record<string, unknown>[];
  return rows[0] ? toFloorView(rows[0]) : null;
}

/** The floor line: counts as recorded, the target and basis, nothing recomputed. */
export function floorLine(f: SprintFloorView): string {
  const which = f.sprint_number != null ? `Sprint ${f.sprint_number}` : "The current sprint";
  const basis = f.basis === "merged" ? "merged" : "crew-ready";
  return (
    `${which}: ${f.crew_ready} ready · ${f.merged} merged · ${f.waiting_on_owner} waiting on you ` +
    `(floor: ${f.target} ${basis})`
  );
}

export const FLOOR_VERDICT_LABEL: Record<FloorVerdict, string> = {
  met: "Floor met",
  below_floor: "BELOW FLOOR",
  waived: "Floor waived",
};
