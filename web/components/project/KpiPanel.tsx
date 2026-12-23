import { formatValue, type KpiPanelData } from "@/lib/kpis";
import { KpiControls } from "@/components/project/KpiControls";

/**
 * The Principal Engineer's technical KPIs (leadership-kpis). A KPI that can't
 * be measured says why; the whole panel says when it was last computed and
 * flags values older than 36 hours as stale.
 */
export function KpiPanel({ project, data }: { project: string; data: KpiPanelData }) {
  return (
    <section
      aria-label="Technical KPIs"
      className="rounded-xl border border-[var(--line)] bg-[var(--bg-surface)]/60 p-4"
    >
      <h2 className="text-xs uppercase tracking-wider text-[var(--text-muted)]">Technical KPIs</h2>
      <p className="mt-1 text-xs text-[var(--text-muted)]" role={data.stale ? "alert" : undefined}>
        {data.computedAt ? `Last computed ${new Date(data.computedAt).toUTCString()}.` : "Not computed yet."}
        {data.stale && " These values are stale: the daily pass has not run in over 36 hours."}
      </p>
      <ul className="mt-3 flex flex-col gap-3">
        {data.kpis.map((k) => (
          <li key={k.key} className={k.active ? "" : "opacity-60"}>
            <div className="flex flex-wrap items-baseline justify-between gap-2">
              <span className="text-sm text-[var(--text-primary)]">{k.label}</span>
              <span className={`text-sm ${data.stale ? "text-[var(--text-muted)]" : "text-[var(--text-primary)]"}`}>
                {k.value === null ? "Not measured" : formatValue(k.value, k.unit)}
              </span>
            </div>
            <p className="mt-0.5 text-xs text-[var(--text-muted)]">
              {k.value === null
                ? k.reason
                : [
                    k.change === null ? null : `${k.change > 0 ? "+" : ""}${k.change} ${k.unit} over 14 days${k.better === null ? "" : k.better ? ", better" : ", worse"}`,
                    `${k.samples} samples`,
                    k.target === null ? null : `target ${formatValue(k.target, k.unit)}${k.onTarget === null ? "" : k.onTarget ? ", met" : ", not met"}`,
                  ]
                    .filter(Boolean)
                    .join(" · ")}
            </p>
            <KpiControls project={project} kpiKey={k.key} target={k.target} active={k.active} />
          </li>
        ))}
      </ul>
    </section>
  );
}
