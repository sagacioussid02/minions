"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import {
  type CostSummary,
  type HeadlineCounters,
} from "@/lib/schemas";
import { costGaugeState } from "@/lib/cost-gauge";
import {
  hasUnattributed,
  sharedNameNote,
  unattributedLabel,
  unattributedMoney,
  usd,
} from "@/lib/unattributed";
import { costQueryKey, costScope, fetchCostFor } from "@/lib/cost-client";
import { LocalTime } from "@/components/time/LocalTime";
import {
  SITE_HEALTH_STALE_AFTER_MS,
  effectiveCheckState,
  parseCheckTime,
  siteCounts,
  siteTile,
  type SiteView,
} from "@/lib/sentry";

/** Compact age for the stale-probe note ("5 min", "2 h", "3 d"). */
function ageText(iso: string): string {
  const mins = Math.max(1, Math.round((Date.now() - new Date(iso).getTime()) / 60000));
  if (mins < 60) return `${mins} min`;
  const hours = Math.round(mins / 60);
  return hours < 48 ? `${hours} h` : `${Math.round(hours / 24)} d`;
}

type CostResp = CostSummary;
type HeadlineResp = HeadlineCounters;

async function fetchHeadline(): Promise<HeadlineResp> {
  const r = await fetch("/api/headline", { cache: "no-store" });
  if (!r.ok) throw new Error("headline fetch failed");
  return r.json();
}

export function Sidebar({
  initialCost,
  initialHeadline,
  initialSite,
}: {
  initialCost: CostResp;
  initialHeadline: HeadlineResp;
  initialSite: SiteView;
}) {
  const cost = useQuery({
    queryKey: costQueryKey(costScope(initialCost)),
    queryFn: () => fetchCostFor(costScope(initialCost)),
    initialData: initialCost,
  });
  const headline = useQuery({
    queryKey: ["headline"],
    queryFn: fetchHeadline,
    initialData: initialHeadline,
  });

  return (
    <aside className="flex w-80 shrink-0 flex-col gap-3 border-r border-[var(--line)] bg-[var(--bg-surface)] p-3">
      <CostGauge summary={cost.data} stale={cost.isError} />
      <SentryTile initial={initialSite} />
      <Counters c={headline.data} />
    </aside>
  );
}

/**
 * The weekly budget is the API's own week_cap_usd, written with the shared
 * money helper: never rounded to whole dollars apart from the number the
 * gauge's fraction is computed against (#792: $4.50 read as "$5").
 */
export function CostGauge({ summary, stale }: { summary: CostSummary; stale: boolean }) {
  const state = costGaugeState(summary);
  if (state === "no_activity" || state === "unverified" || state === "missing") {
    // #772: no ledger rows. Say what is known instead of a plausible $0.00.
    return (
      <div
        className="rounded-xl border border-[var(--line)] bg-[var(--bg-elevated)] p-3"
        data-ledger-status={state}
      >
        <div className="mb-2 text-sm uppercase tracking-wider text-[var(--text-muted)]">
          Spend this week
        </div>
        <div
          className="text-sm"
          style={{ color: state === "missing" ? "var(--state-danger)" : "var(--text-muted)" }}
        >
          {LEDGER_COPY[state]}
        </div>
        <SpendProvenance summary={summary} stale={stale} />
        <SpendDetailLink />
      </div>
    );
  }
  if (state !== "has_data") {
    return (
      <div className="rounded-xl border border-[var(--line)] bg-[var(--bg-elevated)] p-3">
        <div className="mb-2 text-sm uppercase tracking-wider text-[var(--text-muted)]">
          Spend this week
        </div>
        {state === "zero_week" ? (
          <>
            <div className="text-sm text-[var(--text-primary)]">
              $0.00 this week.
            </div>
            <div className="mt-1 text-xs text-[var(--text-muted)]">
              {usd(summary.lifetime_usd)} recorded all-time.
            </div>
          </>
        ) : (
          <div className="text-sm text-[var(--text-primary)]">
            $0.00 recorded.
          </div>
        )}
        <div className="mt-1 text-xs text-[var(--text-muted)]">
          {summary.week_cap_usd !== null
            ? `Weekly budget ${usd(summary.week_cap_usd)}.`
            : "No weekly budget set."}
        </div>
        <SandboxLimits summary={summary} />
        <SpendProvenance summary={summary} stale={stale} />
        <SpendDetailLink />
      </div>
    );
  }
  const frac = Math.min(1, summary.fraction_of_week_cap || 0);
  const tone =
    frac >= 0.9
      ? "var(--state-danger)"
      : frac >= 0.7
        ? "var(--state-warn)"
        : "var(--state-success)";
  const dash = 2 * Math.PI * 36;
  const offset = dash * (1 - frac);
  return (
    <div className="rounded-xl border border-[var(--line)] bg-[var(--bg-elevated)] p-3">
      <div className="mb-3 text-sm uppercase tracking-wider text-[var(--text-muted)]">
        Spend this week
      </div>
      <div className="flex items-center gap-4">
        <svg width="84" height="84" viewBox="0 0 84 84" aria-hidden>
          <circle
            cx="42"
            cy="42"
            r="36"
            stroke="var(--line)"
            strokeWidth="6"
            fill="none"
          />
          <circle
            cx="42"
            cy="42"
            r="36"
            stroke={tone}
            strokeWidth="6"
            fill="none"
            strokeDasharray={dash}
            strokeDashoffset={offset}
            transform="rotate(-90 42 42)"
            strokeLinecap="round"
            style={{ transition: "stroke-dashoffset 600ms ease, stroke 220ms ease" }}
          />
        </svg>
        <div>
          <div className="text-2xl font-semibold tabular-nums">
            {usd(summary.week_to_date_usd)}
          </div>
          <div className="text-sm text-[var(--text-muted)]">
            {summary.week_cap_usd !== null
              ? `of ${usd(summary.week_cap_usd)} weekly budget`
              : "no weekly budget set"}
          </div>
          <div className="mt-1 text-xs text-[var(--text-muted)]">
            today {usd(summary.today_usd)}
          </div>
        </div>
      </div>
      <div className="mt-2 text-xs text-[var(--text-muted)]">
        Recorded spend is estimated and may be incomplete.
      </div>
      <SandboxLimits summary={summary} />
      <SpendProvenance summary={summary} stale={stale} />
      <SpendDetailLink />
    </div>
  );
}

