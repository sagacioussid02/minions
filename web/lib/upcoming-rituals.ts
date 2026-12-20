/**
 * What the crew does next (#287): the upcoming planning and scrum rituals,
 * one row per project, from the data HQ already has — no new collection.
 *
 * Every tenant — the founder included (One Source of Truth PR 5
 * task 3) — reads the job queue's pending `weekly_planning` / `scrum`
 * rows (their real run_at), via `tenantRitualStates` — the same rows
 * the Crew banner reads. When nothing is queued, the row says why
 * (waiting on an approval, a sprint still in flight). The founder's
 * former JSON-based display (the org repo's committed cron schedule)
 * is gone: the founder is a tenant (design D7) and its rituals are
 * jobs like everyone else's; a founder project with no queued job
 * shows the honest "why" state instead of a schedule copied from a
 * committed file.
 */
import { formatLocalDateTime } from "./time-format";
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
  /** The one line shown: "Wed 7:00 AM MST (in 1d 2h)", "running now", "waiting on …". */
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

export async function loadUpcomingRituals(
  db: Sql,
  tenant: { tenant_id: string; founder: boolean },
  now: Date = new Date(),
): Promise<UpcomingRitual[]> {
  // PR 5 task 3: no founder special case — the founder tenant reads
  // the jobs queue with its own tenant_id, like every other tenant.
  void tenant.founder;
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

/** "Dec 9, 7:02 AM MST" — when a ritual ran, via the shared local
 * formatter (lib/time-format), like every other HQ time. */
export function formatRanAt(iso: string): string {
  return formatLocalDateTime(iso);
}
