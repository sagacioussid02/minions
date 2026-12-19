/**
 * The ONE place HQ formats an absolute timestamp for display.
 *
 * Before this module, every surface rolled its own: Meetings and the
 * schedule helpers hardcoded UTC ("Dec 18, 09:54 UTC"), several components
 * called `toLocaleString()` with no zone (server-local on the SSR pass,
 * browser-local after hydration — the same instant painted "23:48" on one
 * load and "16:48" on the next), and the River/Replay used date-fns in
 * whatever zone the runtime happened to be in, with no zone label at all.
 *
 * Rules:
 * - No explicit `timeZone` is ever passed: the format follows the runtime's
 *   local zone, which in the browser is the VIEWER's zone.
 * - The zone abbreviation is always shown for times ("4:48 PM MST"), so a
 *   rendered time is never ambiguous about which zone it is in.
 * - Standalone timestamps in components should render through
 *   `components/time/LocalTime`, which gates on mount so the server pass
 *   and the first client pass agree (both paint nothing) and the local
 *   time appears exactly once, in the viewer's zone.
 *
 * Relative displays ("2h ago", "in 30 minutes") are durations, not
 * timestamps; they are zone-free by construction and live elsewhere.
 */

export type TimeInput = Date | string | number | null | undefined;

function toDate(input: TimeInput): Date | null {
  if (input === null || input === undefined || input === "") return null;
  const d = input instanceof Date ? input : new Date(input);
  return Number.isNaN(d.getTime()) ? null : d;
}

/** "Dec 18, 4:48 PM MST" — date + time, viewer's zone, abbreviation shown. */
export function formatLocalDateTime(
  input: TimeInput,
  opts: { year?: boolean; seconds?: boolean } = {},
): string {
  const d = toDate(input);
  if (!d) return "";
  return new Intl.DateTimeFormat("en-US", {
    month: "short",
    day: "numeric",
    ...(opts.year ? { year: "numeric" } : {}),
    hour: "numeric",
    minute: "2-digit",
    ...(opts.seconds ? { second: "2-digit" } : {}),
    timeZoneName: "short",
  }).format(d);
}

/** "4:48 PM MST" — time of day, viewer's zone, abbreviation shown. */
export function formatLocalTime(
  input: TimeInput,
  opts: { seconds?: boolean } = {},
): string {
  const d = toDate(input);
  if (!d) return "";
  return new Intl.DateTimeFormat("en-US", {
    hour: "numeric",
    minute: "2-digit",
    ...(opts.seconds ? { second: "2-digit" } : {}),
    timeZoneName: "short",
  }).format(d);
}

/** "Dec 18", or "Thu, Dec 18" with `weekday`. Date-only: no zone label,
 *  because a bare calendar date carries no time to disambiguate — but it
 *  IS the viewer's local calendar date for the instant. */
export function formatLocalDate(
  input: TimeInput,
  opts: { weekday?: boolean; year?: boolean } = {},
): string {
  const d = toDate(input);
  if (!d) return "";
  return new Intl.DateTimeFormat("en-US", {
    ...(opts.weekday ? { weekday: "short" } : {}),
    month: "short",
    day: "numeric",
    ...(opts.year ? { year: "numeric" } : {}),
  }).format(d);
}
