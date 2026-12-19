/**
 * The Schedule page's views of the Coming up list (openspec coming-up, task 3):
 * an agenda grouped by day and a two-week grid. Pure; the data is the loader's
 * (`lib/upcoming.ts`), so this page cannot disagree with the Home card.
 * Days are the viewer's LOCAL calendar days, like every time on the card:
 * an item belongs to the day it falls on where the viewer is.
 */

import type { UpcomingItem } from "./upcoming";

export type DayGroup = { key: string; label: string; items: UpcomingItem[] };

export type AgendaGroups = {
  overdue: UpcomingItem[];
  days: DayGroup[]; // days that have something, in order
  waiting: UpcomingItem[]; // pending, no time
};

const WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const DAY_MS = 86_400_000;

/** Local midnight at the start of the calendar day containing `ms`. */
function localDay(ms: number): number {
  const d = new Date(ms);
  d.setHours(0, 0, 0, 0);
  return d.getTime();
}

/** The local calendar day after the one starting at `dayMs` (DST-safe:
 *  calendar arithmetic, not +24h). */
function nextLocalDay(dayMs: number): number {
  const d = new Date(dayMs);
  d.setDate(d.getDate() + 1);
  return d.getTime();
}

export function dayKey(ms: number): string {
  const d = new Date(ms);
  const mm = String(d.getMonth() + 1).padStart(2, "0");
  const dd = String(d.getDate()).padStart(2, "0");
  return `${d.getFullYear()}-${mm}-${dd}`;
}

/** "Today", "Tomorrow", or "Fri Dec 18". */
export function dayLabel(dayMs: number, nowMs: number): string {
  const diff = Math.round((dayMs - localDay(nowMs)) / DAY_MS);
  const d = new Date(dayMs);
  const date = `${WEEKDAYS[d.getDay()]} ${MONTHS[d.getMonth()]} ${d.getDate()}`;
  if (diff === 0) return `Today · ${date}`;
  if (diff === 1) return `Tomorrow · ${date}`;
  return date;
}

/** The projects the list mentions, for the filter. Items for every project stay in any filter. */
export function projectsOf(items: UpcomingItem[]): string[] {
  return Array.from(new Set(items.map((i) => i.project).filter((p): p is string => !!p))).sort();
}

export function filterProject(items: UpcomingItem[], project: string | null): UpcomingItem[] {
  if (!project) return items;
  return items.filter((i) => i.project === project || i.project === null);
}

const time = (i: UpcomingItem): number => (i.at ? Date.parse(i.at) : Number.POSITIVE_INFINITY);

export function agenda(items: UpcomingItem[], nowMs: number): AgendaGroups {
  const overdue = items.filter((i) => i.kind === "overdue").sort((a, b) => time(a) - time(b));
  const waiting = items.filter((i) => i.kind === "waiting");
  const timed = items.filter((i) => i.kind !== "overdue" && i.kind !== "waiting" && i.at);
  const byDay = new Map<number, UpcomingItem[]>();
  for (const i of timed) {
    const d = localDay(Date.parse(i.at as string));
    byDay.set(d, [...(byDay.get(d) ?? []), i]);
  }
  const days = Array.from(byDay.keys())
    .sort((a, b) => a - b)
    .map((d) => ({
      key: dayKey(d),
      label: dayLabel(d, nowMs),
      // Owner items first inside a day, then by time.
      items: (byDay.get(d) as UpcomingItem[]).sort(
        (a, b) => Number(b.who === "owner") - Number(a.who === "owner") || time(a) - time(b) || a.id.localeCompare(b.id),
      ),
    }));
  return { overdue, days, waiting };
}

export type GridDay = { key: string; label: string; today: boolean; items: UpcomingItem[] };

/** `days` consecutive local days from today, including empty ones. Late and waiting items stay out of the grid. */
export function weekGrid(items: UpcomingItem[], nowMs: number, days = 14): GridDay[] {
  const out: GridDay[] = [];
  let d = localDay(nowMs);
  for (let n = 0; n < days; n += 1) {
    const dd = new Date(d);
    out.push({
      key: dayKey(d),
      label: `${WEEKDAYS[dd.getDay()]} ${dd.getDate()}`,
      today: n === 0,
      items: [],
    });
    d = nextLocalDay(d);
  }
  for (const i of items) {
    if (i.kind === "overdue" || i.kind === "waiting" || !i.at) continue;
    const cell = out.find((g) => g.key === dayKey(Date.parse(i.at as string)));
    if (cell) cell.items.push(i);
  }
  for (const g of out) g.items.sort((a, b) => time(a) - time(b) || a.id.localeCompare(b.id));
  return out;
}

export type View = "agenda" | "week";

export function parseView(raw: string | string[] | undefined): View {
  return raw === "week" ? "week" : "agenda";
}

/** A filter value only counts if it names a project the list mentions. */
export function parseProject(raw: string | string[] | undefined, known: string[]): string | null {
  return typeof raw === "string" && known.includes(raw) ? raw : null;
}

export function scheduleHref(view: View, project: string | null): string {
  const q = new URLSearchParams();
  if (view !== "agenda") q.set("view", view);
  if (project) q.set("project", project);
  const s = q.toString();
  return s ? `/hq/schedule?${s}` : "/hq/schedule";
}
