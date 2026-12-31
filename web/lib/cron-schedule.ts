/**
 * Tiny cron-expression evaluator for the patterns the minions org actually
 * uses. NOT a general-purpose cron parser — only the forms below.
 *
 * Source of truth for what runs when (issue #201): the workflows'
 * `cron:` lines, mirrored in `src/minions/scheduled/workflow_schedules.json`
 * and `ritual_schedules.json`. `tests/test_workflow_schedules.py` fails CI if
 * either JSON drifts from its workflow, so HQ never shows a time no
 * workflow runs. Edit the JSON, never this table.
 *
 * Who a schedule runs for matters as much as when (`audience`):
 *   - "founder": runs from the private org repo, for the founder's own
 *     portfolio only (its sweeps never load tenant projects).
 *   - "tenants": runs from this repo, for every tenant.
 *
 * Supported field syntax:
 *   - literal:    "5"
 *   - wildcard:   "*"
 *   - every N:    star-slash-N  (e.g. star-slash-20 minutes, star-slash-6 hours)
 *   - list:       "15,45"
 *   - range:      "1-7"
 *
 * Day-of-month + day-of-week + month always wildcard or simple — we do not
 * combine restrictive DOM and DOW.
 */

import { formatLocalTime } from "./time-format";
import ritualSchedules from "../../src/minions/scheduled/ritual_schedules.json";
import workflowSchedules from "../../src/minions/scheduled/workflow_schedules.json";

export type MinionsCron =
  | "execute-approved"
  | "execute-expedited"
  | "job-runner"
  | "pr-followup"
  | "pr-review-loop"
  | "daily"
  | "weekly"
  | "friday"
  | "monthly"
  | "scrum"
  | "crew-heartbeat";

export type ScheduleAudience = "founder" | "tenants";

export type CronSchedule = {
  /** First cron line; most workflows have exactly one. */
  expr: string;
  /** Every cron line of the workflow. */
  exprs: string[];
  label: string;
  audience: ScheduleAudience;
};

type WorkflowEntry = { crons: string[]; label: string; audience: string };
type RitualEntry = { cron: string; label: string; audience: string };

function fromWorkflow(entry: WorkflowEntry): CronSchedule {
  return {
    expr: entry.crons[0],
    exprs: entry.crons,
    label: entry.label,
    audience: entry.audience as ScheduleAudience,
  };
}

function fromRitual(entry: RitualEntry): CronSchedule {
  return fromWorkflow({ crons: [entry.cron], label: entry.label, audience: entry.audience });
}

// UTC.
export const CRON_SCHEDULES: Record<MinionsCron, CronSchedule> = {
  "execute-approved": fromWorkflow(workflowSchedules.execute_approved),
  "execute-expedited": fromWorkflow(workflowSchedules.execute_expedited),
  "job-runner": fromWorkflow(workflowSchedules.dispatcher),
  "pr-followup": fromWorkflow(workflowSchedules.pr_followup),
  "pr-review-loop": fromWorkflow(workflowSchedules.pr_review_loop),
  "daily": fromWorkflow(workflowSchedules.daily),
  "weekly": fromRitual(ritualSchedules.weekly_planning),
  "friday": fromWorkflow(workflowSchedules.friday),
  "monthly": fromWorkflow(workflowSchedules.monthly),
  "scrum": fromRitual(ritualSchedules.scrum),
  "crew-heartbeat": fromWorkflow(workflowSchedules.crew_heartbeat),
};

/** Whether `schedule` ever runs for this viewer's workspace. */
export function runsFor(schedule: CronSchedule, viewerIsFounder: boolean): boolean {
  return schedule.audience === (viewerIsFounder ? "founder" : "tenants");
}

interface ParsedCron {
  minute: (m: number) => boolean;
  hour: (h: number) => boolean;
  dom: (d: number) => boolean;
  dow: (d: number) => boolean;  // 0 = Sun
}

