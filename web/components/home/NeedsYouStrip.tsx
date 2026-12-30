import Link from "next/link";
import { describe } from "@/lib/activity-renderer";
import { emailFailingLine, failureHref, questionsLine, type NeedsYou } from "@/lib/needs-you";

/** Cut at a word boundary, never mid-word (#244). */
export function clip(text: string, max: number): string {
  if (text.length <= max) return text;
  const cut = text.slice(0, max);
  const lastSpace = cut.lastIndexOf(" ");
  return `${(lastSpace > max * 0.6 ? cut.slice(0, lastSpace) : cut).trimEnd()}…`;
}

function Tile({
  label,
  children,
  tone = "muted",
}: {
  label: string;
  children: React.ReactNode;
  tone?: "muted" | "attention" | "danger";
}) {
  const border =
    tone === "danger"
      ? "border-[var(--state-danger)]/50"
      : tone === "attention"
        ? "border-[var(--accent)]/60"
        : "border-[var(--line)]";
  return (
    <div className={`flex min-w-0 flex-col gap-1 rounded-xl border ${border} bg-[var(--bg-surface)] p-3`}>
      <div className="text-[10px] font-medium uppercase tracking-wider text-[var(--text-muted)]">{label}</div>
      <div className="min-w-0 text-sm text-[var(--text-primary)]">{children}</div>
    </div>
  );
}

/**
 * What needs the owner (#243), in one row: approvals (a link to the pinned
 * card), questions, the latest failure, the next scheduled run. Spend and site
 * health are the sidebar's numbers and are not repeated here. Above
 * them, while a platform incident touches this workspace, what isn't working
 * (self-healing-ops D8).
 */
export function NeedsYouStrip({
  data,
  questionsHref = "/hq/decisions#questions",
  prApprovalLine,
}: {
  data: NeedsYou;
  /** Where the questions inbox is for this viewer (#287). */
  questionsHref?: string;
  /** Shared summary from the same confirmed-open PR set as the PRs page. */
  prApprovalLine?: string;
}) {
  const failure = data.latestFailure;
  const platform = data.platform ?? [];
  return (
    <section
      id="needs-you"
      aria-label="Needs you"
      className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-4"
    >
      {platform.length > 0 && (
        <div
          role="status"
          className="col-span-full flex flex-col gap-1 rounded-xl border border-[var(--line)] bg-[var(--bg-surface)] p-3 text-sm"
        >
          {platform.map((note) => (
            <div
              key={note.text}
              className={
                note.tone === "danger"
                  ? "text-[var(--state-danger)]"
                  : note.tone === "watch"
                    ? "text-[var(--state-warn)]"
                    : "text-[var(--state-success)]"
              }
            >
              {note.tone === "danger" ? "▲ " : note.tone === "watch" ? "● " : "✓ "}
              {note.text}
            </div>
          ))}
        </div>
      )}

      {data.emailFailing && (
        <div
          role="alert"
          data-email-failing
          className="col-span-full rounded-xl border border-[var(--state-danger)]/45 bg-[var(--state-danger)]/10 p-3 text-sm text-[var(--text-primary)]"
        >
          <Link href="/hq/decisions" className="hover:text-[var(--accent)]">
            ▲ {emailFailingLine(data.emailFailing)}
          </Link>
          {data.emailFailing.detail && (
            <div className="mt-1 break-words text-xs text-[var(--text-muted)]">{data.emailFailing.detail}</div>
          )}
        </div>
      )}

      <Tile label="Waiting on your approval" tone={data.pendingTotal > 0 ? "attention" : "muted"}>
        {data.pendingTotal === 0 ? (
          <span className="text-[var(--text-muted)]">Nothing waiting on you.</span>
        ) : (
          <Link href="#pending-decision" className="block hover:text-[var(--accent)]">
            {data.pendingTotal} waiting: review at the top ↑
          </Link>
        )}
      </Tile>

      <Tile
        label="Questions for you"
        tone={
          (data.questions?.highRisk ?? 0) > 0
            ? "danger"
            : (data.questions?.total ?? 0) + (data.questions?.mergeRequests ?? 0) > 0
              ? "attention"
              : "muted"
        }
      >
        {data.questions && questionsLine(data.questions) ? (
          <Link href={questionsHref} className="block hover:text-[var(--accent)]">
            {questionsLine(data.questions)}
          </Link>
        ) : (
          <span className="text-[var(--text-muted)]">No questions waiting on you.</span>
        )}
        {prApprovalLine !== undefined && (
          <Link href="/hq/prs" className="mt-1 block text-xs text-[var(--text-muted)] hover:text-[var(--accent)]">
            {prApprovalLine}. Recheck GitHub before merging.
          </Link>
        )}
      </Tile>

      <Tile label="Latest failure" tone={failure ? "danger" : "muted"}>
        {failure ? (
          <Link href={failureHref(failure)} className="block hover:text-[var(--accent)]" title={describe(failure)}>
            {clip(describe(failure), 140)}
          </Link>
        ) : (
          <span className="text-[var(--text-muted)]">
            {data.settledFailures
              ? `No open failures. ${data.settledFailures} owner-email failure${data.settledFailures === 1 ? " was" : "s were"} logged in the last 48 hours and settled when you decided the proposal.`
              : "No unrecovered failures in the last 48 hours."}
          </span>
        )}
      </Tile>

      <Tile label="Next scheduled run">
        {data.nextRun ? (
          <>
            <div className="truncate">{data.nextRun.label}</div>
            <div className="text-xs text-[var(--text-muted)]">{data.nextRun.when}</div>
          </>
        ) : (
          <span className="text-[var(--text-muted)]">Nothing scheduled right now.</span>
        )}
      </Tile>
    </section>
  );
}
