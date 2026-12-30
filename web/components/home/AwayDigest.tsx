"use client";

import { useMemo } from "react";
import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import {
  digestSince,
  type AwayDigest as Digest,
} from "@/lib/lively-home";
import type { QuestionsWaiting } from "@/lib/questions-waiting";
import type { SiteView } from "@/lib/sentry";
import { costQueryKey, costScope, fetchCostFor } from "@/lib/cost-client";
import { formatLocalDate } from "@/lib/time-format";
import type {
  ActivityEvent,
  CostSummary,
  HeadlineCounters,
  Question,
} from "@/lib/schemas";

type EventsResp = { events: ActivityEvent[] };
type QuestionsResp = { questions: Question[]; waiting?: QuestionsWaiting };

async function fetchAwayEvents(): Promise<EventsResp> {
  const r = await fetch("/api/events?limit=200&window_minutes=1440", {
    cache: "no-store",
  });
  if (!r.ok) throw new Error("events fetch failed");
  return r.json();
}


async function fetchHeadline(): Promise<HeadlineCounters> {
  const r = await fetch("/api/headline", { cache: "no-store" });
  if (!r.ok) throw new Error("headline fetch failed");
  return r.json();
}

async function fetchQuestions(): Promise<QuestionsResp> {
  const r = await fetch("/api/questions", { cache: "no-store" });
  if (!r.ok) throw new Error("questions fetch failed");
  return r.json();
}

async function fetchSiteView(): Promise<SiteView> {
  const r = await fetch("/api/site-health", { cache: "no-store" });
  if (!r.ok) throw new Error("site-health fetch failed");
  return r.json();
}

/**
 * "While you were away" (#347 Phase 1; live since Phase 2): what changed
 * since the owner's last visit, in one glance — PRs merged, things found,
 * failures, what needs the owner. Spend and site health are the sidebar's.
 *
 * Live, but not a second source of truth: the component re-runs the same
 * digestSince() over the same endpoints the Sidebar and the detail pages
 * poll (["cost"], ["headline"], ["questions"], ["site-view"] are shared
 * query keys), and the same bounded ["events", "live"] query as the River. The
 * needs-you count is rebuilt from headlineCounters' pending approvals and
 * the waiting-status questions — the same two sets loadNeedsYou counts.
 *
 * The watermark is client-side (localStorage, per browser — there is no
 * server-side visit record), so the heading says exactly that. With no
 * watermark yet, the digest covers the last 24 hours and says so.
 */
export function AwayDigest({
  initialDigest,
  initialEvents,
  initialCost,
  initialHeadline,
  initialQuestions,
  initialWaiting,
  initialSite,
  sinceIso,
  firstVisit,
}: {
  /** Server-rendered digest for the first paint. */
  initialDigest: Digest;
  initialEvents: ActivityEvent[];
  initialCost: CostSummary;
  initialHeadline: HeadlineCounters;
  initialQuestions: Question[];
  /** The server's waiting count (lib/questions-waiting), for the first paint. */
  initialWaiting: QuestionsWaiting;
  initialSite: SiteView;
  /** Resolved server cutoff, including the first-visit fallback. */
  sinceIso: string | null;
  /** True when this browser had no stored watermark (24h fallback used). */
  firstVisit: boolean;
}) {
  const events = useQuery({
    queryKey: ["events", "live"],
    queryFn: fetchAwayEvents,
    initialData: { events: initialEvents },
    refetchInterval: 30_000,
  });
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
  const questions = useQuery({
    queryKey: ["questions"],
    queryFn: fetchQuestions,
    initialData: { questions: initialQuestions, waiting: initialWaiting },
  });
  const site = useQuery({
    queryKey: ["site-view"],
    queryFn: fetchSiteView,
    initialData: initialSite,
    refetchInterval: 30_000,
  });

  const digest = useMemo<Digest>(() => {
    if (!events.data || !cost.data || !headline.data || !questions.data || !site.data) {
      return initialDigest;
    }
    return digestSince(
      events.data.events,
      {
        // headlineCounters counts the same pending set loadNeedsYou lists
        // (status = 'pending', dry runs excluded) — one definition, two
        // readers. Questions are status-filtered to the waiting set.
        pendingTotal: headline.data.pending_approvals,
        // #789: the server's one waiting count, the same number Home's
        // "Questions for you" line shows, never a count over the list
        // (which also carries settled rows and merge prompts).
        questions: questions.data.waiting ?? initialWaiting,
      },
      headline.data.merged_at,
      cost.data,
      site.data,
      sinceIso,
    );
  }, [events.data, cost.data, headline.data, questions.data, site.data, initialDigest, initialWaiting, sinceIso]);

  return <DigestView digest={digest} firstVisit={firstVisit} />;
}

