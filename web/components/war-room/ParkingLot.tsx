import { parkedStatusLabel, type ParkingLot as ParkingLotData } from "@/lib/war-room";
import { LocalTime } from "@/components/time/LocalTime";

/**
 * The parking lot (#178 D6): the P2 work that waited while the war room was
 * live, shown on the Crew page after it ends. It runs now, in the normal
 * cadence; this list is so the owner sees what was set aside.
 */
export function ParkingLot({ lot }: { lot: ParkingLotData }) {
  return (
    <section aria-label="Parking lot" data-parking-lot className="rounded-lg border border-[var(--line)] p-4">
      <h2 className="text-sm font-semibold text-[var(--text-primary)]">Parking lot</h2>
      <p className="mt-0.5 text-xs text-[var(--text-muted)]">
        Set aside during the war room on {lot.project} (“{lot.outcome}”, ended{" "}
        <LocalTime iso={lot.ended_at} variant="date" />
        ). These run now in the normal cadence.
      </p>
      <ul className="mt-3 flex flex-col gap-1.5">
        {lot.items.map((item) => (
          <li key={item.id} className="flex items-baseline justify-between gap-3 text-sm">
            <span className="text-[var(--text-primary)]">{item.title}</span>
            <span className="shrink-0 text-xs text-[var(--text-muted)]">
              {item.pr_url ? (
                <a href={item.pr_url} className="hover:text-[var(--accent)]" target="_blank" rel="noreferrer">
                  {parkedStatusLabel(item.status)}
                </a>
              ) : (
                parkedStatusLabel(item.status)
              )}
            </span>
          </li>
        ))}
      </ul>
    </section>
  );
}
