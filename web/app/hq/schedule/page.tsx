import Link from "next/link";
import { CalendarComingSoon, Row, whenLine } from "@/components/home/ComingUp";
import { describeTime } from "@/lib/cron-schedule";
import { sql } from "@/lib/db";
import {
  agenda,
  filterProject,
  parseProject,
  parseView,
  projectsOf,
  scheduleHref,
  weekGrid,
  type View,
} from "@/lib/schedule-view";
import { getCurrentTenant } from "@/lib/tenant";
import { loadUpcoming } from "@/lib/upcoming";

export const dynamic = "force-dynamic";
export const metadata = { title: "Schedule — what's coming up" };

const HORIZON_DAYS = 14;
const chip = (on: boolean) =>
  `rounded-md border px-3 py-1.5 text-xs font-medium ${
    on
      ? "border-[var(--accent)] bg-[var(--accent)]/10 text-[var(--text-primary)]"
      : "border-[var(--line)] text-[var(--text-muted)] hover:bg-[var(--bg-hover)]"
  }`;

// Coming up over 14 days (openspec coming-up, task 3). Same loader as the Home
// card, so the two cannot disagree. Not linked from the sidebar until the owner
// has seen it and decided it earns its place.
export default async function SchedulePage({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const sp = await searchParams;
  const tenant = await getCurrentTenant();
  const now = new Date();
  const result = await loadUpcoming(sql(), tenant, now, HORIZON_DAYS);

  const projects = result ? projectsOf(result.items) : [];
  const view: View = parseView(sp.view);
  const project = parseProject(sp.project, projects);
  const items = result ? filterProject(result.items, project) : [];

  return (
    <div className="relative flex min-h-screen flex-col">
      <main className="mx-auto w-full max-w-5xl flex-1 space-y-5 p-6">
        <div className="space-y-1">
          <h1 className="text-lg font-semibold tracking-tight text-[var(--text-primary)]">Schedule</h1>
          <p className="text-sm text-[var(--text-muted)]">
            What the crew does next and what waits on you, for the next {HORIZON_DAYS} days. Times are UTC, and are
            scheduled, not promised: a job can be retried or moved.
          </p>
        </div>

        <nav aria-label="View and filter" className="flex flex-wrap items-center gap-2">
          <Link href={scheduleHref("agenda", project)} className={chip(view === "agenda")}>
            Agenda
          </Link>
          <Link href={scheduleHref("week", project)} className={chip(view === "week")}>
            Two weeks
          </Link>
          {projects.length > 0 && (
            <>
              <span className="mx-1 text-xs text-[var(--text-muted)]">Project</span>
              <Link href={scheduleHref(view, null)} className={chip(project === null)}>
                All
              </Link>
              {projects.map((p) => (
                <Link key={p} href={scheduleHref(view, p)} className={chip(project === p)}>
                  {p}
                </Link>
              ))}
            </>
          )}
        </nav>

        {result === null ? (
          <p data-schedule-state="error" className="text-sm text-[var(--text-muted)]">
            Could not load the schedule. Try again in a minute.
          </p>
        ) : items.length === 0 ? (
          <p data-schedule-state="empty" className="text-sm text-[var(--text-muted)]">
            Nothing is scheduled in the next {HORIZON_DAYS} days{project ? ` for ${project}` : ""}.
          </p>
        ) : view === "week" ? (
          <Grid items={items} now={now} />
        ) : (
          <Agenda items={items} now={now} />
        )}

        {result !== null && result.later > 0 && (
          <p data-schedule-later className="text-xs text-[var(--text-muted)]">
            {result.later} more after these {HORIZON_DAYS} days.
          </p>
        )}
        <CalendarComingSoon />
      </main>
    </div>
  );
}

function Agenda({ items, now }: { items: Parameters<typeof agenda>[0]; now: Date }) {
  const g = agenda(items, now.getTime());
  return (
    <div className="space-y-5">
      {g.overdue.length > 0 && (
        <section aria-label="Late">
          <h2 className="mb-2 text-xs font-semibold uppercase tracking-wider text-[var(--state-danger)]">Late</h2>
          <ul className="flex flex-col gap-2">
            {g.overdue.map((i) => (
              <Row key={i.id} item={i} now={now} />
            ))}
          </ul>
        </section>
      )}
      {g.days.map((d) => (
        <section key={d.key} aria-label={d.label} data-schedule-day={d.key}>
          <h2 className="mb-2 text-xs font-semibold uppercase tracking-wider text-[var(--accent)]">{d.label}</h2>
          <ul className="flex flex-col gap-2">
            {d.items.map((i) => (
              <Row key={i.id} item={i} now={now} />
            ))}
          </ul>
        </section>
      ))}
      {g.waiting.length > 0 && (
        <section aria-label="Waiting on you">
          <h2 className="mb-2 text-xs font-semibold uppercase tracking-wider text-[var(--text-muted)]">
            Waiting on you, no deadline
          </h2>
          <ul className="flex flex-col gap-2">
            {g.waiting.map((i) => (
              <Row key={i.id} item={i} now={now} />
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}

function Grid({ items, now }: { items: Parameters<typeof agenda>[0]; now: Date }) {
  const days = weekGrid(items, now.getTime(), HORIZON_DAYS);
  const late = items.filter((i) => i.kind === "overdue" || i.kind === "waiting");
  return (
    <div className="space-y-4">
      {late.length > 0 && (
        <p className="text-xs text-[var(--text-muted)]">
          {late.length} {late.length === 1 ? "item is" : "items are"} late or waiting on you with no date. They are in the
          Agenda view.
        </p>
      )}
      <div data-schedule-grid className="grid grid-cols-2 gap-2 sm:grid-cols-4 lg:grid-cols-7">
        {days.map((d) => (
          <div
            key={d.key}
            data-schedule-cell={d.key}
            className={`min-h-24 rounded-lg border p-2 ${
              d.today ? "border-[var(--accent)]" : "border-[var(--line)]"
            }`}
          >
            <div className="mb-1 text-[10px] font-semibold uppercase tracking-wider text-[var(--text-muted)]">
              {d.label}
              {d.today ? " · today" : ""}
            </div>
            <ul className="flex flex-col gap-1">
              {d.items.map((i) => (
                <li
                  key={i.id}
                  title={`${i.title}. ${whenLine(i, now) || describeTime(new Date(i.at as string), now)}. From ${i.source}`}
                  className={`truncate rounded px-1.5 py-0.5 text-[10px] ${
                    i.who === "owner"
                      ? "bg-[var(--accent)]/15 text-[var(--accent)]"
                      : "bg-[var(--bg-canvas)] text-[var(--text-primary)]"
                  }`}
                >
                  {new Date(i.at as string).toISOString().slice(11, 16)} {i.title}
                </li>
              ))}
            </ul>
          </div>
        ))}
      </div>
    </div>
  );
}
