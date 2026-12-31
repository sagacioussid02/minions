import type { WarRoomPriority } from "@/lib/war-room";

const STYLE: Record<WarRoomPriority, string> = {
  p0: "bg-red-100 text-red-800",
  p1: "bg-orange-100 text-orange-800",
  p2: "bg-slate-100 text-slate-600",
};

const TITLE: Record<WarRoomPriority, string> = {
  p0: "War room P0: delivers the declared outcome",
  p1: "War room P1: unblocks a P0 item",
  p2: "War room P2: not on the outcome's path",
};

/** The P0/P1/P2 war-room label on a sprint card (#178 D2). */
export function WarRoomChip({ priority }: { priority: WarRoomPriority | null | undefined }) {
  if (!priority) return null;
  return (
    <span
      title={TITLE[priority]}
      className={`rounded px-1 font-mono text-[9px] font-semibold uppercase ${STYLE[priority]}`}
    >
      {priority}
    </span>
  );
}