function DigestView({
  digest,
  firstVisit,
}: {
  digest: Digest;
  firstVisit: boolean;
}) {
  return (
    <section
      aria-label="While you were away"
      className="rounded-xl border border-[var(--line)] bg-[var(--bg-surface)] p-4"
    >
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <h2 className="text-base font-semibold tracking-tight text-[var(--text-primary)]">
          While you were away
        </h2>
        <span className="text-xs text-[var(--text-muted)]">
          {firstVisit
            ? "the last 24 hours — after this visit, this covers the time since you were last here on this device"
            : "since your last visit on this device"}
        </span>
      </div>
      <p className="mt-2 text-sm text-[var(--text-primary)]">
        {digest.newEventCount} activity event{digest.newEventCount === 1 ? "" : "s"} in the recent feed during this period.
        <span className="ml-1 text-xs text-[var(--text-muted)]">
          The feed covers up to 200 events in the last 24 hours. Below are selected highlights, not a total of all activity.
        </span>
      </p>
      <div className="mt-3 grid grid-cols-2 gap-3 xl:grid-cols-4">
        <DigestTile
          href="/hq/prs"
          label="PRs merged"
          value={digest.prsMerged}
          // #801: the tile counts this period only; say so, and when the last
          // merge was, so it never contradicts "Done without you".
          empty={firstVisit ? "None in the last 24 hours" : "None since your last visit"}
          note={digest.lastMergedAt ? `Last merged ${formatLocalDate(new Date(digest.lastMergedAt))}` : undefined}
        />
        <DigestTile
          href="/hq#activity"
          label="Things found"
          value={digest.findings}
          empty="Nothing new found"
        />
        <DigestTile
          href="/hq/crew#jobs"
          label="Failures"
          value={digest.failures}
          empty="No new failures"
          danger={digest.failures > 0}
        />
        <DigestTile
          href="/hq/decisions"
          label="Needs you"
          value={digest.needsYou}
          empty="Nothing needs you"
          urgent={digest.needsYou > 0}
        />
      </div>
    </section>
  );
}

function DigestTile({
  href,
  label,
  value,
  empty,
  note,
  urgent = false,
  danger = false,
}: {
  href: string;
  label: string;
  value: number;
  empty: string;
  /** A muted line under an empty tile (#801). */
  note?: string;
  urgent?: boolean;
  danger?: boolean;
}) {
  const border = danger
    ? "border-[var(--state-danger)]/60"
    : urgent
      ? "border-[var(--accent)]/70"
      : "border-[var(--line)]";
  return (
    <Link
      href={href}
      className={`flex min-w-0 flex-col gap-1 rounded-xl border ${border} bg-[var(--bg-elevated)] p-3 transition-colors hover:border-[var(--accent)]`}
    >
      <div className="text-[10px] font-medium uppercase tracking-wider text-[var(--text-muted)]">
        {label}
      </div>
      {value > 0 ? (
        <div
          className={`text-xl font-semibold tabular-nums ${
            danger ? "text-[var(--state-danger)]" : "text-[var(--text-primary)]"
          }`}
        >
          {value}
        </div>
      ) : (
        <div className="text-sm text-[var(--text-muted)]">{empty}</div>
      )}
      {value === 0 && note && <div className="text-xs text-[var(--text-muted)]">{note}</div>}
    </Link>
  );
}
