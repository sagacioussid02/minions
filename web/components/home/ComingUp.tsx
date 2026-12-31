"use client";

import { useEffect, useState } from "react";
import { describeTime } from "@/lib/cron-schedule";
import { capItems, type UpcomingItem, type UpcomingResult } from "@/lib/upcoming";

/** Rows on the Home card; the rest are counted, not hidden. */
export const CARD_ROWS = 8;

/** "04:12:09", or "1d 04:12:09" past a day — the countdown's one format. */
export function formatCountdown(ms: number): string {
  const total = Math.max(0, Math.floor(ms / 1000));
  const pad = (n: number) => String(n).padStart(2, "0");
  const days = Math.floor(total / 86400);
  const clock = `${pad(Math.floor((total % 86400) / 3600))}:${pad(Math.floor((total % 3600) / 60))}:${pad(total % 60)}`;
  return days > 0 ? `${days}d ${clock}` : clock;
}

/**
 * The next timed ritual or deadline in the complete schedule, or null. Site
 * checks tick every few minutes and would pin the countdown near zero, so
 * they never drive it — the rows below still show them.
 */
export function nextPass(items: UpcomingItem[], now: Date): UpcomingItem | null {
  let best: UpcomingItem | null = null;
  for (const item of items) {
    if (!item.at || (item.kind !== "ritual" && item.kind !== "deadline")) continue;
    if (new Date(item.at).getTime() <= now.getTime()) continue;
    if (!best || item.at < (best.at as string)) best = item;
  }
  return best;
}

/**
 * Countdown to the next scheduled ritual or deadline,
 * ticking once a second. The first paint uses the server's `now` so SSR and
 * hydration agree; the interval takes over from there.
 */
function NextCountdown({ item, now }: { item: UpcomingItem; now: Date }) {
  const target = new Date(item.at as string).getTime();
  const [nowMs, setNowMs] = useState(() => now.getTime());
  useEffect(() => {
    const id = setInterval(() => setNowMs(Date.now()), 1000);
    return () => clearInterval(id);
  }, []);
  return (
    <div data-next-countdown className="mt-3 rounded-xl bg-[var(--surface-1)] px-4 py-3">
      <div className="flex items-center gap-2">
        <span className="live-dot inline-block h-2 w-2 rounded-full bg-[var(--accent)]" aria-hidden />
        <span className="chrome-sans text-[10px] font-semibold uppercase tracking-wider text-[var(--text-muted)]">
          {item.kind === "deadline" ? "Next deadline" : "Next scheduled event"}
        </span>
      </div>
      <div className="mt-1 font-mono text-[30px] font-bold leading-none text-[var(--text-primary)]">
        {formatCountdown(target - nowMs)}
      </div>
      <p className="mt-1.5 text-xs text-[var(--text-muted)]">
        until {item.title}
        {item.project ? ` · ${item.project}` : ""}
      </p>
    </div>
  );
}

/** The one time line an item shows. Overdue and waiting items carry theirs in the title and source. */
export function whenLine(item: UpcomingItem, now: Date): string {
  if (item.kind === "waiting") return item.source;
  if (item.kind === "overdue" || !item.at) return "";
  const at = new Date(item.at);
  if (item.kind === "check" && item.every) return `${item.every}, next ${describeTime(at, now)}`;
  return describeTime(at, now);
}

