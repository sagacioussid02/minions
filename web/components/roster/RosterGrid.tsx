"use client";

import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { type AgentState } from "@/lib/schemas";
import { AgentChatPanel } from "@/components/agent-chat/AgentChatPanel";
import { AgentLabel } from "@/components/AgentLabel";
import { Avatar } from "@/components/Avatar";
import { usePresenceFeed } from "@/lib/presence/use-presence-feed";
import {
  applyPresenceOverlay,
  crewCounts,
  presenceLine,
  presenceStrip,
  splitRoster,
  type PresenceEntry,
} from "@/lib/lively-home";

const STATUS_DOT: Record<PresenceEntry["status"], string> = {
  running: "var(--state-success)",
  blocked: "var(--state-danger)",
  reviewing: "var(--accent)",
  assigned: "var(--state-warn)",
  available: "var(--text-muted)",
};

async function fetchAgents(): Promise<AgentState[]> {
  const r = await fetch("/api/agents", { cache: "no-store" });
  if (!r.ok) throw new Error("agents fetch failed");
  const body = await r.json();
  return body.agents as AgentState[];
}

const TIER_BADGE: Record<string, string> = {
  executive: "border-amber-400/40 text-amber-200",
  engineering: "border-cyan-400/40 text-cyan-200",
  audit: "border-fuchsia-400/40 text-fuchsia-200",
  specialist: "border-emerald-400/40 text-emerald-200",
};

