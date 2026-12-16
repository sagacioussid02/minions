/**
 * Coming up (openspec coming-up, task 1): what the crew does next and what
 * waits on the owner, from records the system already keeps.
 *
 * Two rules hold everywhere here:
 * - A time comes from a record (a pending job, a question's `decide_at`, a
 *   decision's `proceed_after` or `created_at`, a manifest's consent expiry)
 *   or from the drift-tested cron schedule. Never an estimate for work.
 * - A deadline is shown only when something enforces it for this workspace.
 *   Proposal timeouts and default-yes go-aheads are enforced by the founder's
 *   daily cron only, so a tenant sees "Waiting on you since …" instead.
 *
 * `buildUpcoming` is pure and tested in scripts/upcoming-test.cjs;
 * `loadUpcoming` is the one read.
 */

import { CRON_SCHEDULES, nextCronTick, runsFor, type MinionsCron } from "./cron-schedule";

export type UpcomingItem = {
  id: string;
  kind: "ritual" | "check" | "deadline" | "overdue" | "waiting";
  title: string;
  project: string | null; // null: every project (the founder's schedule)
  at: string | null; // ISO; null only for "waiting" items
  who: "owner" | "crew";
  /** What follows, as a fixed sentence: never a model output or an ETA. */
  next: string | null;
  /** Where the time comes from, for the hover text. */
  source: string;
  href: string | null;
  every?: string; // recurring checks only
};

export type UpcomingResult = {
  items: UpcomingItem[]; // in order, inside the horizon
  later: number; // items past the horizon, counted rather than hidden
};

// ---------- inputs (rows as read)

export type JobInput = { kind: string; project: string | null; run_at: string; status: string };
export type QuestionInput = {
  id: string;
  project: string;
  question: string;
  status: string;
  risk: string | null;
  asked_at: string | null;
  decide_at: string | null;
  nudges_sent: number;
};
export type DecisionInput = {
  id: string;
  project: string;
  summary: string;
  created_at: string;
  proceed_after: string | null;
  sprint_number: number | null;
};
export type ConsentInput = { project: string; expires_at: string | null; active: boolean };

export type UpcomingInput = {
  founder: boolean;
  jobs: JobInput[];
  questions: QuestionInput[];
  decisions: DecisionInput[];
  consents: ConsentInput[];
};

// ---------- fixed vocabulary

const HOUR = 3_600_000;
const MINUTE = 60_000;
/** A pending job this late has not run when it should have. */
export const OVERDUE_AFTER_MS = 15 * MINUTE;
/** Pending proposals time out after this (approval/service.py DEFAULT_TIMEOUT_HOURS). */
export const PROPOSAL_TIMEOUT_HOURS = 72;
/** Question reminders after the ask (questions/sweep.py `nudges`). */
export const QUESTION_NUDGES_HOURS = [24, 72];

/** One-off crew runs: what they are and what follows. */
const RITUAL: Record<string, { title: string; next: string | null; href: string | null }> = {
  weekly_planning: { title: "Sprint planning", next: "A sprint proposal for you to approve", href: "/hq/sprint" },
  scrum: { title: "Standup", next: "Standup notes in Meetings", href: "/hq/meetings" },
  execute_approved: { title: "Engineer starts approved work", next: "A pull request", href: "/hq/sprint" },
  war_room_replan: { title: "War room replanning", next: "A revised plan", href: "/hq/sprint" },
  po_judgment: { title: "The crew decides an unanswered question", next: "A decision you can override", href: null },
};

/** Recurring checks, collapsed to one row per kind and project. */
const CHECK: Record<string, { title: string; every: string }> = {
  site_sentry: { title: "Site checks", every: "every 10 minutes" },
  pr_review: { title: "PR review passes", every: "about every hour while PRs are open" },
  pr_sync: { title: "PR status sync", every: "about every hour while PRs are open" },
  initiative: { title: "The crew looks for new work", every: "about once a day" },
};