function parseField(field: string, min: number): (n: number) => boolean {
  if (field === "*") return () => true;
  if (field.startsWith("*/")) {
    const step = Number(field.slice(2));
    return (n) => (n - min) % step === 0;
  }
  if (field.includes(",")) {
    const allowed = new Set(field.split(",").map(Number));
    return (n) => allowed.has(n);
  }
  if (field.includes("-")) {
    const [lo, hi] = field.split("-").map(Number);
    return (n) => n >= lo && n <= hi;
  }
  const exact = Number(field);
  return (n) => n === exact;
}

function parseCron(expr: string): ParsedCron {
  // Month field is intentionally skipped (elided slot) — this scheduler
  // does not constrain on month.
  const [m, h, dom, , dow] = expr.trim().split(/\s+/);
  return {
    minute: parseField(m, 0),
    hour: parseField(h, 0),
    dom: parseField(dom, 1),
    dow: parseField(dow, 0),
  };
}

/**
 * Next firing time (UTC) of `expr` strictly after `from` (default: now).
 * Returns null if no match found within 31 days (suggests a misconfigured
 * expression — caller can fall back to "scheduled" without a timestamp).
 */
export function nextCronTick(expr: string, from: Date = new Date()): Date | null {
  const parsed = parseCron(expr);
  const candidate = new Date(from.getTime());
  candidate.setUTCSeconds(0, 0);
  candidate.setUTCMinutes(candidate.getUTCMinutes() + 1);  // strictly after

  const cap = new Date(from.getTime() + 31 * 24 * 60 * 60 * 1000);
  while (candidate <= cap) {
    if (
      parsed.minute(candidate.getUTCMinutes()) &&
      parsed.hour(candidate.getUTCHours()) &&
      parsed.dom(candidate.getUTCDate()) &&
      parsed.dow(candidate.getUTCDay())
    ) {
      return candidate;
    }
    candidate.setUTCMinutes(candidate.getUTCMinutes() + 1);
  }
  return null;
}

/** Human-readable "in 2h 14m" / "in 9m" / "now". */
export function formatTimeUntil(target: Date, from: Date = new Date()): string {
  const diffMs = target.getTime() - from.getTime();
  if (diffMs <= 0) return "now";
  const totalMin = Math.round(diffMs / 60_000);
  if (totalMin < 60) return `in ${totalMin}m`;
  const hours = Math.floor(totalMin / 60);
  const mins = totalMin % 60;
  if (hours >= 24) {
    const days = Math.floor(hours / 24);
    const rem = hours % 24;
    return rem === 0 ? `in ${days}d` : `in ${days}d ${rem}h`;
  }
  return mins === 0 ? `in ${hours}h` : `in ${hours}h ${mins}m`;
}

const WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];

/** "2:15 PM MST (in 2h 14m)", or "Wed 2:15 PM MST (in 3d …)" past a day —
 * the format embedded in tooltips and footers. Local time via the shared
 * formatter (lib/time-format): the zone abbreviation travels with the
 * time, so the string means the same thing wherever it was rendered. */
export function describeNextRun(expr: string, from: Date = new Date()): string {
  const next = nextCronTick(expr, from);
  if (!next) return "schedule unknown";
  return describeTime(next, from);
}

/** Same format for a known time, e.g. a queued job's run_at. */
export function describeTime(next: Date, from: Date = new Date()): string {
  // A bare time is ambiguous once the run is more than a day out.
  const day =
    next.getTime() - from.getTime() >= 24 * 60 * 60 * 1000
      ? `${WEEKDAYS[next.getDay()]} `
      : "";
  return `${day}${formatLocalTime(next)} (${formatTimeUntil(next, from)})`;
}

/**
 * Next run of a schedule for this viewer, or a plain statement that it does
 * not run for their workspace. Never a time no workflow will execute.
 */
export function describeScheduleFor(
  schedule: CronSchedule,
  viewerIsFounder: boolean,
  from: Date = new Date(),
): string {
  if (!runsFor(schedule, viewerIsFounder)) return "not scheduled for this workspace";
  let soonest: { expr: string; at: number } | null = null;
  for (const expr of schedule.exprs) {
    const at = nextCronTick(expr, from)?.getTime();
    if (at !== undefined && (soonest === null || at < soonest.at)) soonest = { expr, at };
  }
  return soonest ? describeNextRun(soonest.expr, from) : "schedule unknown";
}

