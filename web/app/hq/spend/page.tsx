import Link from "next/link";
import { LocalTime } from "@/components/time/LocalTime";
import {
  spendDetailSnapshot,
  tenantLiveHolds,
  type LiveHolds,
  type TenantRunSpendGroup,
} from "@/lib/runs";
import { getTenantId } from "@/lib/tenant";
import { usd } from "@/lib/unattributed";
import { GroupSection, groupName } from "@/components/spend/GroupSection";

export const dynamic = "force-dynamic";
export const metadata = { title: "Spend detail" };

// One signed cents policy for every amount on the page (Dot #784 r2).
const money = usd;

// #772: no ledger rows reads as what is known, never a plausible $0.00.
const LEDGER_HEADLINE = {
  no_activity: "No activity yet, so no spend has been recorded.",
  unverified: "No spend records; unverified. Work exists, but nothing shows that any of it was paid for.",
  missing: "Spend data missing for this tenant: billing was confirmed, but no spend was recorded.",
} as const;

const UNATTRIBUTED = "__unattributed";
const groupKey = (g: TenantRunSpendGroup): string => g.project ?? UNATTRIBUTED;

/**
 * Spend detail (#563): the Home spend card's totals, drilled down to the
 * runs that consumed them — per project, most expensive first, with the
 * PR each run produced when it has one. Same ledger as the card
 * (tenantSpendSnapshot), so the parts below sum to its totals; spend
 * with no run recorded is distinct from spend with no project.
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
              the lifetime total.
              {" "}No project recorded: {money(snapshot.unattributed_usd)}.
              {" "}No run recorded: {money(snapshot.no_run_usd)} of the lifetime total
              ({money(snapshot.project_no_run_usd)} on named projects; {money(snapshot.no_run_usd - snapshot.project_no_run_usd)} with no project).
              These are separate, overlapping dimensions, not additional charges. Amounts are rounded to cents; individual displayed amounts may not add up exactly.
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