/** The founder's schedule: cron-driven, org-wide. */
const FOUNDER_RITUALS: Array<[MinionsCron, string, string | null, string | null]> = [
  ["weekly", "Sprint planning", "Sprint proposals for you to approve", "/hq/sprint"],
  ["scrum", "Standup", "Standup notes in Meetings", "/hq/meetings"],
  ["friday", "Friday digest", "A summary email of the week", null],
  ["monthly", "Monthly portfolio review", "The portfolio review in Meetings", "/hq/meetings"],
];
const FOUNDER_CHECKS: Array<[MinionsCron, string]> = [
  ["pr-review-loop", "PR review passes"],
  ["pr-followup", "PR follow-ups (CI fixes, review comments)"],
  ["daily", "Daily check (timeouts, digest)"],
];

// ---------- pure

function nextOf(key: MinionsCron, now: Date): Date | null {
  const s = CRON_SCHEDULES[key];
  if (!runsFor(s, true)) return null;
  return (
    s.exprs
      .map((e) => nextCronTick(e, now))
      .filter((d): d is Date => d !== null)
      .sort((a, b) => a.getTime() - b.getTime())[0] ?? null
  );
}

/** The founder's daily check is the only enforcer of proposal timeouts and default-yes. */
function nextDailyCheckAfter(t: Date): Date | null {
  return nextOf("daily", t);
}

function ms(iso: string | null): number {
  return iso ? Date.parse(iso) : NaN;
}

function ago(diff: number): string {
  if (diff < HOUR) return `${Math.max(1, Math.round(diff / MINUTE))}m`;
  if (diff < 48 * HOUR) return `${Math.round(diff / HOUR)}h`;
  return `${Math.round(diff / (24 * HOUR))}d`;
}

const LIVE_QUESTION = new Set(["open", "asked", "escalated"]);

