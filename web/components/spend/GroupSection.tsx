import Link from "next/link";
import { LocalTime } from "@/components/time/LocalTime";
import type { TenantRunSpendGroup, TenantRunSpendLine, TenantSpendSnapshot } from "@/lib/runs";
import { stateLabel, type RunRow } from "@/lib/run-view";
import {
  hasUnattributed,
  sharedNameNote,
  unattributedLabel,
  unattributedMoney,
  usd,
} from "@/lib/unattributed";

// Moved from app/hq/spend/page.tsx (#784) so it can be rendered in tests;
// a Next.js page may only export the page and its config.

// The runs table's closed kind set (migration 0046), owner-worded. There
// is no "scrum" kind — the page shows the kind a run was recorded with.
const KIND_LABELS: Record<string, string> = {
  job: "Job",
  analysis: "Analysis",
  plan: "Planning",
  direction: "Direction",
  sprint_task: "Engineer task",
  pr: "Pull request",
  review: "Review",
  merge: "Merge",
  summary: "Summary",
  other: "Other",
};

// One signed cents policy for every amount (Dot #784 r2).
const money = usd;

export const groupName = (g: TenantRunSpendGroup): string => g.project ?? "No project recorded";

export function GroupSection({
  group,
  limit,
}: {
  group: TenantRunSpendGroup;
  limit: TenantSpendSnapshot["sandbox_limits"][number] | undefined;
}) {
  return (
    <section className="rounded-xl border border-[var(--line)] bg-[var(--bg-elevated)] p-3">
      <div className="mb-2 flex flex-wrap items-baseline justify-between gap-x-3">
        <h2 className="text-base font-semibold text-[var(--text-primary)]">
          {groupName(group)}
        </h2>
        <div className="text-sm tabular-nums text-[var(--text-secondary)]">
          {money(group.total_usd)} recorded
          {limit !== undefined &&
            (limit.limit_usd === null || (limit.shared_projects ?? 1) > 1
              ? `, ${sharedNameNote(limit.shared_projects)}`
              : ` of ${money(limit.limit_usd)} lifetime sandbox limit`)}
        </div>
      </div>
      {group.runs.length === 0 && !hasUnattributed(group.unattributed_usd) ? (
        <p className="text-sm text-[var(--text-muted)]">No spend recorded.</p>
      ) : (
        <ul className="divide-y divide-[var(--line)]">
          {group.runs.map((line) => (
            <RunLine key={line.run_id} line={line} />
          ))}
          {hasUnattributed(group.unattributed_usd) && (
            <li className="flex flex-wrap items-baseline gap-x-3 py-1.5 text-sm">
              <span className="text-[var(--text-secondary)]">
                {unattributedLabel(group.unattributed_usd, "No run recorded")}
              </span>
              <span className="ml-auto tabular-nums text-[var(--text-primary)]">
                {unattributedMoney(group.unattributed_usd)}
              </span>
            </li>
          )}
        </ul>
      )}
    </section>
  );
}

export function RunLine({ line }: { line: TenantRunSpendLine }) {
  return (
    <li className="flex flex-wrap items-baseline gap-x-3 py-1.5 text-sm">
      <span className="w-36 shrink-0 text-xs text-[var(--text-muted)]">
        {line.at ? <LocalTime iso={line.at} /> : "unknown time"}
      </span>
      <span className="w-28 shrink-0 text-xs uppercase tracking-wide text-[var(--text-muted)]">
        {line.kind ? (KIND_LABELS[line.kind] ?? line.kind) : "—"}
      </span>
      <span className="min-w-0 flex-1">
        <Link
          href={`/hq/runs/${line.run_id}`}
          className="text-[var(--text-primary)] hover:underline"
        >
          {line.title || "Untitled run"}
        </Link>
        {line.state && (
          <span className="ml-2 text-xs text-[var(--text-muted)]">
            {stateLabel(line.state as RunRow["state"])}
          </span>
        )}
        {line.pr_url ? (
          <span className="ml-2 text-xs">
            <a
              href={line.pr_url}
              target="_blank"
              rel="noreferrer"
              className="text-[var(--accent)] hover:underline"
            >
              PR #{line.pr_number ?? "?"}
            </a>
            {line.pr_state && (
              <span className="ml-1 text-[var(--text-muted)]">
                · {line.pr_state}
              </span>
            )}
          </span>
        ) : line.pr_number ? (
          <span className="ml-2 text-xs text-[var(--text-muted)]">
            PR #{line.pr_number}
            {line.pr_state && ` · ${line.pr_state}`}
          </span>
        ) : null}
      </span>
      <span className="ml-auto tabular-nums text-[var(--text-primary)]">
        {money(line.cost_usd)}
      </span>
    </li>
  );
}
