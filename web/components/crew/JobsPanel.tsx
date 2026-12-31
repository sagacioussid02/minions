"use client";

import { useState } from "react";
import { formatDistanceStrict } from "date-fns";
import {
  groupJobs,
  jobNote,
  jobStatusCounts,
  jobStatusKey,
  nextRun,
  type JobGroup,
  type JobRow,
} from "@/lib/job-queries";
import { JOB_STATUS_LABEL } from "@/lib/error-presentation";

/**
 * #800: the Jobs counts and list leave out routine site checks whose job ran
 * cleanly (pending, running or finished without a job error), so a passing
 * check never moves the total. A deploy check and a site check whose job
 * failed are shown. A site that is down is a health result, not a job
 * failure, and is reported on the Sentry page.
 */
export const ROUTINE_SITE_CHECKS_NOTE =
  "Routine site checks are counted only when the check job fails; site health is on Sentry.";

const KIND_LABEL: Record<string, string> = {
  weekly_planning: "Sprint planning",
  scrum: "Scrum",
  execute_approved: "Engineer run",
  pr_sync: "PR sync",
  site_sentry: "Site check",
  po_judgment: "PO judgment",
  war_room_replan: "War room re-plan",
};

const STATUS_STYLE: Record<JobRow["status"], string> = {
  pending: "bg-[var(--bg-surface)] text-[var(--text-muted)]",
  running: "bg-emerald-500/15 text-emerald-600",
  succeeded: "bg-[var(--state-success)]/15 text-[var(--state-success)]",
  dead: "bg-[var(--state-danger)]/15 text-[var(--state-danger)]",
};

const FILTERS: Array<{ key: string; label: string }> = [
  { key: "all", label: "All" },
  { key: "dead", label: "Failed" },
  { key: "recovered", label: "Recovered" },
  { key: "retrying", label: "Retrying" },
  { key: "running", label: "Running" },
  { key: "pending", label: "Pending" },
  { key: "email_failed", label: "Email failed" },
  { key: "succeeded", label: "Succeeded" },
];

/** Machine hook for tests/tooling: the raw status, with retrying and recovered split out. */
export function statusKey(j: JobRow): string {
  return jobStatusKey(j);
}

/** The one visible vocabulary (#244): a dead job reads "Failed" everywhere. */
function statusLabel(j: JobRow): string {
  if (j.status === "pending" && j.last_error) return "Retrying";
  if (j.status === "dead" && j.recovered_at) return "Failed · recovered";
  if (statusKey(j) === "email_failed") return "Succeeded · email failed";
  return JOB_STATUS_LABEL[j.status];
}

function ago(iso: string, now: Date): string {
  const when = new Date(iso);
  return when.getTime() > now.getTime()
    ? `in ${formatDistanceStrict(when, now)}`
    : `${formatDistanceStrict(when, now)} ago`;
}

/**
 * #266: a failure the job has since recovered from says so on its own row,
 * so it can't be read as a live failure without opening the group.
 */
function RecoveredNote({ j, now }: { j: JobRow; now: Date }) {
  if (!(j.status === "dead" && j.recovered_at)) return null;
  return (
    <span
      data-job-recovered-at={j.recovered_at}
      className="rounded bg-[var(--state-success)]/15 px-1.5 py-0.5 text-[10px] text-[var(--state-success)]"
      title={j.recovered_at}
    >
      succeeded since · {ago(j.recovered_at, now)}
    </span>
  );
}

function noteClass(j: JobRow, isError: boolean): string {
  if (!isError) return "text-[var(--text-muted)]";
  // A recovered failure's error is history: keep it readable, not alarming.
  return j.recovered_at ? "text-[var(--text-muted)]" : "text-[var(--state-danger)]";
}

function relative(j: JobRow, now: Date): { text: string; iso: string } {
  const when = new Date(
    j.status === "succeeded" || j.status === "dead" ? (j.finished_at ?? j.run_at) : j.run_at,
  );
  return {
    text:
      when.getTime() > now.getTime()
        ? `in ${formatDistanceStrict(when, now)}`
        : `${formatDistanceStrict(when, now)} ago`,
    iso: when.toISOString(),
  };
}

