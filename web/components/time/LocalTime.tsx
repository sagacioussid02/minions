"use client";

import { useEffect, useState } from "react";
import {
  formatLocalDate,
  formatLocalDateTime,
  formatLocalTime,
} from "@/lib/time-format";

/**
 * A standalone timestamp, rendered in the viewer's local timezone.
 *
 * The gate is the point: the server's zone is not the viewer's, so any
 * timestamp formatted during SSR paints the wrong wall-clock time and
 * then flips when hydration re-renders it locally (the "16:48" →
 * "23:48" reload flip). Here the server pass and the first client pass
 * both render an empty <time> element — they always agree — and the
 * formatted local time appears once, after mount, in the viewer's zone
 * with its abbreviation ("Dec 18, 4:48 PM MST").
 */
export function LocalTime({
  iso,
  variant = "datetime",
  seconds = false,
  year = false,
  className,
}: {
  /** ISO string, or epoch milliseconds. */
  iso: string | number | null | undefined;
  variant?: "datetime" | "time" | "date" | "weekday-date";
  seconds?: boolean;
  year?: boolean;
  className?: string;
}) {
  const [mounted, setMounted] = useState(false);
  useEffect(() => setMounted(true), []);

  let text = "";
  if (mounted && iso !== null && iso !== undefined && iso !== "") {
    if (variant === "time") text = formatLocalTime(iso, { seconds });
    else if (variant === "date") text = formatLocalDate(iso, { year });
    else if (variant === "weekday-date") text = formatLocalDate(iso, { weekday: true });
    else text = formatLocalDateTime(iso, { seconds, year });
  }

  const dateTime =
    typeof iso === "string"
      ? iso
      : typeof iso === "number" && Number.isFinite(iso)
        ? new Date(iso).toISOString()
        : undefined;

  return (
    <time dateTime={dateTime} className={className}>
      {text}
    </time>
  );
}
