import Link from "next/link";
import { LocalTime } from "@/components/time/LocalTime";
import {
  spendDetailSnapshot,
  tenantLiveHolds,
  type LiveHolds,
  type TenantRunSpendGroup,
  type TenantRunSpendLine,
  type TenantSpendSnapshot,
} from "@/lib/runs";
import { stateLabel, type RunRow } from "@/lib/run-view";
import { getTenantId } from "@/lib/tenant";
import { hasUnattributed, unattributedLabel, unattributedMoney } from "@/lib/unattributed";

export const dynamic = "force-dynamic";
export const metadata = { title: "Spend detail" };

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

const money = (n: number): string => `$${n.toFixed(2)}`;

// #772: no ledger rows reads as what is known, never a plausible $0.00.
const LEDGER_HEADLINE = {
  no_activity: "No activity yet, so no spend has been recorded.",
  unverified: "No spend records; unverified. Work exists, but nothing shows that any of it was paid for.",
  missing: "Spend data missing for this tenant: billing was confirmed, but no spend was recorded.",
} as const;

const UNATTRIBUTED = "__unattributed";
const groupKey = (g: TenantRunSpendGroup): string => g.project ?? UNATTRIBUTED;
const groupName = (g: TenantRunSpendGroup): string => g.project ?? "Unattributed";

/**
 * Spend detail (#563): the Home spend card's totals, drilled down to the
 * runs that consumed them — per project, most expensive first, with the
 * PR each run produced when it has one. Same ledger as the card
 * (tenantSpendSnapshot), so the parts below sum to its totals; spend
 * with no run recorded shows as Unattributed.
 */
export default async function SpendDetailPage({
  searchParams,
}: {
  searchParams: Promise<{ project?: string }>;
}) {
  const sp = await searchParams;
  const tid = await getTenantId();
  // #772: headline and drill-down come from ONE read-only snapshot, so
  // they cannot disagree; live holds are a separate, labelled section.
  const [{ snapshot, detail }, holds] = await Promise.all([
    spendDetailSnapshot(tid),
    tenantLiveHolds(tid),
  ]);
  const limits = new Map(snapshot.sandbox_limits.map((l) => [l.project, l]));
  const selected = sp.project
    ? detail.groups.filter((g) => groupKey(g) === sp.project)
    : detail.groups;

  return (
    <main className="min-h-screen p-4">
      <div className="mx-auto max-w-5xl space-y-4">
        <section>
          <h1 className="mb-1 text-lg font-semibold text-[var(--text-primary)]">
            Spend detail
          </h1>
          {snapshot.ledger.status === "recorded" ? (
            <p className="text-sm text-[var(--text-muted)]">
              {money(snapshot.lifetime_usd)} recorded all-time ·{" "}
              {money(snapshot.week_to_date_usd)} this week. Every run that
              consumed money, most expensive first — the runs below sum to
              these totals. Spend with no run recorded is grouped as
              Unattributed.
            </p>
          ) : (
            <p
              className="text-sm"
              data-ledger-status={snapshot.ledger.status}
              style={{
                color: snapshot.ledger.status === "missing"
                  ? "var(--state-danger)"
                  : "var(--text-muted)",
              }}
            >
              {LEDGER_HEADLINE[snapshot.ledger.status]}
            </p>
          )}
          <p className="mt-1 text-xs text-[var(--text-muted)]">
            As of <LocalTime iso={snapshot.ledger.source_at} /> ·{" "}
            {snapshot.ledger.effective_rows} ledger rows.
          </p>
        </section>

        <HoldsSection holds={holds} />

        {detail.groups.length > 1 && (
          <nav className="flex flex-wrap gap-2 text-sm">
            <FilterLink
              href="/hq/spend"
              label="All projects"
              active={!sp.project}
            />
            {detail.groups.map((g) => (
              <FilterLink
                key={groupKey(g)}
                href={`/hq/spend?project=${encodeURIComponent(groupKey(g))}`}
                label={groupName(g)}
                active={sp.project === groupKey(g)}
              />
            ))}
          </nav>
        )}

        {detail.groups.length === 0 ? (
          <p className="text-sm text-[var(--text-secondary)]">
            No spend lines to list.
          </p>
        ) : selected.length > 1 ? (
          // Compactness: independent project groups sit two-up on wide
          // screens instead of one long stacked column. A single selected
          // group keeps the full width below.
          <div className="grid grid-cols-1 items-start gap-4 xl:grid-cols-2">
            {selected.map((g) => (
              <GroupSection key={groupKey(g)} group={g} limit={limits.get(g.project ?? "")} />
            ))}
          </div>
        ) : (
          selected.map((g) => (
            <GroupSection key={groupKey(g)} group={g} limit={limits.get(g.project ?? "")} />
          ))
        )}
      </div>
    </main>
  );
}

