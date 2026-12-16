"use client";

import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { LANE_LABEL, laneLine, type ProjectLanes } from "@/lib/lanes";

async function fetchLanes(): Promise<{ projects: ProjectLanes[] }> {
  const r = await fetch("/api/lanes", { cache: "no-store" });
  if (!r.ok) throw new Error("lanes fetch failed");
  return r.json();
}

const DOT = {
  working: "bg-[var(--state-success)]",
  queued: "bg-[var(--accent)]",
  idle: "bg-[var(--text-muted)]/40",
} as const;

const MAX_PROJECTS = 3;

/**
 * "Crew lanes" (openspec always-busy-crew): nine kinds of work per project,
 * each working, queued or idle with the reason. A lane is shown working only
 * when a task, an initiative item or a PR review record says so.
 */
export function LaneBoard({ initial, renderedAt }: { initial: ProjectLanes[]; renderedAt: string }) {
  const q = useQuery({
    queryKey: ["lanes"],
    queryFn: fetchLanes,
    initialData: { projects: initial },
    refetchInterval: 30_000,
  });
  // Relative times start from the server's clock so the first client paint
  // matches the server markup, then follow the browser's.
  const [nowMs, setNow] = useState(() => Date.parse(renderedAt));
  useEffect(() => {
    const id = window.setInterval(() => setNow(Date.now()), 30_000);
    return () => window.clearInterval(id);
  }, []);

  const projects = q.data.projects;
  if (projects.length === 0) return null;
  const shown = projects.slice(0, MAX_PROJECTS);

  return (
    <section aria-label="Crew lanes" className="rounded-xl border border-[var(--line)] bg-[var(--bg-surface)] p-4">
      <h2 className="text-base font-semibold tracking-tight text-[var(--text-primary)]">Crew lanes</h2>
      <p className="mt-0.5 text-xs text-[var(--text-muted)]">
        What each kind of work is doing right now. A lane shows as working only when a task,
        a started item or a PR review says so; an idle lane says why.
      </p>
      <div className="mt-3 flex flex-col gap-4">
        {shown.map((p) => (
          <div key={p.project}>
            {projects.length > 1 && (
              <div className="mb-1 text-xs font-medium uppercase tracking-wider text-[var(--text-muted)]">
                {p.project}
              </div>
            )}
            <ul className="grid grid-cols-1 gap-x-6 gap-y-1.5 md:grid-cols-2 xl:grid-cols-3">
              {p.rows.map((row) => (
                <li key={row.lane} className="flex items-baseline gap-2 text-sm">
                  <span className={`mt-1 size-2 shrink-0 self-start rounded-full ${DOT[row.state]}`} aria-hidden />
                  <span className="w-28 shrink-0 text-[var(--text-primary)]">{LANE_LABEL[row.lane]}</span>
                  <span className="min-w-0 break-words text-[var(--text-muted)]">{laneLine(row, nowMs)}</span>
                </li>
              ))}
            </ul>
          </div>
        ))}
        {projects.length > MAX_PROJECTS && (
          <p className="text-xs text-[var(--text-muted)]">+{projects.length - MAX_PROJECTS} more projects</p>
        )}
      </div>
    </section>
  );
}
