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
 * - Late work is shown from records too: a pending job past its time, a
 *   `ritual_missed` event the crew heartbeat wrote for the founder's planning
 *   and standup, and open PRs whose CI status has not been refreshed for
 *   longer than their sweep's cadence allows. A cron workflow with no run
 *   record (the PR sweeps themselves) is seen only through that last signal.
 *
 * `buildUpcoming` is pure and tested in scripts/upcoming-test.cjs;
 * `loadUpcoming` is the one read.
 */

import { CRON_SCHEDULES, nextCronTick, runsFor, type MinionsCron } from "./cron-schedule";
import { formatLocalDateTime } from "./time-format";
import { tenantRitualStates, type RitualState } from "./job-queries";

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
/** A `ritual_missed` event the crew heartbeat wrote and no later run has answered. */
export type MissedRitualInput = { project: string | null; label: string; expected_at: string };
/**
 * The open PRs the crew is still working on. `oldest_checked_at` is the stalest
 * `ci_last_checked_at` among them; `never_checked` counts those with none.
 */
export type PrSyncInput = { open: number; never_checked: number; oldest_checked_at: string | null };

export type UpcomingInput = {
  founder: boolean;
  jobs: JobInput[];
  planning?: RitualState[];
  questions: QuestionInput[];
  decisions: DecisionInput[];
  consents: ConsentInput[];
  missed?: MissedRitualInput[];
  prSync?: PrSyncInput | null;
};

// ---------- fixed vocabulary

const HOUR = 3_600_000;
const MINUTE = 60_000;
/** A pending job this late has not run when it should have. */
export const OVERDUE_AFTER_MS = 15 * MINUTE;
/** Pending proposals time out after this (approval/service.py DEFAULT_TIMEOUT_HOURS). */
export const PROPOSAL_TIMEOUT_HOURS = 72;
/**
 * Question reminders after the ask. These are the defaults of `nudges` in
 * questions/sweep.py, which MINIONS_QUESTION_NUDGE_HOURS can override; a test
 * (scripts/upcoming-test.cjs) fails if the Python defaults and these differ.
 */
export const QUESTION_NUDGES_HOURS = [24, 72];
/**
 * How stale an open PR's CI check may get before the sweep is called late: the
 * founder's PR sweeps run twice a week (a 4-day gap at most, plus slack); a
 * workspace's PR sync runs about hourly.
 */
export const PR_SYNC_STALE_MS = { founder: 4.5 * 24 * HOUR, tenant: 6 * HOUR };

/** One-off crew runs: what they are and what follows. */
const RITUAL: Record<string, { title: string; next: string | null; href: string | null }> = {
  dossier_analysis: { title: "Initial repo analysis", next: null, href: "/hq/crew#jobs" },
  weekly_planning: { title: "Sprint planning", next: "A sprint proposal for you to approve", href: "/hq/sprint" },
  scrum: { title: "Standup", next: "Standup notes in Meetings", href: "/hq/meetings" },
  execute_approved: { title: "Engineer starts approved work", next: "A pull request", href: "/hq/sprint" },
  war_room_replan: { title: "War room replanning", next: "A revised plan", href: "/hq/sprint" },
  po_judgment: { title: "The crew decides an unanswered question", next: "A decision you can override", href: null },
  progress_summary: { title: "The crew updates what changed", next: "New points on the project page", href: null },
};

