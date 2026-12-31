"use client";

import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { Avatar } from "@/components/Avatar";
import {
  applyPresenceOverlay,
  crewCounts,
  crewStripWindow,
  groupPresenceByPerson,
  presenceLine,
  presenceStrip,
  splitCrewByRecordedWork,
  type PresenceEntry,
} from "@/lib/lively-home";
import { usePresenceFeed } from "@/lib/presence/use-presence-feed";
import { prettyRole } from "@/lib/roles";
import type { AgentState } from "@/lib/schemas";

type AgentsResponse = { agents: AgentState[] };

async function fetchAgents(): Promise<AgentsResponse> {
  const r = await fetch("/api/agents", { cache: "no-store" });
  if (!r.ok) throw new Error("agents fetch failed");
  return r.json();
}

const STATUS_DOT: Record<PresenceEntry["status"], string> = {
  running: "var(--state-success)",
  blocked: "var(--state-danger)",
  reviewing: "var(--accent)",
  assigned: "var(--state-warn)",
  available: "var(--text-muted)",
};

function elapsed(startedAt: string, nowMs: number): string {
  const secs = Math.max(0, Math.floor((nowMs - new Date(startedAt).getTime()) / 1000));
  const m = Math.floor(secs / 60);
  const s = secs % 60;
  if (m >= 60) return `${Math.floor(m / 60)}h ${m % 60}m`;
  return `${m}:${String(s).padStart(2, "0")}`;
}

/**
 * Who is doing what, right now (#347 Phase 1; live since Phase 2): one chip
 * per active PERSON (#520: groupPresenceByPerson folds the per-seat
 * presence answer listActiveAgents computes into people).
 *
 * Live the same way the Floor is: the ["agents", "live"] poll (shared query
 * key with the Floor, so both read one fetch) plus the presence SSE overlay
 * patching status/detail between polls. presenceStrip() re-derives the
 * chips from whatever the latest snapshot says — the strip renders the
 * presence answer, it does not keep a second copy of it. A running agent's
 * elapsed time ticks locally; the underlying status is the server's.
 *
 * Agents with no recorded work are behind "show everyone", so a new
 * owner sees the crew that has actually worked (#791 split).
 *
 * The strip itself is capped at two rows of chips (owner direction,
 * Dec 16): how many chips a row holds depends on the viewport, so the
 * strip measures its own first row after render (and on resize) and
 * crewStripWindow turns that count into the collapsed window. Overflow
 * chips stay mounted with display:none — that keeps the measurement
 * honest in both states and makes expand/collapse instant. The toggle
 * exists only when the list genuinely overflows two rows.
 */
