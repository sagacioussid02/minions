import { formatValue, type OutcomeView } from "@/lib/kpis";
import { OutcomeControls } from "@/components/project/OutcomeControls";

/**
 * What the owner is aiming for (leadership-kpis D5): one line per target set
 * in the project's intent. Nothing here is measured by the crew, so each value
 * is labelled "reported by you", with the day it was reported.
 */
export function OutcomePanel({ project, outcomes }: { project: string; outcomes: OutcomeView[] }) {
  return (
    <section
      aria-label="Outcome KPIs"
      className="rounded-xl border border-[var(--line)] bg-[var(--bg-surface)]/60 p-4"
    >
      <h2 className="text-xs uppercase tracking-wider text-[var(--text-muted)]">Outcome KPIs</h2>
      <p className="mt-1 text-xs text-[var(--text-muted)]">
        One for each target you set. The crew cannot measure these from the repo, so they show what you report.
      </p>
      <ul className="mt-3 flex flex-col gap-3">
        {outcomes.map((o) => (
          <li key={o.key} className={o.active ? "" : "opacity-60"}>
            <div className="flex flex-wrap items-baseline justify-between gap-2">
              <span className="text-sm text-[var(--text-primary)]">{o.label}</span>
              <span className="text-sm text-[var(--text-primary)]">
                {o.value === null ? "Not reported yet" : formatValue(o.value, o.unit)}
              </span>
            </div>
            {o.value !== null && (
              <p className="mt-0.5 text-xs text-[var(--text-muted)]">
                {[
                  `Reported by you on ${o.reportedOn}`,
                  o.change === null ? null : `${o.change > 0 ? "+" : ""}${o.change} since the report before`,
                  o.target === null ? null : `target ${formatValue(o.target, o.unit)}${o.onTarget === null ? "" : o.onTarget ? ", met" : ", not met"}`,
                ]
                  .filter(Boolean)
                  .join(" · ")}
              </p>
            )}
            <OutcomeControls project={project} kpiKey={o.key} unit={o.unit} target={o.target} active={o.active} />
          </li>
        ))}
      </ul>
    </section>
  );
}
