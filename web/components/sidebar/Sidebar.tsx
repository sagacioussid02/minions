"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  type CostSummary,
  type HeadlineCounters,
  type Question,
  type SiteHealth,
} from "@/lib/schemas";
import { prettyRole } from "@/lib/roles";
import { costGaugeState } from "@/lib/cost-gauge";
import { GuidancePanel } from "@/components/crew/GuidancePanel";

// Every navigable top-level page in the console, in menu order.
const NAV_ITEMS: ReadonlyArray<readonly [string, string]> = [
  ["/hq/crew", "Crew"],
  ["/hq", "Activity"],
  ["/hq/sprint", "Sprint"],
  ["/hq/roster", "Roster"],
  ["/hq/meetings", "Meetings"],
  ["/hq/sentry", "Sentry"],
  ["/hq/replay", "Replay"],
];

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
  isFounder,
}: {
  initialCost: CostResp;
  initialHeadline: HeadlineResp;
  initialQuestions: Question[];
  isFounder?: boolean;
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
  const pathname = usePathname();
  const navItems = isFounder
    ? [...NAV_ITEMS, ["/admin/github-app", "GitHub App"] as const]
    : NAV_ITEMS;

  return (
    <aside className="flex w-80 shrink-0 flex-col gap-4 border-r border-[var(--line)] bg-[var(--bg-surface)] p-4">
      <nav className="rounded-xl border border-[var(--line)] bg-[var(--bg-elevated)] p-3">
        <div className="mb-2 text-xs uppercase tracking-wider text-[var(--text-muted)]">
          Console
        </div>
        <div className="grid grid-cols-2 gap-2">
          {navItems.map(([href, label]) => {
            const active =
              href === "/hq" ? pathname === "/hq" : pathname.startsWith(href);
            return (
              <Link
                key={href}
                href={href}
                aria-current={active ? "page" : undefined}
                className={`relative rounded-md border px-2 py-1 text-center text-xs font-medium uppercase tracking-wider hover:border-[var(--accent)]/40 hover:text-[var(--text-primary)] ${
                  active
                    ? "border-[var(--accent)] bg-[var(--accent)]/10 text-[var(--text-primary)]"
                    : "border-[var(--line)] text-[var(--text-muted)]"
                }`}
              >
                {label}
              </Link>
            );
          })}
        </div>
      </nav>
      <CostGauge summary={cost.data} />
      <GuidancePanel />
      <Counters c={headline.data} />
      <SentryTile />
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
      Recorded estimates may be incomplete.
    </div>
  );
}

function Counters({ c }: { c: HeadlineCounters }) {
  const items: Array<[string, number]> = [
    ["Open PRs", c.open_prs],
    ["Pending approvals", c.pending_approvals],
    ["Agents active (5m)", c.agents_active_5min],
    ["Queued fixes", c.queued_fixes],
  ];
  return (
    <div className="rounded-xl border border-[var(--line)] bg-[var(--bg-elevated)] p-4">
      <div className="mb-3 text-sm uppercase tracking-wider text-[var(--text-muted)]">
        Right now
      </div>
      <dl className="grid grid-cols-2 gap-y-2">
        {items.map(([label, n]) => (
          <div key={label}>
            <dt className="text-xs text-[var(--text-muted)]">{label}</dt>
            <dd className="text-xl font-semibold tabular-nums">{n}</dd>
          </div>
        ))}
      </dl>
    </div>
  );
}

// Compact site-health tile. Client-fetches /api/site-health so the home
// page server component doesn't need to take a new prop.
async function fetchSiteHealth(): Promise<SiteHealth> {
  const r = await fetch("/api/site-health", { cache: "no-store" });
  if (!r.ok) throw new Error("site-health fetch failed");
  return r.json();
}

function SentryTile() {
  const q = useQuery({
    queryKey: ["site-health"],
    queryFn: fetchSiteHealth,
    initialData: { projects: [], renewals: [] } as SiteHealth,
    refetchInterval: 30_000,
  });
  const projects = q.data.projects;
  const total = projects.length;
  const green = projects.filter((p) => p.ok).length;
  const allGood = total === 0 || green === total;
  const dot = allGood ? "var(--state-success)" : "var(--state-danger)";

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
        <span className="ml-auto font-mono text-[10px]">
          {green} / {total}
        </span>
      </div>
      {total === 0 ? (
        <p className="text-xs text-[var(--text-muted)]">
          No checks yet — set <code className="font-mono">deploy.production_url</code> on a project.
        </p>
      ) : allGood ? (
        <p className="text-xs text-[var(--text-success,var(--state-success))]">
          All projects healthy.
        </p>
      ) : (
        <p className="text-xs text-[var(--state-danger)]">
          {total - green} project{total - green === 1 ? "" : "s"} failing — open Sentry.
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