function StatusBadge({ j }: { j: JobRow }) {
  return (
    <span
      className={`rounded px-1.5 py-0.5 text-[10px] font-medium uppercase tracking-wider ${
        statusKey(j) === "retrying" || statusKey(j) === "email_failed"
          ? "bg-[var(--state-warn)]/15 text-[var(--state-warn)]"
          : statusKey(j) === "recovered"
            ? "bg-[var(--bg-canvas)] text-[var(--text-muted)]"
            : STATUS_STYLE[j.status]
      }`}
    >
      {statusLabel(j)}
    </span>
  );
}

function JobLine({ j, now, blocked }: { j: JobRow; now: Date; blocked?: string }) {
  const note = jobNote(j);
  const when = relative(j, now);
  return (
    <li
      data-job-status={statusKey(j)}
      className={`flex flex-col gap-1 px-3 py-2 text-xs ${
        j.pinned ? "border-l-2 border-[var(--state-danger)] bg-[var(--state-danger)]/5" : ""
      }`}
    >
      <div className="flex flex-wrap items-center gap-2">
        <StatusBadge j={j} />
        <span className="font-medium text-[var(--text-primary)]">{KIND_LABEL[j.kind] ?? j.kind}</span>
        {j.project && <span className="text-[var(--text-muted)]">{j.project}</span>}
        <RecoveredNote j={j} now={now} />
        <span className="ml-auto text-[var(--text-muted)]" title={blocked ? undefined : when.iso}>
          {blocked ?? (j.status === "dead" ? `failed ${when.text}` : when.text)}
        </span>
        <span className="text-[var(--text-muted)]">
          try {j.attempts}/{j.max_attempts}
        </span>
      </div>
      {note &&
        (note.isError ? (
          <details className={noteClass(j, true)}>
            <summary className="cursor-pointer whitespace-pre-wrap break-words">{note.text}</summary>
            {note.truncated && note.detail && (
              <pre className="mt-1 whitespace-pre-wrap break-words text-[10px]">{note.detail}</pre>
            )}
          </details>
        ) : (
          <p className="text-[var(--text-muted)]">{note.text}</p>
        ))}
    </li>
  );
}

function JobGroupLine({ g, now, blocked }: { g: JobGroup; now: Date; blocked?: string }) {
  if (g.count === 1) return <JobLine j={g.latest} now={now} blocked={blocked} />;
  const when = relative(g.latest, now);
  const note = jobNote(g.latest);
  return (
    <li
      data-job-status={statusKey(g.latest)}
      data-job-count={g.count}
      className={`px-3 py-2 text-xs ${
        g.pinned ? "border-l-2 border-[var(--state-danger)] bg-[var(--state-danger)]/5" : ""
      }`}
    >
      <details>
        <summary className="flex cursor-pointer flex-col gap-1">
          <span className="flex flex-wrap items-center gap-2">
            <StatusBadge j={g.latest} />
            <span className="font-medium text-[var(--text-primary)]">
              {KIND_LABEL[g.kind] ?? g.kind}
            </span>
            {g.project && <span className="text-[var(--text-muted)]">{g.project}</span>}
            <span className="rounded bg-[var(--bg-canvas)] px-1.5 py-0.5 text-[10px] text-[var(--text-muted)]">
              ×{g.count} runs
            </span>
            <RecoveredNote j={g.latest} now={now} />
            <span className="ml-auto text-[var(--text-muted)]" title={when.iso}>
              {g.status === "dead" ? `last failed ${when.text}` : `latest ${when.text}`}
            </span>
          </span>
          {note && (
            <span className={noteClass(g.latest, note.isError)}>
              {note.text}
            </span>
          )}
        </summary>
        <ul className="mt-1 divide-y divide-[var(--line)] border-t border-[var(--line)]">
          {g.members.map((j) => {
            const w = relative(j, now);
            return (
              <li key={j.id} className="flex flex-wrap items-center gap-2 py-1 text-[11px] text-[var(--text-muted)]">
                <span title={w.iso}>{w.text}</span>
                <span>
                  try {j.attempts}/{j.max_attempts}
                </span>
                <span className="font-mono text-[10px]">{j.id.slice(0, 8)}</span>
              </li>
            );
          })}
        </ul>
        {note?.isError && note.truncated && note.detail && (
          <pre className={`mt-1 whitespace-pre-wrap break-words text-[10px] ${noteClass(g.latest, true)}`}>
            {note.detail}
          </pre>
        )}
      </details>
    </li>
  );
}

