/**
 * The affected tenant's view of an incident (openspec self-healing-ops D8).
 *
 * While a platform incident touches one of this tenant's projects, Home says
 * so in plain words: what isn't working, since when, and that we're on it.
 * After the incident resolves it reads as fixed for 24 hours, then goes.
 *
 * Built from this tenant's own incident_impacts rows only. The incident is
 * read for its status and nothing else: no incident id, signature, summary,
 * severity, raw error or other tenant ever reaches the note.
 */

import { formatLocalDateTime, formatLocalTime } from "./time-format";

type Sql = (strings: TemplateStringsArray, ...values: unknown[]) => Promise<unknown>;

export const FIXED_FOR_MS = 24 * 60 * 60 * 1000;
/** No failure for this long while the incident is still open: say so, rather
 * than "failing" about something that may already work again. */
export const QUIET_MS = 60 * 60 * 1000;

export type PlatformNote = { tone: "danger" | "watch" | "ok"; text: string };

export type ImpactRow = {
  incident: string; // used to group only, never shown
  kind: string;
  project: string | null;
  since: Date | string;
  until: Date | string;
  status: string;
  resolved_at: Date | string | null;
};

const KIND_LABEL: Record<string, string> = {
  weekly_planning: "sprint planning",
  scrum: "scrum",
  execute_approved: "engineer runs",
  pr_sync: "PR sync",
  site_sentry: "site checks",
};

const toDate = (v: Date | string): Date => (v instanceof Date ? v : new Date(v));

function when(d: Date, now: Date): string {
  // Same local calendar day → time alone; older → date + time. Both via
  // the shared local formatter (lib/time-format), abbreviation included.
  const sameDay =
    d.getFullYear() === now.getFullYear() &&
    d.getMonth() === now.getMonth() &&
    d.getDate() === now.getDate();
  return sameDay ? formatLocalTime(d) : formatLocalDateTime(d);
}

function joinWords(words: string[]): string {
  if (words.length <= 1) return words[0] ?? "";
  return `${words.slice(0, -1).join(", ")} and ${words[words.length - 1]}`;
}

function capitalize(s: string): string {
  return s.charAt(0).toUpperCase() + s.slice(1);
}

/** One sentence per (incident, project), newest trouble first. */
export function platformNotes(rows: ImpactRow[], now: Date = new Date()): PlatformNote[] {
  const groups = new Map<string, ImpactRow[]>();
  for (const r of rows) {
    const key = `${r.incident}\u0000${r.project ?? ""}`;
    groups.set(key, [...(groups.get(key) ?? []), r]);
  }
  const notes: { at: number; note: PlatformNote }[] = [];
  for (const group of groups.values()) {
    const first = group[0];
    const kinds = [...new Set(group.map((r) => KIND_LABEL[r.kind] ?? "background jobs"))].sort();
    const what = capitalize(joinWords(kinds));
    const target = first.project ? ` for ${first.project}` : "";
    const since = new Date(Math.min(...group.map((r) => toDate(r.since).getTime())));
    const plural = kinds.length > 1 || kinds[0].endsWith("s"); // "engineer runs", "site checks"
    const until = new Date(Math.max(...group.map((r) => toDate(r.until).getTime())));
    if (first.status !== "resolved" && now.getTime() - until.getTime() > QUIET_MS) {
      notes.push({
        at: since.getTime(),
        note: {
          tone: "watch",
          text: `${what}${target} failed from ${when(since, now)} to ${when(until, now)} and ${plural ? "have" : "has"} had no failures since. We're keeping an eye on it.`,
        },
      });
      continue;
    }
    if (first.status !== "resolved") {
      notes.push({
        at: since.getTime(),
        note: {
          tone: "danger",
          text: `${what}${target} ${plural ? "have" : "has"} been failing since ${when(since, now)}. We're on it.`,
        },
      });
      continue;
    }
    if (!first.resolved_at) continue;
    const resolved = toDate(first.resolved_at);
    if (now.getTime() - resolved.getTime() > FIXED_FOR_MS) continue;
    notes.push({
      at: resolved.getTime(),
      note: {
        tone: "ok",
        text: `Fixed: ${joinWords(kinds)}${target} ${plural ? "are" : "is"} working again (failing from ${when(since, now)} to ${when(until, now)}).`,
      },
    });
  }
  return notes.sort((a, b) => b.at - a.at).map((n) => n.note);
}

/** This tenant's open incidents, and those fixed in the last 24 h. */
export async function loadPlatformNotes(db: Sql, tenantId: string, now: Date = new Date()): Promise<PlatformNote[]> {
  const rows = (await db`
    SELECT x.incident_id::text AS incident, x.kind, NULLIF(x.project, '') AS project,
           x.first_seen AS since, x.last_seen AS until, i.status, i.resolved_at
    FROM incident_impacts x
    JOIN incidents i ON i.id = x.incident_id
    WHERE x.tenant_id = ${tenantId}::uuid
      AND (i.status <> 'resolved' OR i.resolved_at > ${new Date(now.getTime() - FIXED_FOR_MS)})
  `) as ImpactRow[];
  return platformNotes(rows, now);
}
