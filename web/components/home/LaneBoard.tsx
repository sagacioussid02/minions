"use client";

import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import {
  EFFORT_LABEL,
  LANE_LABEL,
  isStale,
  laneLine,
  type LaneRow,
  type LaneWork,
  type ProjectLanes,
} from "@/lib/lanes";
import { timeAgo } from "@/lib/lively-home";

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

const STATE_LABEL = { working: "Working", queued: "Up next", idle: "Idle" } as const;
const MAX_PROJECTS = 3;
const MAX_NEXT = 2;
const HEADINGS = ["Lane", "Status", "Work", "Who", "Size", "Priority", "Since"] as const;

/**
 * "Crew lanes" (openspec always-busy-crew): nine kinds of work per project.
 * A lane is shown working only when a task, an initiative item or a PR review
 * record says so. Per project: a table of the lanes with work (what, who, how
 * big, how important, since when) and the idle lanes folded under it, each
 * with its reason. Work not touched for two weeks is flagged stale, not live.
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
  const [showAll, setShowAll] = useState(false);
  useEffect(() => {
    const id = window.setInterval(() => setNow(Date.now()), 30_000);
    return () => window.clearInterval(id);
  }, []);

  const projects = q.data.projects;
  if (projects.length === 0) return null;
  const shown = showAll ? projects : projects.slice(0, MAX_PROJECTS);

  return (
    <section aria-label="Crew lanes" className="rounded-xl border border-[var(--line)] bg-[var(--bg-surface)] p-4">
      <h2 className="text-base font-semibold tracking-tight text-[var(--text-primary)]">Crew lanes</h2>
      <p className="mt-0.5 text-xs text-[var(--text-muted)]">
        What each kind of work is doing right now, per project. A lane shows as working only when a
        task, a started item or a PR review says so; an idle lane says why.
      </p>
      <div className="mt-3 flex flex-col gap-6">
        {shown.map((p) => (
          <ProjectLaneTable key={p.project} project={p} nowMs={nowMs} showName={projects.length > 1} />
        ))}
        {projects.length > MAX_PROJECTS && (
          <button
            type="button"
            onClick={() => setShowAll((v) => !v)}
            className="self-start text-xs text-[var(--text-muted)] underline hover:text-[var(--accent)]"
          >
            {showAll ? "Show fewer projects" : `Show ${projects.length - MAX_PROJECTS} more projects`}
          </button>
        )}
      </div>
    </section>
  );
}

function ProjectLaneTable({
  project,
  nowMs,
  showName,
}: {
  project: ProjectLanes;
  nowMs: number;
  showName: boolean;
}) {
  const active = project.rows.filter((r) => r.state !== "idle");
  const idle = project.rows.filter((r) => r.state === "idle");
  const working = active.filter((r) => r.state === "working").length;
  return (
    <div>
      {showName && (
        <div className="mb-1 flex items-baseline gap-2 text-xs uppercase tracking-wider text-[var(--text-muted)]">
          <span className="font-medium">{project.project}</span>
          <span className="normal-case tracking-normal">
            {working} working · {active.length - working} up next · {idle.length} idle
          </span>
        </div>
      )}
      <div className="overflow-x-auto">
        <table className="w-full min-w-[44rem] border-collapse text-left text-sm">
          <thead>
            <tr className="border-b border-[var(--line)] text-[11px] uppercase tracking-wider text-[var(--text-muted)]">
              {HEADINGS.map((h) => (
                <th key={h} scope="col" className="py-1 pr-3 font-medium">
                  {h}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {active.map((row) => (
              <ActiveLane key={row.lane} row={row} nowMs={nowMs} />
            ))}
            {active.length === 0 && (
              <tr>
                <td colSpan={HEADINGS.length} className="py-2 text-[var(--text-muted)]">
                  Nothing in flight on this project.
                </td>
              </tr>
            )}
          </tbody>
          {idle.length > 0 && (
            <IdleLanes rows={idle} nowMs={nowMs} />
          )}
        </table>
      </div>
    </div>
  );
}

function ActiveLane({ row, nowMs }: { row: LaneRow; nowMs: number }) {
  const items: Array<{ w: LaneWork; waiting: boolean }> = [
    ...row.working.map((w) => ({ w, waiting: false })),
    ...(row.next ?? []).slice(0, row.state === "working" ? 1 : MAX_NEXT).map((w) => ({ w, waiting: true })),
  ];
  const hidden = row.queued - (row.next ?? []).slice(0, row.state === "working" ? 1 : MAX_NEXT).length;
  if (items.length === 0) {
    // Queued with no named work: the count is all the record holds.
    return (
      <tr className="border-b border-[var(--line)]/50 align-top">
        <LaneCell row={row} state={row.state} />
        <td colSpan={HEADINGS.length - 2} className="py-1.5 text-[var(--text-muted)]">
          {laneLine(row, nowMs)}
        </td>
      </tr>
    );
  }
  return (
    <>
      {items.map(({ w, waiting }, i) => {
        const stale = !waiting && isStale(w.since, nowMs);
        const state = waiting ? "queued" : "working";
        return (
          <tr key={`${row.lane}-${i}`} className="border-b border-[var(--line)]/50 align-top">
            {i === 0 ? <LaneCell row={row} state={state} /> : <td colSpan={2} />}
            <td className="max-w-[26rem] py-1.5 pr-3">
              <span className="break-words text-[var(--text-primary)]">
                {w.href ? (
                  <a href={w.href} target="_blank" rel="noreferrer" className="underline hover:text-[var(--accent)]">
                    {w.title}
                  </a>
                ) : (
                  w.title
                )}
              </span>
              {(w.stage || stale) && (
                <span className="ml-2 text-[11px] text-[var(--text-muted)]">
                  {stale ? (
                    <span className="rounded border border-amber-400/50 px-1 text-amber-700">
                      stale: untouched {w.since ? timeAgo(w.since, nowMs) : ""}
                    </span>
                  ) : (
                    w.stage
                  )}
                </span>
              )}
            </td>
            <td className="py-1.5 pr-3 text-[var(--text-primary)]">{w.owner ?? <Dash />}</td>
            <td className="py-1.5 pr-3 text-[var(--text-muted)]" title={w.effort ? EFFORT_LABEL[w.effort] : undefined}>
              {w.effort ? (
                <>
                  {w.effort.toUpperCase()}
                  <span className="text-[11px]"> · {EFFORT_LABEL[w.effort] ?? ""}</span>
                </>
              ) : (
                <Dash />
              )}
            </td>
            <td className="py-1.5 pr-3 text-[var(--text-muted)]">{w.priority ?? <Dash />}</td>
            <td className="py-1.5 text-[var(--text-muted)]">{w.since ? timeAgo(w.since, nowMs) : <Dash />}</td>
          </tr>
        );
      })}
      {hidden > 0 && (
        <tr className="border-b border-[var(--line)]/50">
          <td colSpan={2} />
          <td colSpan={HEADINGS.length - 2} className="py-1 text-[11px] text-[var(--text-muted)]">
            +{hidden} more ready, not started
          </td>
        </tr>
      )}
    </>
  );
}

function LaneCell({ row, state }: { row: LaneRow; state: "working" | "queued" | "idle" }) {
  return (
    <>
      <th scope="row" className="py-1.5 pr-3 font-normal text-[var(--text-primary)]">
        {LANE_LABEL[row.lane]}
      </th>
      <td className="py-1.5 pr-3 text-[var(--text-muted)]">
        <span className="inline-flex items-center gap-1.5">
          <span className={`size-2 shrink-0 rounded-full ${DOT[state]}`} aria-hidden />
          {STATE_LABEL[state]}
        </span>
      </td>
    </>
  );
}

function IdleLanes({ rows, nowMs }: { rows: LaneRow[]; nowMs: number }) {
  const [open, setOpen] = useState(false);
  return (
    <tbody>
      <tr>
        <td colSpan={HEADINGS.length} className="pt-2">
          <button
            type="button"
            aria-expanded={open}
            onClick={() => setOpen((v) => !v)}
            className="text-xs text-[var(--text-muted)] underline hover:text-[var(--accent)]"
          >
            {open ? "Hide idle lanes" : `${rows.length} idle lanes: why`}
          </button>
        </td>
      </tr>
      {open &&
        rows.map((row) => (
          <tr key={row.lane} className="border-b border-[var(--line)]/50 align-top">
            <LaneCell row={row} state="idle" />
            <td colSpan={HEADINGS.length - 2} className="py-1.5 text-[var(--text-muted)]">
              {laneLine(row, nowMs)}
            </td>
          </tr>
        ))}
    </tbody>
  );
}

function Dash() {
  return <span className="text-[var(--text-muted)]/60" aria-label="not recorded">—</span>;
}
