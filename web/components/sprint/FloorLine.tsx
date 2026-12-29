import { FLOOR_VERDICT_LABEL, floorLine, type SprintFloorView } from "@/lib/sprint-floor";

const TONE: Record<SprintFloorView["verdict"], string> = {
  met: "border-[var(--green)]/50 text-[var(--green)]",
  below_floor: "border-[var(--red)]/50 text-[var(--red)]",
  waived: "border-[var(--amber)]/50 text-[var(--amber)]",
};

/**
 * The current sprint's delivery floor, displayed from the latest
 * `sprint_floor` record the Python sweep wrote (delivery-floor D2).
 * Display only: the counts are the record's, never recomputed here.
 */
export function FloorLine({ floor }: { floor: SprintFloorView }) {
  return (
    <div className="mt-1 flex flex-col gap-1 text-[11px]">
      <span className="flex flex-wrap items-center gap-2">
        <span
          className={`inline-flex rounded-full border px-2 py-0.5 font-medium ${TONE[floor.verdict]}`}
        >
          {FLOOR_VERDICT_LABEL[floor.verdict]}
        </span>
        <span className="text-[var(--text-muted)]">{floorLine(floor)}</span>
      </span>
      {floor.verdict === "waived" && floor.waiver_reason && (
        <span className="text-[var(--text-muted)]">Waived by the owner: {floor.waiver_reason}</span>
      )}
    </div>
  );
}
