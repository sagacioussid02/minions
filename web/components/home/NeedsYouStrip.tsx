import Link from "next/link";
import { approvalHref } from "@/lib/decisions-inbox";
import { describe } from "@/lib/activity-renderer";
import { emailFailingLine, failureHref, questionsLine, type NeedsYou } from "@/lib/needs-you";
import type { CostSummary } from "@/lib/schemas";
import type { SiteTile } from "@/lib/sentry";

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
 * Home's top strip (#243): what needs the owner, above the fold, in one row:
 * approvals, the latest failure, the next scheduled run, spend vs cap. Above
 * them, while a platform incident touches this workspace, what isn't working
 * (self-healing-ops D8).
 */
export function NeedsYouStrip({
  data,
  cost,
  site = null,
  questionsHref = "/hq/decisions#questions",
}: {
  data: NeedsYou;
  cost: CostSummary;
  site?: SiteTile | null;
  /** Where the questions inbox is for this viewer (#287). */
  questionsHref?: string;
}) {
  const failure = data.latestFailure;
  const platform = data.platform ?? [];
  const spendFrac = cost.week_cap_usd > 0 ? cost.week_to_date_usd / cost.week_cap_usd : 0;
  return (
    <section
      id="needs-you"
      aria-label="Needs you"
      className={`grid grid-cols-1 gap-3 md:grid-cols-2 ${site ? "xl:grid-cols-6" : "xl:grid-cols-5"}`}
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
          <ul className="flex flex-col gap-1">
            {data.pending.map((p) => (
              <li key={p.decision_id} className="truncate">
                <Link
                  href={approvalHref(p)}
                  className="hover:text-[var(--accent)]"
                  title={p.summary}
                >
                  {p.summary}
                </Link>
              </li>
            ))}
            {data.pendingTotal > data.pending.length && (
              <li className="text-xs text-[var(--text-muted)]">
                <Link href="/hq/sprint" className="hover:text-[var(--accent)]">
                  +{data.pendingTotal - data.pending.length} more on the Sprint board
                </Link>
              </li>
            )}
          </ul>
        )}
      </Tile>

      <Tile
        label="Questions for you"
        tone={(data.questions?.highRisk ?? 0) > 0 ? "danger" : (data.questions?.total ?? 0) > 0 ? "attention" : "muted"}
      >
        {data.questions && questionsLine(data.questions) ? (
          <Link href={questionsHref} className="block hover:text-[var(--accent)]">
            {questionsLine(data.questions)}
          </Link>
        ) : (
          <span className="text-[var(--text-muted)]">No questions waiting on you.</span>
        )}
      </Tile>

      <Tile label="Latest failure" tone={failure ? "danger" : "muted"}>
        {failure ? (
          <Link href={failureHref(failure)} className="block hover:text-[var(--accent)]" title={describe(failure)}>
            {clip(describe(failure), 140)}
          </Link>
        ) : (
          <span className="text-[var(--text-muted)]">No failures in the last 48 hours.</span>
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

      {site && (
        <Tile label="Your site" tone={site.tone}>
          <Link href="/hq/sentry" className="block hover:text-[var(--accent)]" title={site.detail ?? site.text}>
            <div className="truncate">{site.text}</div>
            {site.detail && (
              <div className="text-xs text-[var(--text-muted)]">{clip(site.detail, 110)}</div>
            )}
          </Link>
        </Tile>
      )}

      <Tile label="Spend this week" tone={spendFrac >= 0.9 ? "danger" : "muted"}>
        <span className="tabular-nums">${cost.week_to_date_usd.toFixed(2)}</span>
        <span className="text-[var(--text-muted)]"> of ${cost.week_cap_usd.toFixed(0)} cap</span>
      </Tile>
    </section>
  );
}
