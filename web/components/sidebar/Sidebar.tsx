"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import {
  type CostSummary,
  type HeadlineCounters,
  type Question,
} from "@/lib/schemas";
import { prettyRole } from "@/lib/roles";
import { costGaugeState } from "@/lib/cost-gauge";
import { GuidancePanel } from "@/components/crew/GuidancePanel";
import { siteCounts, siteTile, type SiteView } from "@/lib/sentry";

type CostResp = CostSummary;
type HeadlineResp = HeadlineCounters;
type QuestionsResp = { questions: Question[] };

async function fetchCost(): Promise<CostResp> {
  const r = await fetch("/api/cost", { cache: "no-store" });
  if (!r.ok) throw new Error("cost fetch failed");
  return r.json();
}

async function fetchHeadline(): Promise<HeadlineResp> {
  const r = await fetch("/api/headline", { cache: "no-store" });
  if (!r.ok) throw new Error("headline fetch failed");
  return r.json();
}

async function fetchQuestions(): Promise<QuestionsResp> {
  const r = await fetch("/api/questions", { cache: "no-store" });
  if (!r.ok) throw new Error("questions fetch failed");
  return r.json();
}

export function Sidebar({
  initialCost,
  initialHeadline,
  initialQuestions,
  initialSite,
}: {
  initialCost: CostResp;
  initialHeadline: HeadlineResp;
  initialQuestions: Question[];
  initialSite: SiteView;
}) {
  const cost = useQuery({
    queryKey: ["cost"],
    queryFn: fetchCost,
    initialData: initialCost,
  });
  const headline = useQuery({
    queryKey: ["headline"],
    queryFn: fetchHeadline,
    initialData: initialHeadline,
  });
  const questions = useQuery({
    queryKey: ["questions"],
    queryFn: fetchQuestions,
    initialData: { questions: initialQuestions },
  });

  return (
    <aside className="flex w-80 shrink-0 flex-col gap-4 border-r border-[var(--line)] bg-[var(--bg-surface)] p-4">
      <CostGauge summary={cost.data} />
      <GuidancePanel />
      <Counters c={headline.data} />
      <SentryTile initial={initialSite} />
      <QuestionsInbox qs={questions.data.questions} />
    </aside>
  );
}

function CostGauge({ summary }: { summary: CostSummary }) {
  const state = costGaugeState(summary);
  if (state !== "has_data") {
    return (
      <div className="rounded-xl border border-[var(--line)] bg-[var(--bg-elevated)] p-4">
        <div className="mb-2 text-sm uppercase tracking-wider text-[var(--text-muted)]">
          Spend this week
        </div>
        {state === "zero_week" ? (
          <>
            <div className="text-sm text-[var(--text-primary)]">
              $0.00 this week.
            </div>
            <div className="mt-1 text-xs text-[var(--text-muted)]">
              ${summary.lifetime_usd.toFixed(2)} recorded all-time.
            </div>
          </>
        ) : (
          <div className="text-sm text-[var(--text-muted)]">
            No cost data recorded yet.
          </div>
        )}
        <div className="mt-1 text-xs text-[var(--text-muted)]">
          Weekly budget ${summary.week_cap_usd.toFixed(0)}.
        </div>
        <SandboxLimits summary={summary} />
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
    <div className="rounded-xl border border-[var(--line)] bg-[var(--bg-elevated)] p-4">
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
            ${summary.week_to_date_usd.toFixed(2)}
          </div>
          <div className="text-sm text-[var(--text-muted)]">
            of ${summary.week_cap_usd.toFixed(0)} weekly budget
          </div>
          <div className="mt-1 text-xs text-[var(--text-muted)]">
            today ${summary.today_usd.toFixed(2)}
          </div>
        </div>
      </div>
      <div className="mt-2 text-xs text-[var(--text-muted)]">
        Recorded spend is estimated and may be incomplete.
      </div>
      <SandboxLimits summary={summary} />
    </div>
  );
}

function SandboxLimits({ summary }: { summary: CostSummary }) {
  if (summary.sandbox_limits.length === 0) return null;
  return (
    <div className="mt-2 text-xs text-[var(--text-muted)]">
      {summary.sandbox_limits.map((limit) => (
        <div key={limit.project}>
          {limit.project}: ${limit.recorded_spend_usd.toFixed(2)} recorded of
          {" "}${limit.limit_usd.toFixed(2)} lifetime sandbox limit.
        </div>
      ))}
    </div>
  );
}

function Counters({ c }: { c: HeadlineCounters }) {
  // Each count links to the list it counts (#284 triage: "7 open PRs, no way
  // to see them"). Agents active has no list of its own; the floor shows them.
  const items: Array<[string, number, string]> = [
    ["Open PRs", c.open_prs, "/hq/prs"],
    ["Pending approvals", c.pending_approvals, "/hq#needs-you"],
    ["Agents active (5m)", c.agents_active_5min, "/hq/roster"],
    ["Queued fixes", c.queued_fixes, "/hq/prs"],
  ];
  return (
    <div className="rounded-xl border border-[var(--line)] bg-[var(--bg-elevated)] p-4">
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
  const tile = siteTile(view, targets);
  const { green, total } = siteCounts(view, targets);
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
      className="block rounded-xl border border-[var(--line)] bg-[var(--bg-elevated)] p-4 transition-colors hover:border-[var(--accent)]/50"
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
      {q.isError && (
        <p className="mt-1 text-[11px] text-[var(--text-muted)]">
          Couldn&apos;t refresh; showing the last known state.
        </p>
      )}
    </Link>
  );
}

/**
 * Make a question card clickable: jump to the related PR when one exists,
 * otherwise to the project's sprint board so the operator lands on the
 * decision in context.
 */
function QuestionLink({ q, children }: { q: Question; children: React.ReactNode }) {
  const cls =
    "block rounded-md border border-[var(--line)] p-2 transition-colors hover:border-[var(--accent)]/50 hover:bg-[var(--bg-surface)]";
  if (q.related_pr_url) {
    return (
      <a href={q.related_pr_url} target="_blank" rel="noopener noreferrer" className={cls}>
        {children}
      </a>
    );
  }
  return (
    <Link href={`/hq/sprint?project=${encodeURIComponent(q.project)}`} className={cls}>
      {children}
    </Link>
  );
}

function QuestionsInbox({ qs }: { qs: Question[] }) {
  return (
    <div className="rounded-xl border border-[var(--line)] bg-[var(--bg-elevated)] p-4">
      <div className="mb-3 flex items-center gap-2 text-sm uppercase tracking-wider text-[var(--text-muted)]">
        Questions for you
        <span className="ml-auto rounded bg-[var(--bg-surface)] px-1.5 font-mono text-[10px]">
          {qs.length}
        </span>
      </div>
      {qs.length === 0 ? (
        <p className="text-sm text-[var(--text-muted)]">No open questions.</p>
      ) : (
        <ul className="flex flex-col gap-2">
          {qs.slice(0, 5).map((q) => (
            <li key={q.id}>
              <QuestionLink q={q}>
                <div className="flex items-center gap-1.5 text-xs text-[var(--text-muted)]">
                  <span>{q.project}</span>
                  <span>·</span>
                  <span>{prettyRole(q.asker_role)}</span>
                  {q.status === "escalated" && (
                    <span className="ml-auto rounded bg-[var(--state-warn)]/15 px-1 text-[var(--state-warn)]">
                      escalated
                    </span>
                  )}
                </div>
                <div className="mt-1 line-clamp-2 text-sm">{q.question}</div>
              </QuestionLink>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