function FilterLink({
  href,
  label,
  active,
}: {
  href: string;
  label: string;
  active: boolean;
}) {
  return (
    <Link
      href={href}
      className={
        active
          ? "rounded-full border border-[var(--accent)] px-3 py-1 text-[var(--accent)]"
          : "rounded-full border border-[var(--line)] px-3 py-1 text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
      }
    >
      {label}
    </Link>
  );
}

function GroupSection({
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
            (limit.limit_usd === null
              ? `, shared by ${limit.shared_projects ?? 2} projects, so no one project's sandbox limit applies`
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
                {unattributedLabel(group.unattributed_usd)} (no run recorded)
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

function RunLine({ line }: { line: TenantRunSpendLine }) {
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

function holdAge(iso: string): string {
  const ms = Date.now() - new Date(iso).getTime();
  if (!Number.isFinite(ms) || ms < 0) return "just now";
  const min = Math.floor(ms / 60000);
  if (min < 60) return `${min} min`;
  const h = Math.floor(min / 60);
  if (h < 48) return `${h} h`;
  return `${Math.floor(h / 24)} days`;
}

/**
 * Budget held for calls in progress (I-4b task 5). Not spend: these never
 * enter the totals above, but every budget check counts them, so a hold that
 * outlives its call shows here with its age instead of quietly using budget.
 */
function HoldsSection({ holds }: { holds: LiveHolds }) {
  if (holds.unreadable) {
    return (
      <p className="text-sm text-[var(--text-muted)]">
        Budget held for calls in progress couldn&apos;t be read just now.
      </p>
    );
  }
  if (holds.holds.length === 0) return null;
  const total = holds.holds.reduce((a, h) => a + h.held_usd, 0);
  return (
    <section className="rounded-xl border border-[var(--line)] bg-[var(--bg-elevated)] p-3">
      <div className="mb-2 flex flex-wrap items-baseline justify-between gap-x-3">
        <h2 className="text-base font-semibold text-[var(--text-primary)]">
          Held for calls in progress
        </h2>
        <div className="text-sm tabular-nums text-[var(--text-secondary)]">
          {money(total)} held, not yet spent
        </div>
      </div>
      <ul className="divide-y divide-[var(--line)]">
        {holds.holds.map((h) => (
          <li key={h.id} className="flex flex-wrap items-baseline gap-x-3 py-1.5 text-sm">
            <span className="w-24 shrink-0 text-xs text-[var(--text-muted)]">
              {holdAge(h.created_at)} old
            </span>
            <span className="min-w-0 flex-1 text-[var(--text-primary)]">
              {h.project} · {h.operation}
              {h.status === "unknown" && (
                <span className="ml-2 text-xs text-[var(--text-muted)]">
                  usage unknown, held until released
                </span>
              )}
            </span>
            <span className="ml-auto tabular-nums text-[var(--text-primary)]">
              {money(h.held_usd)}
            </span>
          </li>
        ))}
      </ul>
    </section>
  );
}
