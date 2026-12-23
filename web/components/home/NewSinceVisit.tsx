"use client";

import { useEffect } from "react";
import { useQuery } from "@tanstack/react-query";
import { River } from "@/components/river/River";
import { activitySince, LAST_VISIT_KEY } from "@/lib/lively-home";
import type { ActivityEvent } from "@/lib/schemas";

type EventsResponse = { events: ActivityEvent[] };

async function fetchEvents(): Promise<EventsResponse> {
  const r = await fetch("/api/events?limit=200&window_minutes=1440", { cache: "no-store" });
  if (!r.ok) throw new Error("events fetch failed");
  return r.json();
}

/**
 * Records this visit as the watermark for the next one: localStorage is
 * the record, and a cookie mirror lets the next server render compute the
 * digest from it. Renders nothing.
 */
export function VisitMarker() {
  useEffect(() => {
    const now = new Date().toISOString();
    try {
      window.localStorage.setItem(LAST_VISIT_KEY, now);
    } catch {
      // Private mode / storage off: the cookie below still carries it.
    }
    const maxAge = 60 * 60 * 24 * 365;
    document.cookie = `${LAST_VISIT_KEY}=${encodeURIComponent(now)}; path=/hq; max-age=${maxAge}; SameSite=Lax`;
  }, []);
  return null;
}

/**
 * The activity feed, with a "new since your last visit" banner (#347
 * Phase 1; live count since Phase 2). The watermark lives in localStorage
 * — there is no server-side visit record — so it is per-browser, and the
 * digest heading says so.
 *
 * The banner count and the River read the same ["events", "live"] query
 * (one fetch, shared with the River's own poll), so the count updates as
 * new events land and always agrees with what the feed shows. Events
 * newer than the watermark are also highlighted inside the feed itself.
 */
export function NewSinceVisit({
  initial,
  cutoffIso,
  firstVisit,
  agentNames,
}: {
  initial: ActivityEvent[];
  /** The same resolved timestamp as the digest, including first-visit fallback. */
  cutoffIso: string;
  firstVisit: boolean;
  /** Role/agent id → display name, forwarded to the feed's run rows. */
  agentNames?: Record<string, string>;
}) {
  const { data } = useQuery({
    queryKey: ["events", "live"],
    queryFn: fetchEvents,
    initialData: { events: initial },
    refetchInterval: 30_000,
  });
  const events = data?.events ?? initial;
  const newEvents = activitySince(events, cutoffIso);
  const newCount = newEvents.length;
  const highlightIds = new Set(newEvents.map((e) => e.id));

  return (
    <>
      {newCount > 0 && (
        <div
          role="status"
          className="mb-2 rounded-md border border-[var(--accent)]/50 bg-[var(--accent)]/10 px-3 py-1.5 text-xs text-[var(--text-primary)]"
        >
          {newCount} new event{newCount === 1 ? "" : "s"} {firstVisit ? "in the last 24 hours" : "since your last visit"} in this feed — recent entries appear below.
        </div>
      )}
      <River initial={initial} highlightIds={highlightIds} agentNames={agentNames} />
    </>
  );
}
