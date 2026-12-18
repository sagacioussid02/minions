import Link from "next/link";
import { nothingRunningLine, nowLine, orderLive, type NowLine, type RunRow } from "@/lib/run-view";

const TONE: Record<NowLine["tone"], string> = {
  stalled: "text-[var(--red)]",
  running: "text-[var(--green)]",
  waiting: "text-[var(--amber)]",
  queued: "text-[var(--text-muted)]",
};

/**
 * What the crew is doing on this project now (run-records D6): running and
 * waiting runs, what each waits on and since when. No ETAs.
 */
export function NowStrip({
  live,
  lastFinishedAt,
  now,
}: {
  live: RunRow[] | null;
  lastFinishedAt: string | null;
  now: number;
}) {
  return (
    <section
      aria-label="Now"
      className="flex flex-col gap-2 rounded-xl border border-[var(--line)] bg-[var(--bg-surface)]/60 p-4"
    >
      <h2 className="text-xs uppercase tracking-wider text-[var(--text-muted)]">Now</h2>
      {live === null ? (
        <p className="text-sm text-[var(--text-muted)]">What the crew is doing could not be read right now.</p>
      ) : live.length === 0 ? (
        <p className="text-sm text-[var(--text-muted)]">{nothingRunningLine(lastFinishedAt, now)}</p>
      ) : (
        <ul className="flex flex-col gap-2">
          {orderLive(live, now).map((run) => {
            const line = nowLine(run, now);
            return (
              <li key={run.id} className="text-sm">
                <Link href={`/hq/runs/${run.id}`} className="text-[var(--text-primary)] hover:text-[var(--accent)]">
                  {run.title}
                </Link>
                {run.actor && <span className="text-[var(--text-muted)]"> · {run.actor}</span>}
                <p className={`text-xs ${TONE[line.tone]}`}>{line.text}</p>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