export function PresenceStrip({ initialAgents }: { initialAgents: AgentState[] }) {
  const [nowMs, setNowMs] = useState(() => Date.now());
  useEffect(() => {
    const t = setInterval(() => setNowMs(Date.now()), 1000);
    return () => clearInterval(t);
  }, []);

  const { data, dataUpdatedAt } = useQuery({
    queryKey: ["agents", "live"],
    queryFn: fetchAgents,
    initialData: { agents: initialAgents },
    refetchInterval: 30_000,
  });
  const presence = usePresenceFeed(true);
  const agents = useMemo(
    () => applyPresenceOverlay(data.agents, presence.byId, dataUpdatedAt),
    [data.agents, presence.byId, dataUpdatedAt],
  );
  // One chip per person, not per seat instance (#520): presenceStrip is
  // per (project, role), so the same named person serving two projects
  // would render as two chips with their state split across them.
  // groupPresenceByPerson folds each person's instances into their
  // busiest one — the chips are people.
  const entries = useMemo(() => groupPresenceByPerson(presenceStrip(agents)), [agents]);

  // The counts, though, are directory counts (#791) over the POLLED
  // snapshot alone (#797 r6, Dot r5 HOLD): crewCounts over the polled
  // rows is the one crew total every surface shares (Home strip,
  // Roster, Floor bench) — the chips above render the provisional
  // SSE overlay, but a live patch must not mint recorded work or move
  // a count between polls. The split files a person as crew when any
  // of their POLLED rows has recorded work — the same definition the
  // Roster's active/dormant split uses. The "Show all N crew" button
  // reads these numbers, so it agrees with the Roster's "acted of
  // total" instead of counting folded chips. The "show everyone"
  // toggle names BOTH numbers, labelled: the dormant member-row count
  // (the Roster's statistic) and the people the click actually
  // reveals — the chips fold rows into people, so the two counts
  // differ whenever a dormant row belongs to an acted person (Dot
  // HOLD on #797).
  const counts = useMemo(() => crewCounts(data.agents), [data.agents]);
  const [everyone, setEveryone] = useState(false);
  const { crew, others } = useMemo(
    () => splitCrewByRecordedWork(entries, data.agents),
    [entries, data.agents],
  );
  const shown = everyone ? entries : crew;

  // Two-row window: collapsed on every fresh load. perRow is measured
  // from the rendered chips (the ones not display:none share a first-row
  // offsetTop), so the count is right at any viewport width; a
  // ResizeObserver re-measures when the strip's own box changes size.
  const [expanded, setExpanded] = useState(false);
  const [perRow, setPerRow] = useState<number | null>(null);
  const sectionRef = useRef<HTMLElement | null>(null);
  useLayoutEffect(() => {
    const root = sectionRef.current;
    if (!root) return;
    const measure = () => {
      const chips = Array.from(
        root.querySelectorAll<HTMLElement>("[data-presence-chip]"),
      ).filter((el) => el.getClientRects().length > 0);
      if (chips.length === 0) return;
      const firstTop = chips[0].offsetTop;
      const count = chips.reduce(
        (n, el) => (el.offsetTop === firstTop ? n + 1 : n),
        0,
      );
      setPerRow((prev) => (prev === count ? prev : count));
    };
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(root);
    return () => ro.disconnect();
  });
  const win = crewStripWindow(shown.length, perRow, expanded);

  if (entries.length === 0) return null;
  return (
    <section
      ref={sectionRef}
      aria-label="Your crew right now"
      className="flex flex-wrap gap-2"
    >
      {crew.length === 0 && !everyone && (
        <p className="self-center text-xs text-[var(--text-muted)]">
          Your project crew hasn&apos;t done anything yet.
        </p>
      )}
      {shown.map((e, i) => (
        <Link
          key={e.agentId}
          data-presence-chip
          style={i >= win.visible ? { display: "none" } : undefined}
          href={`/hq/roster/${encodeURIComponent(e.agentId)}`}
          className="flex min-w-0 items-center gap-2.5 rounded-full border border-[var(--line)] bg-[var(--bg-surface)] py-1.5 pl-1.5 pr-3 transition-colors hover:border-[var(--accent)]/60"
          title={`${e.name} · ${prettyRole(e.role)}${e.project ? ` · ${e.project}` : ""}`}
        >
          <Avatar seed={e.agentId} size={26} />
          <span className="flex min-w-0 flex-col leading-tight">
            <span className="flex items-center gap-1.5 text-xs font-medium text-[var(--text-primary)]">
              <span
                className={`inline-block h-2 w-2 shrink-0 rounded-full ${e.status === "running" ? "animate-pulse" : ""}`}
                style={{ backgroundColor: e.errored ? "var(--state-danger)" : STATUS_DOT[e.status] }}
                aria-hidden
              />
              {e.name}
              <span className="font-normal text-[var(--text-muted)]">{prettyRole(e.role)}</span>
            </span>
            <span
              className="max-w-72 truncate text-[11px] text-[var(--text-muted)]"
              title={presenceLine(e, nowMs)}
            >
              {presenceLine(e, nowMs)}
              {e.run && e.status === "running" && !e.errored && (
                <span className="tabular-nums"> · {elapsed(e.run.startedAt, nowMs)}</span>
              )}
              {e.alsoCount > 0 && <span> · +{e.alsoCount} more</span>}
            </span>
          </span>
        </Link>
      ))}
      {win.overflows && (
        <button
          type="button"
          onClick={() => setExpanded((v) => !v)}
          aria-expanded={expanded}
          className="self-center rounded-full border border-dashed border-[var(--line)] px-3 py-1.5 text-xs text-[var(--text-muted)] hover:border-[var(--accent)]/60 hover:text-[var(--text-primary)]"
        >
          {expanded ? "Show less" : `Show all ${everyone ? counts.total : counts.acted} crew`}
        </button>
      )}
      {others.length > 0 && (
        <button
          type="button"
          onClick={() => setEveryone((v) => !v)}
          aria-expanded={everyone}
          className="self-center rounded-full border border-dashed border-[var(--line)] px-3 py-1.5 text-xs text-[var(--text-muted)] hover:border-[var(--accent)]/60 hover:text-[var(--text-primary)]"
        >
          {everyone
            ? "Show just my crew"
            : `Show everyone (+${counts.dormant} members · ${others.length} ${others.length === 1 ? "person" : "people"})`}
        </button>
      )}
    </section>
  );
}