export function buildUpcoming(input: UpcomingInput, now: Date, horizonDays: number): UpcomingResult {
  const t = now.getTime();
  const all: UpcomingItem[] = [];

  // Crew runs from the queue (tenants; the founder's live in the cron schedule).
  const checks = new Map<string, UpcomingItem>();
  for (const j of input.jobs) {
    if (j.status !== "pending" && j.status !== "running") continue;
    const at = ms(j.run_at);
    if (!Number.isFinite(at)) continue;
    const check = CHECK[j.kind];
    const ritual = RITUAL[j.kind];
    const label = check?.title ?? ritual?.title ?? j.kind.replace(/_/g, " ");
    if (j.status === "pending" && t - at > OVERDUE_AFTER_MS) {
      all.push({
        id: `overdue:${j.kind}:${j.project ?? ""}:${j.run_at}`,
        kind: "overdue",
        title: `${label} was due ${ago(t - at)} ago and hasn't run`,
        project: j.project,
        at: j.run_at,
        who: "crew",
        next: null,
        source: "the job queue",
        href: "/hq/jobs",
      });
      continue;
    }
    if (check) {
      const key = `${j.kind}:${j.project ?? ""}`;
      const prev = checks.get(key);
      if (!prev || ms(prev.at) > at) {
        checks.set(key, {
          id: `check:${key}`,
          kind: "check",
          title: j.status === "running" ? `${check.title}: running now` : check.title,
          project: j.project,
          at: j.run_at,
          who: "crew",
          next: null,
          source: "the job queue",
          href: null,
          every: check.every,
        });
      }
      continue;
    }
    all.push({
      id: `ritual:${j.kind}:${j.project ?? ""}:${j.run_at}`,
      kind: "ritual",
      title: j.status === "running" ? `${label}: running now` : label,
      project: j.project,
      at: j.run_at,
      who: "crew",
      next: ritual?.next ?? null,
      source: "the job queue",
      href: ritual?.href ?? null,
    });
  }
  all.push(...checks.values());

  if (input.founder) {
    for (const [key, title, next, href] of FOUNDER_RITUALS) {
      const at = nextOf(key, now);
      if (at) {
        all.push({
          id: `cron:${key}`,
          kind: "ritual",
          title,
          project: null,
          at: at.toISOString(),
          who: "crew",
          next,
          source: "the org repo's cron schedule",
          href,
        });
      }
    }
    for (const [key, title] of FOUNDER_CHECKS) {
      const at = nextOf(key, now);
      if (at) {
        all.push({
          id: `cron:${key}`,
          kind: "check",
          title,
          project: null,
          at: at.toISOString(),
          who: "crew",
          next: null,
          source: "the org repo's cron schedule",
          href: null,
          every: "on the org repo's schedule",
        });
      }
    }
  }

  // Questions: enforced by the question sweep, which also stamps asked_at.
  // A question it has not asked yet has no clock running.
  for (const q of input.questions) {
    if (!LIVE_QUESTION.has(q.status) || !q.asked_at) continue;
    const decideAt = ms(q.decide_at);
    if (Number.isFinite(decideAt) && decideAt > t) {
      const high = q.risk === "high";
      all.push({
        id: `question:${q.id}`,
        kind: "deadline",
        title: high ? `Closes if you don't answer: ${q.question}` : `The crew decides without you: ${q.question}`,
        project: q.project,
        at: new Date(decideAt).toISOString(),
        who: "owner",
        next: high ? "The question closes and you are told" : "The crew decides; you can override it",
        source: "the question's deadline",
        href: "/hq/crew#questions",
      });
    }
    const askedAt = ms(q.asked_at);
    const nudge = QUESTION_NUDGES_HOURS[q.nudges_sent];
    if (nudge !== undefined && Number.isFinite(askedAt) && askedAt + nudge * HOUR > t) {
      all.push({
        id: `nudge:${q.id}:${q.nudges_sent}`,
        kind: "deadline",
        title: `Reminder about: ${q.question}`,
        project: q.project,
        at: new Date(askedAt + nudge * HOUR).toISOString(),
        who: "owner",
        next: "An email reminder",
        source: "the question sweep's reminder schedule",
        href: "/hq/crew#questions",
      });
    }
  }

  // Pending proposals. Only the founder's daily check times them out or lets
  // a default-yes item go ahead; for anyone else they simply wait.
  for (const d of input.decisions) {
    const created = ms(d.created_at);
    const label = d.sprint_number !== null ? `Sprint ${d.sprint_number} proposal` : d.summary;
    const proceed = ms(d.proceed_after);
    if (input.founder && Number.isFinite(proceed)) {
      const check = nextDailyCheckAfter(new Date(proceed));
      all.push({
        id: `proceed:${d.id}`,
        kind: "deadline",
        title: `Goes ahead unless you say no: ${label}`,
        project: d.project,
        at: (check ?? new Date(proceed)).toISOString(),
        who: "owner",
        next: "The crew starts it",
        source: `default-yes after ${new Date(proceed).toISOString().slice(0, 16)} UTC, at the next daily check`,
        href: "/hq/decisions",
      });
      continue;
    }
    if (input.founder && Number.isFinite(created)) {
      const due = new Date(created + PROPOSAL_TIMEOUT_HOURS * HOUR);
      const check = nextDailyCheckAfter(due);
      all.push({
        id: `timeout:${d.id}`,
        kind: "deadline",
        title: `Answer before it times out: ${label}`,
        project: d.project,
        at: (check ?? due).toISOString(),
        who: "owner",
        next: "It is closed as timed out",
        source: `${PROPOSAL_TIMEOUT_HOURS} h after it was proposed, at the next daily check`,
        href: "/hq/decisions",
      });
      continue;
    }
    all.push({
      id: `waiting:${d.id}`,
      kind: "waiting",
      title: `Waiting on you: ${label}`,
      project: d.project,
      at: null,
      who: "owner",
      next: null,
      source: Number.isFinite(created) ? `proposed ${ago(t - created)} ago` : "the decision record",
      href: "/hq/decisions",
    });
  }

  for (const c of input.consents) {
    const exp = ms(c.expires_at);
    if (!c.active || !Number.isFinite(exp) || exp <= t) continue;
    all.push({
      id: `consent:${c.project}`,
      kind: "deadline",
      title: "Your autonomy consent ends",
      project: c.project,
      at: new Date(exp).toISOString(),
      who: "owner",
      next: "The crew goes back to review-only until you renew it",
      source: "the consent you gave",
      href: "/hq#autonomy",
    });
  }

  return orderAndCut(all, t, horizonDays);
}

const RANK: Record<UpcomingItem["kind"], number> = { deadline: 0, overdue: 1, ritual: 2, check: 2, waiting: 3 };

