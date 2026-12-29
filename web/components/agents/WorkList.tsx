import type { WorkLine } from "@/lib/agent-work";
import { LocalTime } from "@/components/time/LocalTime";

const KIND: Record<WorkLine["kind"], string> = {
  built: "Built",
  proposed: "Proposed",
  assigned: "Assigned",
};

const TONE: Record<WorkLine["tone"], string> = {
  good: "text-emerald-600",
  open: "text-amber-600",
  bad: "text-rose-600",
  plain: "text-[var(--text-muted)]",
};

/** A crew member's own work: what, which sprint or issue, effort, outcome. */
export function WorkList({ work }: { work: WorkLine[] }) {
  if (work.length === 0) {
    return (
      <div className="rounded-lg border border-dashed border-[var(--line)] px-3 py-4 text-sm text-[var(--text-muted)]">
        No work is recorded under this crew member&apos;s name yet.
      </div>
    );
  }
  return (
    <ol className="space-y-2">
      {work.map((w, i) => (
        <li
          key={`${w.kind}-${w.decision_id ?? ""}-${w.at}-${i}`}
          className="rounded-lg border border-[var(--line)] px-3 py-2"
        >
          <div className="text-sm">{w.title}</div>
          <div className="mt-0.5 flex flex-wrap gap-x-2 text-xs">
            <span className={`font-medium ${TONE[w.tone]}`}>{w.outcome}</span>
            {w.facts.map((f) => (
              <span key={f} className="text-[var(--text-muted)]">
                {f}
              </span>
            ))}
          </div>
          {w.detail && (
            <div className="mt-0.5 text-xs leading-5 text-[var(--text-muted)]">{w.detail}</div>
          )}
          {w.requirements.length > 0 && (
            <ul className="mt-1 flex flex-wrap gap-1.5 text-[11px]" aria-label="Merge requirements">
              {w.requirements.map((r) => (
                <li
                  key={r.name}
                  title={r.detail}
                  className={`rounded border border-[var(--line)] px-1.5 py-0.5 ${
                    r.met === true
                      ? "text-emerald-600"
                      : r.met === false
                        ? "text-rose-600"
                        : "text-[var(--text-muted)]"
                  }`}
                >
                  {r.met === true ? "✓" : r.met === false ? "✗" : "…"} {r.label}
                  <span className="sr-only">
                    {r.met === true ? " met" : r.met === false ? " not met" : " pending"}: {r.detail}
                  </span>
                </li>
              ))}
            </ul>
          )}
          <div className="mt-0.5 flex flex-wrap gap-x-2 text-[11px] text-[var(--text-muted)]">
            <span>{KIND[w.kind]}</span>
            <span>{w.project}</span>
            {w.sprint && <span>{w.sprint}</span>}
            {w.issue && <span>{w.issue}</span>}
            <span><LocalTime iso={w.at} variant="date" /></span>
            {w.pr_url && (
              <a
                className="font-medium text-[var(--accent)] hover:underline"
                href={w.pr_url}
                target="_blank"
                rel="noreferrer"
              >
                PR ↗
              </a>
            )}
          </div>
        </li>
      ))}
    </ol>
  );
}