export function RosterGrid({ initial }: { initial: AgentState[] }) {
  const { data, dataUpdatedAt } = useQuery({
    queryKey: ["roster"],
    queryFn: fetchAgents,
    initialData: initial,
    refetchInterval: 15_000,
  });
  const [search, setSearch] = useState("");
  const [tierFilter, setTierFilter] = useState<string>("all");
  const [projectFilter, setProjectFilter] = useState<string>("all");
  const [chatTarget, setChatTarget] = useState<AgentState | null>(null);
  const [showEveryone, setShowEveryone] = useState(false);

  // Presence lines are time-relative ("posted the scrum notes 40m ago");
  // a slow local tick keeps them honest between the 15s refetches.
  const [nowMs, setNowMs] = useState(() => Date.now());
  useEffect(() => {
    const t = setInterval(() => setNowMs(Date.now()), 30_000);
    return () => clearInterval(t);
  }, []);

  // The same presence derivation the Home strip renders — one answer to
  // "what is this agent doing", computed from the same rows, with the
  // same live overlay: the strip merges the presence SSE patches into
  // the polled snapshot, so the roster does too. Without the overlay the
  // card dots lag the strip and sit on "available" gray while the strip
  // already shows the agent running.
  // The overlay wins for the CARDS (dots, status lines) — and for
  // nothing else (#797 r6, Dot r5 HOLD). The recorded-work counts and
  // the acted/dormant split read the POLLED snapshot alone, through
  // the same filters: a provisional SSE frame that flips a never-acted
  // member to "assigned" between polls is live signal, not history,
  // and must not move the "N of M" headline or file the member as
  // crew while the Floor's polled bench still shows them unacted
  // (on r5 Home said 1 of 1, Floor said 0 with recorded work).
  const presence = usePresenceFeed(true);
  const liveData = useMemo(
    () => applyPresenceOverlay(data, presence.byId, dataUpdatedAt),
    [data, presence.byId, dataUpdatedAt],
  );
  const entriesById = useMemo(
    () => new Map(presenceStrip(liveData).map((e) => [e.agentId, e])),
    [liveData]
  );

  const projects = useMemo(
    () =>
      Array.from(
        new Set(
          liveData
            .map((a) => a.project)
            .filter((p): p is string => Boolean(p))
        )
      ).sort(),
    [liveData]
  );

  const applyFilters = (rows: AgentState[]) => {
    const q = search.trim().toLowerCase();
    return rows
      .filter((a) => tierFilter === "all" || a.role_tier === tierFilter)
      .filter((a) =>
        projectFilter === "all"
          ? true
          : projectFilter === "(portfolio)"
            ? a.project === null
            : a.project === projectFilter
      )
      .filter((a) =>
        !q
          ? true
          : (a.display_name ?? "").toLowerCase().includes(q) ||
            a.role.toLowerCase().includes(q) ||
            (a.project ?? "").toLowerCase().includes(q)
      )
      .sort((a, b) => {
        // In-flight first, then alphabetical by display name.
        if (a.in_flight !== b.in_flight) return a.in_flight ? -1 : 1;
        const an = a.display_name ?? a.role;
        const bn = b.display_name ?? b.role;
        return an.localeCompare(bn);
      });
  };

  const filtered = useMemo(
    () => applyFilters(liveData),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [liveData, search, tierFilter, projectFilter],
  );
  const filteredPolled = useMemo(
    () => applyFilters(data),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [data, search, tierFilter, projectFilter],
  );

  // Default view (#347 Phase 3): the crew that has actually worked.
  // Never-active seats wait behind "Show everyone" — unless the owner is
  // explicitly looking (a search or a filter is set), when hiding a match
  // would read as a bug. The headline counts come from crewCounts (#791)
  // over the polled rows (#797 r6)
  // — the same computation the Home strip and the Floor bench render —
  // and splitRoster partitions by that same predicate, so the numbers
  // and the rows shown never disagree.
  // The split partitions the OVERLAID cards by the POLLED rows'
  // recorded work, so the rows shown and the counts printed are the
  // same history (#797 r6).
  const { active: activePolled } = useMemo(
    () => splitRoster(filteredPolled),
    [filteredPolled],
  );
  const activeIds = useMemo(
    () => new Set(activePolled.map((a) => a.id)),
    [activePolled],
  );
  const active = filtered.filter((a) => activeIds.has(a.id));
  const dormant = filtered.filter((a) => !activeIds.has(a.id));
  const allCounts = useMemo(() => crewCounts(data), [data]);
  const filteredCounts = useMemo(() => crewCounts(filteredPolled), [filteredPolled]);
  const looking =
    search.trim().length > 0 || tierFilter !== "all" || projectFilter !== "all";
  const shown = looking || showEveryone ? [...active, ...dormant] : active;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-3 text-xs">
        <input
          type="text"
          placeholder="search name / role / project…"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          className="w-64 rounded border border-[var(--line)] bg-transparent px-2 py-1 text-xs outline-none focus:border-[var(--accent)]/60"
        />
        <select
          value={tierFilter}
          onChange={(e) => setTierFilter(e.target.value)}
          className="rounded border border-[var(--line)] bg-transparent px-2 py-1 text-xs outline-none focus:border-[var(--accent)]/60"
        >
          <option value="all">all tiers</option>
          <option value="executive">executive</option>
          <option value="engineering">engineering</option>
          <option value="audit">audit</option>
          <option value="specialist">specialist</option>
        </select>
        <select
          value={projectFilter}
          onChange={(e) => setProjectFilter(e.target.value)}
          className="rounded border border-[var(--line)] bg-transparent px-2 py-1 text-xs outline-none focus:border-[var(--accent)]/60"
        >
          <option value="all">all projects</option>
          <option value="(portfolio)">(portfolio)</option>
          {projects.map((p) => (
            <option key={p} value={p}>
              {p}
            </option>
          ))}
        </select>
        <span className="text-[var(--text-muted)]">
          {shown.length} of {allCounts.total} · counts from the last refreshed
          snapshot; card status is a live signal (provisional)
        </span>
        {dormant.length > 0 && !looking && (
          <button
            type="button"
            onClick={() => setShowEveryone((v) => !v)}
            aria-expanded={showEveryone}
            className="rounded-full border border-dashed border-[var(--line)] px-3 py-1 text-xs text-[var(--text-muted)] hover:border-[var(--accent)]/60 hover:text-[var(--text-primary)]"
          >
            {showEveryone
              ? "Show active crew only"
              : `Show everyone (+${filteredCounts.dormant} who haven't acted yet)`}
          </button>
        )}
      </div>

      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
        {shown.map((a) => (
          <Link
            key={a.id}
            href={`/hq/roster/${encodeURIComponent(a.id)}`}
            className="group rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-3 transition hover:border-[var(--accent)]/40 hover:bg-[var(--surface-2)]"
          >
            <div className="mb-2 flex items-start gap-2.5">
              <Avatar seed={a.id} size={40} label={a.display_name ?? a.role} />
              <div className="min-w-0 flex-1">
                <AgentLabel displayName={a.display_name} role={a.role} />
              </div>
              <span
                className={`shrink-0 rounded border px-1.5 py-0.5 text-[9px] uppercase tracking-wider ${TIER_BADGE[a.role_tier] ?? "border-[var(--line)] text-[var(--text-muted)]"}`}
              >
                {a.role_tier}
              </span>
            </div>
            <div className="mb-2 flex flex-wrap gap-1 text-[10px]">
              <span className="rounded bg-[var(--surface-2)] px-1.5 py-0.5 text-[var(--text-muted)]">
                {a.project ?? "portfolio"}
              </span>
              {a.tier !== "unknown" && (
                <span className="rounded bg-[var(--surface-2)] px-1.5 py-0.5 text-[var(--text-muted)]">
                  {a.tier}
                </span>
              )}
              {a.seats > 1 && (
                <span className="rounded bg-[var(--surface-2)] px-1.5 py-0.5 text-[var(--text-muted)]">
                  {a.seats} seats
                </span>
              )}
            </div>
            <div className="flex items-center justify-between gap-2 text-[10px]">
              <div className="flex min-w-0 items-center gap-1.5">
                {(() => {
                  const entry = entriesById.get(a.id);
                  return (
                    <>
                      <span
                        className={`inline-block size-2 shrink-0 rounded-full ${entry?.status === "running" ? "animate-pulse" : ""}`}
                        style={{
                          backgroundColor: entry?.errored
                            ? "var(--state-danger)"
                            : STATUS_DOT[entry?.status ?? "available"],
                        }}
                        aria-hidden
                      />
                      <span
                        className="truncate text-[var(--text-muted)]"
                        title={entry ? presenceLine(entry, nowMs) : undefined}
                      >
                        {entry ? presenceLine(entry, nowMs) : "No activity yet"}
                      </span>
                    </>
                  );
                })()}
              </div>
              <button
                type="button"
                onClick={(e) => {
                  e.preventDefault();
                  e.stopPropagation();
                  setChatTarget(a);
                }}
                className="shrink-0 rounded border border-[var(--accent)]/40 bg-[var(--surface-2)] px-2 py-0.5 text-[10px] text-[var(--accent)] transition hover:bg-[var(--accent)]/10"
                aria-label={`Talk to ${a.display_name ?? a.role}`}
              >
                talk
              </button>
            </div>
          </Link>
        ))}
      </div>

      {chatTarget && (
        <AgentChatPanel agent={chatTarget} onClose={() => setChatTarget(null)} />
      )}

      {filtered.length === 0 && (
        <div className="rounded border border-dashed border-[var(--line)] p-6 text-center text-xs text-[var(--text-muted)]">
          No agents match these filters.
        </div>
      )}
    </div>
  );
}