function orderAndCut(all: UpcomingItem[], t: number, horizonDays: number): UpcomingResult {
  const end = t + horizonDays * 24 * HOUR;
  const inside: UpcomingItem[] = [];
  let later = 0;
  for (const i of all) {
    if (i.at !== null && i.kind !== "overdue" && ms(i.at) > end) later += 1;
    else inside.push(i);
  }
  inside.sort((a, b) => {
    const r = RANK[a.kind] - RANK[b.kind];
    if (r !== 0) return r;
    if (a.kind === "waiting") return a.source.localeCompare(b.source) || a.id.localeCompare(b.id);
    return ms(a.at) - ms(b.at) || a.id.localeCompare(b.id);
  });
  return { items: inside, later };
}

/** Cap a list for the Home card, counting what it leaves out. */
export function capItems(r: UpcomingResult, max: number): UpcomingResult {
  if (r.items.length <= max) return r;
  return { items: r.items.slice(0, max), later: r.later + (r.items.length - max) };
}

// ---------- the one read

type Sql = (strings: TemplateStringsArray, ...values: unknown[]) => Promise<unknown>;
const iso = (v: unknown): string | null => (v === null || v === undefined ? null : v instanceof Date ? v.toISOString() : String(v));

export async function loadUpcoming(
  db: Sql,
  tenant: { tenant_id: string; founder: boolean },
  now: Date = new Date(),
  horizonDays = 7,
): Promise<UpcomingResult | null> {
  const tid = tenant.tenant_id;
  try {
    const [jobs, questions, decisions, projects] = await Promise.all([
      db`
        SELECT kind, project, run_at, status FROM jobs
        WHERE tenant_id = ${tid}::uuid AND status IN ('pending', 'running')
      ` as Promise<Array<{ kind: string; project: string | null; run_at: unknown; status: string }>>,
      db`
        SELECT id::text AS id, project, status, payload FROM questions
        WHERE tenant_id = ${tid} AND status IN ('open', 'asked', 'escalated')
      ` as Promise<Array<{ id: string; project: string; status: string; payload: Record<string, unknown> | null }>>,
      db`
        SELECT id::text AS id, project, created_at, sprint_number, payload FROM decisions
        WHERE tenant_id = ${tid} AND status = 'pending'
          AND COALESCE(payload->>'summary', '') NOT LIKE '%[DRY RUN]%'
      ` as Promise<
        Array<{ id: string; project: string; created_at: unknown; sprint_number: number | null; payload: Record<string, unknown> | null }>
      >,
      db`
        SELECT COALESCE(manifest_json->>'name', project) AS name,
               manifest_json->>'autonomy_consented_at' AS consented,
               manifest_json->>'autonomy_expires_at' AS expires,
               manifest_json->>'autonomy_paused' AS paused
        FROM tenant_projects WHERE tenant_id = ${tid}
      ` as Promise<Array<{ name: string; consented: string | null; expires: string | null; paused: string | null }>>,
    ]);
    const str = (p: Record<string, unknown> | null, k: string) =>
      p && typeof p[k] === "string" && p[k] ? (p[k] as string) : null;
    return buildUpcoming(
      {
        founder: tenant.founder,
        jobs: jobs.map((j) => ({ ...j, run_at: iso(j.run_at) ?? "" })),
        questions: questions.map((q) => ({
          id: q.id,
          project: q.project,
          status: q.status,
          question: str(q.payload, "question") ?? "a question from the crew",
          risk: str(q.payload, "risk"),
          asked_at: str(q.payload, "asked_at"),
          decide_at: str(q.payload, "decide_at"),
          nudges_sent: Number(q.payload?.nudges_sent ?? 0) || 0,
        })),
        decisions: decisions.map((d) => ({
          id: d.id,
          project: d.project,
          summary: str(d.payload, "summary") ?? "A proposal",
          created_at: iso(d.created_at) ?? "",
          proceed_after: str(d.payload, "proceed_after"),
          sprint_number: d.sprint_number,
        })),
        consents: projects.map((p) => ({
          project: p.name,
          expires_at: p.expires,
          active: p.consented !== null && p.paused !== "true",
        })),
      },
      now,
      horizonDays,
    );
  } catch (err) {
    console.error("[upcoming]", err);
    return null; // the card says it could not load, never an empty schedule
  }
}