const LEDGER_COPY = {
  no_activity: "No activity yet, so no spend.",
  unverified: "No spend records; unverified.",
  missing: "Spend data missing for this tenant: billing was confirmed but no spend was recorded.",
} as const;

/**
 * Data-as-of provenance beside the live spend card (#772): when the
 * answer was read, which deployment and database served it, the request
 * and how many ledger rows it rests on. A failed refresh keeps the last
 * answer and says it is stale.
 */
function SpendProvenance({ summary, stale }: { summary: CostSummary; stale: boolean }) {
  const p = summary.provenance;
  return (
    <div className="mt-2 text-[10px] leading-4 text-[var(--text-muted)]" data-spend-provenance>
      {stale && (
        <div style={{ color: "var(--state-warn)" }}>
          Stale: the last refresh failed.
        </div>
      )}
      <div>
        as of <LocalTime iso={summary.ledger.source_at} /> · {summary.ledger.effective_rows} ledger rows
      </div>
      {p && (
        <div className="break-all">
          dpl {p.deployment_id} · db {p.db_label} (configured) · req {p.request_id}
        </div>
      )}
    </div>
  );
}

function SpendDetailLink() {
  return (
    <div className="mt-2 text-xs">
      <Link href="/hq/spend" className="text-[var(--accent)] hover:underline">
        Run-level spend detail →
      </Link>
    </div>
  );
}

export function SandboxLimits({ summary }: { summary: CostSummary }) {
  const loose = summary.unattributed_usd;
  const other = summary.other_project_usd ?? 0;
  if (summary.sandbox_limits.length === 0 && !hasUnattributed(loose) && !hasUnattributed(other) && !hasUnattributed(summary.no_run_usd ?? 0)) return null;
  return (
    <div className="mt-2 text-xs text-[var(--text-muted)]">
      {summary.sandbox_limits.map((limit) => (
        <div key={limit.project}>
          {limit.limit_usd === null || (limit.shared_projects ?? 1) > 1 ? (
            <>
              {limit.project}: {usd(limit.recorded_spend_usd)} recorded,
              {" "}{sharedNameNote(limit.shared_projects)}.
            </>
          ) : (
            <>
              {limit.project}: {usd(limit.recorded_spend_usd)} recorded of
              {" "}{usd(limit.limit_usd)} lifetime sandbox limit.
            </>
          )}
        </div>
      ))}
      {hasUnattributed(other) && <div>Other named projects: {usd(other)} recorded.</div>}
      {hasUnattributed(loose) && (
        <div>
          {unattributedLabel(loose, "No project recorded")}: {unattributedMoney(loose)} recorded.
        </div>
      )}
      {hasUnattributed(summary.no_run_usd ?? 0) && (
        <div>Of the above, no run recorded: {usd(summary.no_run_usd)}.</div>
      )}
    </div>
  );
}

function Counters({ c }: { c: HeadlineCounters }) {
  // Each count links to the list it counts (#284 triage: "7 open PRs, no way
  // to see them"). Agents active has no list of its own; the floor shows them.
  const items: Array<[string, number, string]> = [
    ["Open PRs", c.open_prs, "/hq/prs"],
    ["Pending approvals", c.pending_approvals, "/hq/decisions"],
    ["Agents active (5m)", c.agents_active_5min, "/hq/roster"],
    ["Queued fixes", c.queued_fixes, "/hq/prs"],
  ];
  return (
    <div className="rounded-xl border border-[var(--line)] bg-[var(--bg-elevated)] p-3">
      <div className="mb-3 text-sm uppercase tracking-wider text-[var(--text-muted)]">
        Right now
      </div>
      <dl className="grid grid-cols-2 gap-y-2">
        {items.map(([label, n, href]) => (
          <Link
            key={label}
            href={href}
            className="-m-1 rounded-md p-1 hover:bg-[var(--bg-surface)]"
          >
            <dt className="text-xs text-[var(--text-muted)]">{label}</dt>
            <dd className="text-xl font-semibold tabular-nums">{n}</dd>
          </Link>
        ))}
      </dl>
    </div>
  );
}

