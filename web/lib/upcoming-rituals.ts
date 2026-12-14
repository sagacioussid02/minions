/**
 * What the crew does next (#287): the upcoming planning and scrum rituals,
 * one row per project, from the data HQ already has — no new collection.
 *
 * Tenants: the job queue's pending `weekly_planning` / `scrum` rows (their
 * real run_at), via `tenantRitualStates` — the same rows the Crew banner
 * reads. When nothing is queued, the row says why (waiting on an approval,
 * a sprint still in flight). Founder: the org repo's drift-tested cron
 * schedule (#201); its rituals are not per-project jobs.
 */
import { CRON_SCHEDULES, describeScheduleFor, describeTime, nextCronTick } from "./cron-schedule";
import { describeRitualState, tenantRitualStates, type RitualKind, type RitualState } from "./job-queries";

type Sql = (strings: TemplateStringsArray, ...values: unknown[]) => Promise<unknown>;

export const RITUAL_LABEL: Record<RitualKind, string> = {
  weekly_planning: "Sprint planning",
  scrum: "Scrum",
};

export type UpcomingRitual = {
  kind: RitualKind;
  label: string;
  /** null for the founder's org-wide schedule. */
  project: string | null;
  /** When it runs, as an ISO time, or null when nothing is queued. */
  runAt: string | null;
  /** The one line shown: "Wed 14:00 UTC (in 1d 2h)", "running now", "waiting on …". */
  when: string;
  state: RitualState["state"] | "scheduled";
};

/** Queued runs first, soonest first; then the ones waiting on something. */
function order(a: UpcomingRitual, b: UpcomingRitual): number {
  if (a.runAt && b.runAt) return new Date(a.runAt).getTime() - new Date(b.runAt).getTime();
  if (a.runAt) return -1;
  if (b.runAt) return 1;
  return (a.project ?? "").localeCompare(b.project ?? "") || a.label.localeCompare(b.label);
}

export function upcomingFromStates(
  byKind: Array<{ kind: RitualKind; states: RitualState[] }>,
  now: Date = new Date(),
): UpcomingRitual[] {
  const rows: UpcomingRitual[] = [];
  for (const { kind, states } of byKind) {
    for (const s of states) {
      rows.push({
        kind,
        label: RITUAL_LABEL[kind],
        project: s.project,
        runAt: s.state === "scheduled" || s.state === "running" ? s.runAt : null,
        when: describeRitualState(s, now),
        state: s.state,
      });
    }
  }
  return rows.sort(order);
}

export function founderUpcoming(now: Date = new Date()): UpcomingRitual[] {
  const rows: UpcomingRitual[] = (
    [
      ["weekly_planning", CRON_SCHEDULES.weekly],
      ["scrum", CRON_SCHEDULES.scrum],
    ] as const
  ).map(([kind, schedule]) => {
    const next = schedule.exprs
      .map((e) => nextCronTick(e, now))
      .filter((d): d is Date => d !== null)
      .sort((a, b) => a.getTime() - b.getTime())[0];
    return {
      kind,
      label: RITUAL_LABEL[kind],
      project: null,
      runAt: next ? next.toISOString() : null,
      when: next ? describeTime(next, now) : describeScheduleFor(schedule, true, now),
      state: "scheduled",
    };
  });
  return rows.sort(order);
}

export async function loadUpcomingRituals(
  db: Sql,
  tenant: { tenant_id: string; founder: boolean },
  now: Date = new Date(),
): Promise<UpcomingRitual[]> {
  if (tenant.founder) return founderUpcoming(now);
  const [planning, scrum] = await Promise.all([
    tenantRitualStates(db, tenant.tenant_id, "weekly_planning"),
    tenantRitualStates(db, tenant.tenant_id, "scrum"),
  ]);
  return upcomingFromStates(
    [
      { kind: "weekly_planning", states: planning },
      { kind: "scrum", states: scrum },
    ],
    now,
  );
}

/** "Dec 9, 14:02 UTC" — when a ritual ran. UTC like every other HQ time. */
export function formatRanAt(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  const month = d.toLocaleString("en-US", { month: "short", timeZone: "UTC" });
  const hh = String(d.getUTCHours()).padStart(2, "0");
  const mm = String(d.getUTCMinutes()).padStart(2, "0");
  return `${month} ${d.getUTCDate()}, ${hh}:${mm} UTC`;
}