export function Row({ item, now }: { item: UpcomingItem; now: Date }) {
  const when = whenLine(item, now);
  const tone =
    item.kind === "overdue"
      ? "border-[var(--red)]/40"
      : item.who === "owner"
        ? "border-[var(--amber)]/40"
        : "border-[var(--line)]";
  const inner = (
    <>
      <div className="flex items-start gap-2">
        <span
          className={`chrome-sans mt-0.5 shrink-0 rounded px-1.5 py-0.5 text-[9px] font-medium uppercase tracking-wider ${
            item.kind === "overdue"
              ? "bg-[var(--red-bg)] text-[var(--red)]"
              : item.who === "owner"
                ? "bg-[var(--amber-bg)] text-[var(--amber)]"
                : "bg-[var(--surface-1)] text-[var(--text-muted)]"
          }`}
        >
          {item.kind === "overdue" ? "Late" : item.who === "owner" ? "You" : "Crew"}
        </span>
        <div className="min-w-0">
          <div className="text-sm leading-snug text-[var(--text-primary)]">{item.title}</div>
          {when && <div className="text-xs text-[var(--text-muted)]">{when}</div>}
          {item.next && <div className="text-xs text-[var(--text-muted)]">Then: {item.next}</div>}
          {item.project && <div className="text-[10px] text-[var(--text-muted)]">{item.project}</div>}
        </div>
      </div>
    </>
  );
  return (
    <li data-upcoming-kind={item.kind} data-upcoming-who={item.who} title={`From ${item.source}`}>
      {item.href ? (
        <a
          href={item.href}
          className={`block rounded-lg border ${tone} px-3 py-2 hover:bg-[var(--bg-hover)]`}
        >
          {inner}
        </a>
      ) : (
        <div className={`rounded-lg border ${tone} px-3 py-2`}>{inner}</div>
      )}
    </li>
  );
}

/**
 * Coming up (openspec coming-up, task 2): what the crew does next and what
 * waits on you, from records and schedules only. The Activity feed is the past;
 * this is the future. A failed read says so instead of showing an empty list.
 */
export function ComingUp({
  result,
  now,
  days = 7,
}: {
  result: UpcomingResult | null;
  now: Date;
  days?: number;
}) {
  const shown = result ? capItems(result, CARD_ROWS) : null;
  const next = result ? nextPass(result.items, now) : null;
  return (
    <section
      id="coming-up"
      aria-label="Coming up"
      className="rounded-2xl border border-[var(--line)] bg-[var(--bg-surface)] p-5 shadow-[var(--shadow)]"
    >
      <div className="flex items-baseline justify-between gap-2">
        <div>
          <p className="eyebrow">Schedule</p>
          <h2 className="mt-0.5 text-base font-semibold tracking-tight text-[var(--text-primary)]">Coming up</h2>
        </div>
        <span className="chrome-sans text-[10px] uppercase tracking-wider text-[var(--text-muted)]">
          next {days} days · your local time
        </span>
      </div>

      {next && <NextCountdown item={next} now={now} />}

      {shown === null ? (
        <p data-upcoming-state="error" className="mt-3 text-sm text-[var(--text-muted)]">
          Could not load what&apos;s coming up. Try again in a minute.
        </p>
      ) : shown.items.length === 0 ? (
        <p data-upcoming-state="empty" className="mt-3 text-sm text-[var(--text-muted)]">
          Nothing is scheduled in the next {days} days.
        </p>
      ) : (
        <ul className="mt-3 flex flex-col gap-2">
          {shown.items.map((i) => (
            <Row key={i.id} item={i} now={now} />
          ))}
        </ul>
      )}
      {shown !== null && shown.later > 0 && (
        <p data-upcoming-later className="mt-2 text-xs text-[var(--text-muted)]">
          {shown.later} more later.
        </p>
      )}

      <p className="mt-3 text-xs leading-relaxed text-[var(--text-muted)]">
        Your product owner drafts each plan from your instructions and the
        crew&apos;s findings — and waits for your OK before anything starts.
      </p>

      <CalendarComingSoon />
    </section>
  );
}

/**
 * The calendar subscription, announced and not faked: disabled, labelled, and
 * with no link, feed or token behind it.
 */
export function CalendarComingSoon() {
  return (
    <div className="mt-3 border-t border-[var(--line)] pt-3">
      <button
        type="button"
        disabled
        aria-disabled="true"
        className="cursor-not-allowed rounded-md border border-[var(--line)] px-3 py-1.5 text-xs font-medium text-[var(--text-muted)] opacity-70"
      >
        Add to your calendar
      </button>
      <span
        data-calendar-soon
        className="ml-2 rounded bg-[var(--bg-canvas)] px-1.5 py-0.5 text-[10px] uppercase tracking-wider text-[var(--text-muted)]"
      >
        Coming soon
      </span>
      <p className="mt-1 text-xs text-[var(--text-muted)]">
        Your crew&apos;s schedule and your deadlines in Google or Apple Calendar.
      </p>
    </div>
  );
}