// Compact site-health tile. Seeded from the page's server snapshot and
// decided by the same siteTile() as the Home strip (#300): it never paints
// an empty "not configured" before the fetch lands.
async function fetchSiteView(): Promise<SiteView> {
  const r = await fetch("/api/site-health", { cache: "no-store" });
  if (!r.ok) throw new Error("site-health fetch failed");
  return r.json();
}

const TILE_TONE = {
  muted: "text-[var(--text-muted)]",
  attention: "text-[var(--state-warning,#b7791f)]",
  danger: "text-[var(--state-danger)]",
} as const;

export function SentryTile({ initial }: { initial: SiteView }) {
  const q = useQuery({
    queryKey: ["site-view"],
    queryFn: fetchSiteView,
    initialData: initial,
    refetchInterval: 30_000,
  });
  const view = q.data;
  const targets = view.targets ?? [];
  // One as-of for the whole tile (#794 re-review): React Query retains
  // the cached payload when a refetch fails, so tile, counts and footer
  // all reclassify it against this single instant at render time.
  const asOf = new Date();
  const tile = siteTile(view, targets, asOf);
  const { green, total } = siteCounts(view, targets, asOf);
  // The compact rail footer (#347 Phase 4): when the freshest probe ran,
  // from the samples themselves — the latest valid last_check_at across
  // checks (an invalid stamp is not evidence and never wins "freshest").
  const lastChecked = view.projects
    .flatMap((p) => p.checks)
    .reduce<string | null>((max, c) => {
      const t = parseCheckTime(c.last_check_at);
      if (t === null) return max;
      return max === null || t > parseCheckTime(max)! ? c.last_check_at : max;
    }, null);
  // #794: the freshest probe alone misstates the tenant's health when
  // another check has gone quiet. Once the OLDEST sampled check passes
  // the staleness bound, the footer names its age instead of letting the
  // freshest probe speak for every check. (Unverified checks never ran,
  // so they are not "oldest" — the panel already counts them unverified;
  // a check whose stamp is invalid has no age to name.)
  const oldestChecked = view.projects
    .flatMap((p) => p.checks)
    .filter((c) => effectiveCheckState(c, asOf) !== "unverified")
    .reduce<string | null>((min, c) => {
      const t = parseCheckTime(c.last_check_at);
      if (t === null) return min;
      return min === null || t < parseCheckTime(min)! ? c.last_check_at : min;
    }, null);
  const oldestStale =
    oldestChecked !== null &&
    asOf.getTime() - (parseCheckTime(oldestChecked) ?? 0) > SITE_HEALTH_STALE_AFTER_MS;
  const dot =
    tile?.tone === "danger"
      ? "var(--state-danger)"
      : tile?.tone === "attention"
        ? "var(--state-warning,#b7791f)"
        : total > 0 && green === total
          ? "var(--state-success)"
          : "var(--text-muted)";

  return (
    <Link
      href="/hq/sentry"
      className="block rounded-xl border border-[var(--line)] bg-[var(--bg-elevated)] p-3 transition-colors hover:border-[var(--accent)]/50"
    >
      <div className="mb-2 flex items-center gap-2 text-sm uppercase tracking-wider text-[var(--text-muted)]">
        Site health
        <span
          className="inline-block h-2 w-2 rounded-full"
          style={{ backgroundColor: dot }}
          aria-hidden
        />
        {total > 0 && (
          <span className="ml-auto font-mono text-[10px]">
            {green} / {total}
          </span>
        )}
      </div>
      {tile ? (
        <p className={`text-xs ${TILE_TONE[tile.tone]}`}>
          {tile.text}
          {tile.detail && <span className="text-[var(--text-muted)]"> · {tile.detail}</span>}
        </p>
      ) : (
        <p className="text-xs text-[var(--text-muted)]">
          No site to watch yet. Sentry starts once a project&apos;s repo has a production
          deployment.
        </p>
      )}
      {total > 0 && lastChecked && (
        <p className="mt-2 border-t border-[var(--line)] pt-2 text-[11px] text-[var(--text-muted)]">
          {green} of {total} verified · last checked <LocalTime iso={lastChecked} variant="time" />
          {oldestStale && oldestChecked && (
            <span className="text-[var(--state-warning,#b7791f)]">
              {" "}
              · oldest check {ageText(oldestChecked)} ago — stale
            </span>
          )}
        </p>
      )}
      {q.isError && (
        <p className="mt-1 text-[11px] text-[var(--text-muted)]">
          Couldn&apos;t refresh; showing the last known state.
        </p>
      )}
    </Link>
  );
}
