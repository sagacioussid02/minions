import { formatDistanceToNowStrict } from "date-fns";
import { jobNote, type JobRow } from "@/lib/job-queries";
import { jobStatusLabel } from "@/lib/humanize";

const KIND_LABEL: Record<string, string> = {
  weekly_planning: "Sprint planning",
  scrum: "Scrum",
  execute_approved: "Engineer run",
  pr_sync: "PR sync",
};

const STATUS_STYLE: Record<JobRow["status"], string> = {
  pending: "bg-[var(--bg-surface)] text-[var(--text-muted)]",
  running: "bg-emerald-500/15 text-emerald-600",
  succeeded: "bg-[var(--state-success)]/15 text-[var(--state-success)]",
  dead: "bg-[var(--state-danger)]/15 text-[var(--state-danger)]",
};

function statusLabel(j: JobRow): string {
  return jobStatusLabel(j.status, j.last_error);
}

/**
 * The tenant's job history (epic #212, WS5): what ran, what's next, and why
 * anything failed. A dead job stays pinned at the top with its error until
 * a later run of the same job succeeds, so a failure is never only in SQL.
 */
export function JobsPanel({ jobs, now = new Date() }: { jobs: JobRow[]; now?: Date }) {
  return (
    <section id="jobs" aria-label="Jobs" className="flex scroll-mt-16 flex-col gap-2">
      <h2 className="text-xs uppercase tracking-wider text-[var(--text-muted)]">Jobs</h2>
      {jobs.length === 0 ? (
        <p className="text-sm text-[var(--text-muted)]">No jobs have run for this workspace yet.</p>
      ) : (
        <ul className="divide-y divide-[var(--line)] rounded-xl border border-[var(--line)] bg-[var(--bg-surface)]">
          {jobs.map((j) => {
            const note = jobNote(j);
            const label = statusLabel(j);
            const when = new Date(j.status === "succeeded" || j.status === "dead" ? (j.finished_at ?? j.run_at) : j.run_at);
            const relative =
              when.getTime() > now.getTime()
                ? `in ${formatDistanceToNowStrict(when)}`
                : `${formatDistanceToNowStrict(when)} ago`;
            return (
              <li
                key={j.id}
                data-job-status={label}
                className={`flex flex-col gap-1 px-3 py-2 text-xs ${
                  j.pinned ? "border-l-2 border-[var(--state-danger)] bg-[var(--state-danger)]/5" : ""
                }`}
              >
                <div className="flex flex-wrap items-center gap-2">
                  <span
                    className={`rounded px-1.5 py-0.5 text-[10px] font-medium uppercase tracking-wider ${
                      label === "retrying" ? "bg-[var(--state-warn)]/15 text-[var(--state-warn)]" : STATUS_STYLE[j.status]
                    }`}
                  >
                    {label}
                  </span>
                  <span className="font-medium text-[var(--text-primary)]">{KIND_LABEL[j.kind] ?? j.kind}</span>
                  {j.project && <span className="text-[var(--text-muted)]">{j.project}</span>}
                  <span className="ml-auto text-[var(--text-muted)]" title={when.toISOString()}>
                    {relative}
                  </span>
                  <span className="text-[var(--text-muted)]">
                    try {j.attempts}/{j.max_attempts}
                  </span>
                </div>
                {note &&
                  (note.isError ? (
                    // #244: a sentence first; the raw exception behind "details".
                    <div className="text-[var(--state-danger)]">
                      <p className="break-words">{note.text}</p>
                      <details className="text-[10px] text-[var(--text-muted)]">
                        <summary className="cursor-pointer select-none">
                          details{note.kind ? ` · ${note.kind}` : ""}
                        </summary>
                        <pre className="mt-1 whitespace-pre-wrap break-words">{j.last_error}</pre>
                      </details>
                    </div>
                  ) : (
                    <p className="text-[var(--text-muted)]">{note.text}</p>
                  ))}
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
