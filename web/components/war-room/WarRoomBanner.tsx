import { describeCounts, timeLeft, type WarRoom, type WarRoomCounts } from "@/lib/war-room";
import { EndWarRoomButton } from "./EndWarRoomButton";

/**
 * The war room banner (#178): on every console page while a war room is
 * live, so the owner always sees what the crew is focused on and can end it.
 */
export function WarRoomBanner({
  room,
  counts = null,
  now = new Date(),
}: {
  room: WarRoom | null;
  counts?: WarRoomCounts | null;
  now?: Date;
}) {
  if (!room) return null;
  const work = describeCounts(counts);
  return (
    <div
      role="status"
      aria-label="War room"
      className="flex flex-wrap items-center gap-x-3 gap-y-1 border-b border-[var(--warn,#f59e0b)]/40 bg-[var(--warn,#f59e0b)]/10 px-5 py-2 text-sm"
    >
      <span className="font-mono text-xs font-semibold uppercase tracking-wider text-[var(--warn,#f59e0b)]">
        War room
      </span>
      <span className="text-[var(--text-primary)]">{room.outcome}</span>
      <span className="text-xs text-[var(--text-muted)]">
        {room.project} · {timeLeft(room.ends_at, now)}
        {work && ` · ${work}`}
      </span>
      <span className="flex-1" />
      <EndWarRoomButton />
    </div>
  );
}
