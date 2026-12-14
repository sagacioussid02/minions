"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { Avatar } from "@/components/Avatar";
import { prettyRole } from "@/lib/roles";
import type { PresenceEntry } from "@/lib/lively-home";

const STATUS_WORD: Record<PresenceEntry["status"], string> = {
  running: "Working now",
  blocked: "Blocked",
  reviewing: "Reviewing",
  assigned: "Assigned",
  available: "Available",
};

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

function ago(iso: string | null, nowMs: number): string {
  if (!iso) return "no activity yet";
  const mins = Math.max(0, Math.floor((nowMs - new Date(iso).getTime()) / 60000));
  if (mins < 1) return "active just now";
  if (mins < 60) return `last active ${mins}m ago`;
  const h = Math.floor(mins / 60);
  return `last active ${h}h ago`;
}

/**
 * Who is doing what, right now (#347 Phase 1): one chip per active agent
 * from the presence answer listActiveAgents already computes. A running
 * agent's elapsed time ticks locally between the page's server renders —
 * the underlying status is the server's, the clock is arithmetic.
 */
export function PresenceStrip({ entries }: { entries: PresenceEntry[] }) {
  const [nowMs, setNowMs] = useState(() => Date.now());
  useEffect(() => {
    const t = setInterval(() => setNowMs(Date.now()), 1000);
    return () => clearInterval(t);
  }, []);

  if (entries.length === 0) return null;
  return (
    <section aria-label="Your crew right now" className="flex flex-wrap gap-2">
      {entries.map((e) => (
        <Link
          key={e.agentId}
          href="/hq/roster"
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
            <span className="max-w-64 truncate text-[11px] text-[var(--text-muted)]">
              {e.errored
                ? "Errored — see Crew for the error"
                : e.doing
                  ? `${STATUS_WORD[e.status]} · ${e.doing}`
                  : STATUS_WORD[e.status]}
              {e.startedAt && e.status === "running" && (
                <span className="tabular-nums"> · {elapsed(e.startedAt, nowMs)}</span>
              )}
              {!e.startedAt && <span> · {ago(e.lastEventAt, nowMs)}</span>}
            </span>
          </span>
        </Link>
      ))}
    </section>
  );
}
