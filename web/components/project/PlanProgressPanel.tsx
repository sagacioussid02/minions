import { HORIZON, type PlanProgress } from "@/lib/plan-progress";

/** How the project stands against its ten-sprint plan, and what happens next (leadership-kpis D6). */
export function PlanProgressPanel({ progress: p }: { progress: PlanProgress }) {
  const h = "text-xs uppercase tracking-wider text-[var(--text-muted)]";
  const small = "mt-0.5 text-sm text-[var(--text-primary)]";
  return (
    <section aria-label="Progress against the plan" className="rounded-xl border border-[var(--line)] bg-[var(--bg-surface)]/60 p-4">
      <h2 className={h}>Progress against the plan</h2>
      {p.plan.state === "none" ? (
        <p className={small}>No ten-sprint plan yet, so there is nothing to measure progress against.</p>
      ) : (
        <>
          <p className="mt-1 text-xs text-[var(--text-muted)]">{p.plan.source}</p>
          <p className={small}>
            {p.sprint.inPlan !== null && p.milestone ? (
              <>
                Sprint {p.sprint.current}, sprint {p.sprint.inPlan} of {HORIZON}, in <strong>{p.milestone.name}</strong> (sprints{" "}
                {p.milestone.from} to {p.milestone.to}): {p.milestone.theme}
              </>
            ) : p.sprint.current !== null ? (
              <>Sprint {p.sprint.current}, outside the plan&apos;s {HORIZON} sprints.</>
            ) : (
              "No sprint has been planned yet."
            )}
          </p>
        </>
      )}
      {p.audits.length > 0 && (
        <div className="mt-3">
          <h3 className={h}>Recent sprints</h3>
          <ul className="mt-1 list-disc pl-5 text-sm text-[var(--text-primary)]">
            {p.audits.map((a, i) => (
              <li key={i}>
                {a.line}
                {a.reasons[0] && <span className="text-[var(--text-muted)]"> {a.reasons[0]}</span>}
              </li>
            ))}
          </ul>
        </div>
      )}
      {(p.kpis.length > 0 || p.outcomes.length > 0) && (
        <div className="mt-3">
          <h3 className={h}>KPIs</h3>
          <ul className="mt-1 list-disc pl-5 text-sm text-[var(--text-primary)]">
            {[...p.kpis, ...p.outcomes].map((l, i) => (
              <li key={i}>{l}</li>
            ))}
          </ul>
        </div>
      )}
      <div className="mt-3">
        <h3 className={h}>What happens next</h3>
        <ul className="mt-1 list-disc pl-5 text-sm text-[var(--text-primary)]">
          {p.next.map((l, i) => (
            <li key={i}>{l}</li>
          ))}
        </ul>
      </div>
    </section>
  );
}
