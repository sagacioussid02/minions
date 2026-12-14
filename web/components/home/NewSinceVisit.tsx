"use client";

import { useEffect } from "react";
import { River } from "@/components/river/River";
import { LAST_VISIT_KEY } from "@/lib/lively-home";
import type { ActivityEvent } from "@/lib/schemas";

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
 * Phase 1). The watermark lives in localStorage — there is no server-side
 * visit record — so it is per-browser, and the digest heading says so.
 *
 * The River itself is untouched and renders exactly as before. The banner
 * count comes from digestSince()'s watermark over the same server-rendered
 * event list the River starts from, so the banner and the digest always
 * agree. (River groups events internally and exposes no per-row anchors,
 * so the marker is a banner above the feed, not a divider inside it.)
 */
export function NewSinceVisit({
  initial,
  watermarkEventId,
}: {
  initial: ActivityEvent[];
  /** From digestSince(): the newest event NOT counted as new, if any. */
  watermarkEventId: number | null;
}) {
  const newCount =
    watermarkEventId === null
      ? 0
      : initial.filter((e) => e.id > watermarkEventId).length;

  return (
    <>
      {newCount > 0 && (
        <div
          role="status"
          className="mb-2 rounded-md border border-[var(--accent)]/50 bg-[var(--accent)]/10 px-3 py-1.5 text-xs text-[var(--text-primary)]"
        >
          {newCount} new event{newCount === 1 ? "" : "s"} since your last visit — the
          newest are at the top of the feed below.
        </div>
      )}
      <River initial={initial} />
    </>
  );
}