/** Recurring checks, collapsed to one row per kind and project. */
const CHECK: Record<string, { title: string; every: string }> = {
  // A site_sentry job is also used for deployment discovery without a URL.
  // The pending job gives the next run, not evidence of active monitoring.
  site_sentry: { title: "Site checks", every: "every 10 minutes when monitoring; discovery every 6 hours otherwise" },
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
  // Use the same planning projection as Crew instead of presenting stale
  // weekly slots which the scheduler/worker cannot actually execute.
  const jobs = input.planning === undefined ? input.jobs : [
    ...input.jobs.filter((j) => j.kind !== "weekly_planning"),
    ...input.planning.flatMap((s): JobInput[] =>
      s.state === "scheduled" || s.state === "running"
        ? [{ kind: "weekly_planning", project: s.project, run_at: s.runAt,
             status: s.state === "scheduled" ? "pending" : "running" }]
        : [],
    ),
  ];
  for (const j of jobs) {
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
          href: j.kind === "site_sentry" ? "/hq/sentry" : null,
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
        href: input.founder ? "/admin#questions" : "/hq/decisions#questions",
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
        href: input.founder ? "/admin#questions" : "/hq/decisions#questions",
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
        source: `default-yes after ${formatLocalDateTime(proceed)}, at the next daily check`,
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

  // A ritual the crew heartbeat saw was due and never ran, and nothing has run since.
  for (const m of input.missed ?? []) {
    const exp = ms(m.expected_at);
    if (!Number.isFinite(exp)) continue;
    all.push({
      id: `missed:${m.label}:${m.project ?? ""}:${m.expected_at}`,
      kind: "overdue",
      title: `${m.label} was due ${ago(t - exp)} ago and hasn't run`,
      project: m.project,
      at: m.expected_at,
      who: "crew",
      next: null,
      source: "the crew heartbeat's missed-ritual record",
      href: "/hq/jobs",
    });
  }

  // The PR sweeps leave no run record of their own, but each one refreshes the
  // CI status of the open PRs it covers. A status older than the sweep's
  // cadence allows means the sweep has not been running.
  const sync = input.prSync;
  if (sync && sync.open > 0) {
    const limit = input.founder ? PR_SYNC_STALE_MS.founder : PR_SYNC_STALE_MS.tenant;
    const oldest = ms(sync.oldest_checked_at);
    if (Number.isFinite(oldest) && t - oldest > limit) {
      all.push({
        id: "overdue:pr-sync",
        kind: "overdue",
        title: `PR status has not been refreshed for ${ago(t - oldest)}`,
        project: null,
        at: new Date(oldest + limit).toISOString(),
        who: "crew",
        next: null,
        source: "the last CI check recorded on an open PR",
        href: "/hq/sprint",
      });
    } else if (sync.never_checked > 0 && !Number.isFinite(oldest)) {
      all.push({
        id: "overdue:pr-sync-never",
        kind: "overdue",
        title:
          sync.never_checked === 1
            ? "1 open PR has never had its CI status checked"
            : `${sync.never_checked} open PRs have never had their CI status checked`,
        project: null,
        at: now.toISOString(),
        who: "crew",
        next: null,
        source: "the open PRs' CI check record",
        href: "/hq/sprint",
      });
    }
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
    const [jobs, questions, decisions, projects, missed, sync, planning] = await Promise.all([
      db`
        SELECT kind, project, run_at, status FROM jobs
        WHERE tenant_id = ${tid}::uuid AND status IN ('pending', 'running')
          AND kind <> 'weekly_planning'
      ` as Promise<Array<{ kind: string; project: string | null; run_at: unknown; status: string }>>,
      db`
        SELECT id::text AS id, project, status, payload FROM questions
        WHERE tenant_id = ${tid} AND status IN ('open', 'asked', 'escalated')
          AND NOT (COALESCE(payload->>'target_role', '') = 'principal_engineer'
            AND payload->>'escalated_at' IS NULL
            AND COALESCE(payload->>'authority', '') NOT IN ('cto', 'owner'))
      ` as Promise<Array<{ id: string; project: string; status: string; payload: Record<string, unknown> | null }>>,
      db`
        SELECT id::text AS id, project, created_at, sprint_number, payload FROM decisions
        WHERE tenant_id = ${tid} AND status = 'pending'
          AND COALESCE(payload->>'summary', '') NOT LIKE '%[DRY RUN]%'
      ` as Promise<
        Array<{ id: string; project: string; created_at: unknown; sprint_number: number | null; payload: Record<string, unknown> | null }>
      >,
      db`
        SELECT COALESCE(tp.manifest_json->>'name', tp.project) AS name,
               CASE WHEN ps.version IS NOT NULL
                    THEN ps.settings->'permissions'->'consent'->>'consented_at'
                    ELSE tp.manifest_json->>'autonomy_consented_at' END AS consented,
               CASE WHEN ps.version IS NOT NULL
                    THEN ps.settings->'permissions'->'consent'->>'expires_at'
                    ELSE tp.manifest_json->>'autonomy_expires_at' END AS expires,
               CASE WHEN ps.version IS NOT NULL
                    THEN ps.settings->'permissions'->'consent'->>'paused'
                    ELSE tp.manifest_json->>'autonomy_paused' END AS paused
        FROM tenant_projects tp
        LEFT JOIN project_settings ps
          ON ps.tenant_id = ${tid}::uuid
         AND ps.project = COALESCE(tp.manifest_json->>'name', tp.project)
        WHERE tp.tenant_id = ${tid}
      ` as Promise<Array<{ name: string; consented: string | null; expires: string | null; paused: string | null }>>,
      db`
        SELECT m.project, m.payload->>'label' AS label, m.payload->>'expected_at' AS expected_at
        FROM activity_log m
        WHERE m.tenant_id = ${tid} AND m.event = 'ritual_missed' AND m.ts > NOW() - INTERVAL '14 days'
          AND NOT EXISTS (
            SELECT 1 FROM activity_log r
            WHERE r.tenant_id = ${tid} AND r.project = m.project
              AND r.event = CASE m.payload->>'ritual' WHEN 'scrum' THEN 'scrum_created' ELSE 'sprint_planned' END
              AND r.ts > (m.payload->>'expected_at')::timestamptz)
        ORDER BY m.ts DESC LIMIT 10
      ` as Promise<Array<{ project: string | null; label: string | null; expected_at: string | null }>>,
      db`
        SELECT COUNT(*)::int AS open,
               COUNT(*) FILTER (WHERE payload->>'ci_last_checked_at' IS NULL)::int AS never_checked,
               MIN((payload->>'ci_last_checked_at')::timestamptz) AS oldest
        FROM engineer_runs
        WHERE tenant_id = ${tid} AND pr_state = 'open' AND pr_url IS NOT NULL
          AND payload->>'merge_blocked_reason' IS NULL
          AND payload->>'human_handoff_posted_at' IS NULL
      ` as Promise<Array<{ open: number; never_checked: number; oldest: unknown }>>,
      tenantRitualStates(db, tid, "weekly_planning"),
    ]);
    const str = (p: Record<string, unknown> | null, k: string) =>
      p && typeof p[k] === "string" && p[k] ? (p[k] as string) : null;
    return buildUpcoming(
      {
        founder: tenant.founder,
        planning,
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
        missed: missed
          .filter((m) => m.expected_at)
          .map((m) => ({ project: m.project, label: m.label ?? "A scheduled run", expected_at: m.expected_at as string })),
        prSync: sync[0]
          ? { open: Number(sync[0].open), never_checked: Number(sync[0].never_checked), oldest_checked_at: iso(sync[0].oldest) }
          : null,
      },
      now,
      horizonDays,
    );
  } catch (err) {
    console.error("[upcoming]", err);
    return null; // the card says it could not load, never an empty schedule
  }
}
