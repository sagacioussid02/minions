import type { UpcomingRitual } from "@/lib/upcoming-rituals";

/**
 * What the crew does next (#287): each project's next planning and scrum,
 * with when — or, when nothing is queued, what it is waiting on.
 */
export function UpcomingRituals({
  rituals,
  title = "Upcoming",
}: {
  rituals: UpcomingRitual[];
  title?: string;
}) {
  return (
    <section aria-label="Upcoming rituals" data-upcoming-count={rituals.length}>
      <h2 className="mb-3 text-xs font-semibold uppercase tracking-wider text-[var(--accent)]">
        {title}
      </h2>
      {rituals.length === 0 ? (
        <p className="rounded-lg border border-[var(--line)] p-4 text-sm text-[var(--text-muted)]">
          No rituals scheduled yet. Planning and scrum appear here once a project is set up.
        </p>
      ) : (
        <ul className="divide-y divide-[var(--line)] rounded-lg border border-[var(--line)] bg-[var(--bg-surface)]">
          {rituals.map((r) => (
            <li
              key={`${r.kind}|${r.project ?? ""}`}
              data-ritual-state={r.state}
              className="flex flex-wrap items-center gap-2 px-4 py-2.5 text-sm"
            >
              <span className="font-medium text-[var(--text-primary)]">{r.label}</span>
              <span className="rounded bg-[var(--bg-canvas)] px-1.5 py-0.5 font-mono text-[10px] text-[var(--text-muted)]">
                {r.project ?? "all projects"}
              </span>
              <span
                className={`ml-auto text-xs ${
                  r.runAt ? "text-[var(--text-primary)]" : "text-[var(--text-muted)]"
                }`}
                title={r.runAt ?? undefined}
              >
                {r.when}
              </span>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