/**
 * The tenant's job history (epic #212, WS5): what ran, what's next, and why
 * anything failed. Repeated runs of the same job with the same outcome
 * collapse into one counted group (#245), the next scheduled run is pinned
 * at the top, and a dead job stays pinned until a later run of the same
 * job succeeds — a failure is never only in SQL. Once it has, the failure
 * stays listed as "Failed · recovered" with when it succeeded since, and
 * leaves the Failed count (#266).
 *
 * The list is all active jobs plus recent history (including pinned dead
 * jobs); the header counts are the whole queue's, from jobQueueCounts, when the caller
 * provides them (RCA-2 R6) — counting the window labelled window counts
 * as totals, and they flapped between loads.
 */
export function JobsPanel({
  jobs, now = new Date(), planningWait = {}, counts: queueCounts,
}: {
  jobs: JobRow[];
  now?: Date;
  planningWait?: Record<string, string>;
  counts?: Record<string, number>;
}) {
  const [filter, setFilter] = useState("all");
  const counts = queueCounts ?? jobStatusCounts(jobs);
  const blocked = (j: JobRow) =>
    j.kind === "weekly_planning" && j.status === "pending" && j.project
      ? planningWait[j.project]
      : undefined;
  const upcoming = nextRun(jobs.filter((j) => !blocked(j)));
  const showBanner = upcoming !== null && (filter === "all" || statusKey(upcoming) === filter);
  // The banner surfaces the next run at the top; its row stays in the
  // list too — a retrying next run carries an error that must remain
  // visible in the record, not only in the summary strip.
  const visible = jobs.filter((j) => filter === "all" || statusKey(j) === filter);
  const groups = groupJobs(visible);

  return (
    <section id="jobs" aria-label="Jobs" className="flex scroll-mt-16 flex-col gap-2">
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="text-xs uppercase tracking-wider text-[var(--text-muted)]">Jobs</h2>
        {/* RCA-2 R6: the list below is active jobs plus recent history; the counts in
            the filter header are the whole queue's. Say which is which. */}
        <span className="text-[10px] text-[var(--text-muted)]">active + recent history</span>
        {/* #800: what the counts and the list leave out, said where they are read. */}
        <span className="text-[10px] text-[var(--text-muted)]" data-testid="jobs-scope">
          {ROUTINE_SITE_CHECKS_NOTE}
        </span>
        <div className="ml-auto flex flex-wrap gap-1" role="group" aria-label="Filter jobs by status">
          {FILTERS.filter((f) => f.key === "all" || (counts[f.key] ?? 0) > 0).map((f) => (
            <button
              key={f.key}
              type="button"
              onClick={() => setFilter(f.key)}
              aria-pressed={filter === f.key}
              className={`rounded-full border px-2 py-0.5 text-[10px] ${
                filter === f.key
                  ? "border-[var(--accent)]/60 text-[var(--text-primary)]"
                  : "border-[var(--line)] text-[var(--text-muted)] hover:text-[var(--text-primary)]"
              }`}
            >
              {f.label} {counts[f.key] ?? 0}
            </button>
          ))}
        </div>
      </div>
      {jobs.length === 0 ? (
        <p className="text-sm text-[var(--text-muted)]">
          No matching jobs yet. Routine site checks are left out unless the check job itself failed.
        </p>
      ) : (
        <>
          {showBanner && upcoming && (
            <div className="rounded-xl border border-[var(--accent)]/40 bg-[var(--accent)]/5 px-3 py-2 text-xs">
              <span className="font-medium text-[var(--text-primary)]">Next run: </span>
              <span className="text-[var(--text-muted)]">
                {KIND_LABEL[upcoming.kind] ?? upcoming.kind}
                {upcoming.project ? ` · ${upcoming.project}` : ""} · {relative(upcoming, now).text}
              </span>
            </div>
          )}
          {groups.length === 0 ? (
            <p className="text-sm text-[var(--text-muted)]">
              {(counts[filter] ?? 0) > 0
                ? "No jobs with this status in the visible history."
                : "No jobs with this status."}
            </p>
          ) : (
            <ul className="divide-y divide-[var(--line)] rounded-xl border border-[var(--line)] bg-[var(--bg-surface)]">
              {groups.map((g) => (
                <JobGroupLine key={g.key} g={g} now={now} blocked={blocked(g.latest)} />
              ))}
            </ul>
          )}
        </>
      )}
    </section>
  );
}

