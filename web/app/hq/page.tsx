import { cookies } from "next/headers";
import { Floor } from "@/components/floor/Floor";
import { Sidebar } from "@/components/sidebar/Sidebar";
import { HeroEvent } from "@/components/hero/HeroEvent";
import { CompanyBenchMeetings } from "@/components/bench/CompanyBenchMeetings";
import { AmbientParticles } from "@/components/AmbientParticles";
import { NeedsYouStrip } from "@/components/home/NeedsYouStrip";
import { AwayDigest } from "@/components/home/AwayDigest";
import { PresenceStrip } from "@/components/home/PresenceStrip";
import { InstructionsCard } from "@/components/home/InstructionsCard";
import { HealthEvidence } from "@/components/home/HealthEvidence";
import { AskCrew } from "@/components/home/AskCrew";
import { NewSinceVisit, VisitMarker } from "@/components/home/NewSinceVisit";
import { sql } from "@/lib/db";
import { loadNeedsYou, questionsInboxHref } from "@/lib/needs-you";
import {
  digestSince,
  instructedProjects,
  LAST_VISIT_KEY,
  type ProjectGuidance,
} from "@/lib/lively-home";
import { listPendingApprovals } from "@/lib/decisions-inbox";
import { loadSentryTargets, siteTile } from "@/lib/sentry";
import { getCurrentTenant } from "@/lib/tenant";
import {
  costSummary,
  getHeroEvent,
  headlineCounters,
  listActiveAgents,
  listMeetings,
  listOpenQuestions,
  listRecentEvents,
  listSiteHealth,
} from "@/lib/queries";

export const dynamic = "force-dynamic"; // always SSR fresh

export default async function Home({
  searchParams,
}: {
  searchParams: Promise<{ welcome?: string }>;
}) {
  const sp = await searchParams;
  // The last-visit watermark is a per-browser value (localStorage); the
  // client mirrors it into a cookie so this server render can compute the
  // digest from it. Absent (first visit / new browser), digestSince falls
  // back to the last 24 hours and the card says so.
  const lastVisit = (await cookies()).get(LAST_VISIT_KEY)?.value ?? null;
  // Initial paint server-rendered from a single snapshot. Client takes over
  // with TanStack Query 3-second polling after hydration.
  const [tenant, agents, events, cost, headline, questions, hero, meetings] = await Promise.all([
    getCurrentTenant(),
    listActiveAgents(),
    listRecentEvents({ limit: 200 }),
    costSummary(),
    headlineCounters(),
    listOpenQuestions(),
    getHeroEvent(),
    listMeetings({ windowMinutes: 7 * 24 * 60 }),
  ]);
  // The digest window is 24h (or since the watermark, whichever reaches
  // further back is still bounded by this list) — a wider pull than the
  // feed's default hour, from the same query.
  const awayEvents = await listRecentEvents({ limit: 500, windowMinutes: 24 * 60 });
  const [needsYou, siteHealth, sentryTargets, pendingApprovals, guidanceRows] = await Promise.all([
    loadNeedsYou(sql(), tenant.tenant_id, tenant.founder),
    listSiteHealth(),
    loadSentryTargets(sql(), tenant.tenant_id),
    listPendingApprovals(sql(), tenant.tenant_id),
    // The same read /api/guidance performs — the guidance editor in the
    // sidebar and this card can never disagree.
    (async () =>
      (await sql()`
        SELECT project, COALESCE(manifest_json->>'name', project) AS name,
               COALESCE(manifest_json->>'planning_guidance', '') AS guidance
        FROM tenant_projects WHERE tenant_id = ${tenant.tenant_id} ORDER BY project
      `) as ProjectGuidance[])(),
  ]);
  const site = siteTile(siteHealth, sentryTargets);
  const digest = digestSince(awayEvents, needsYou, cost, siteHealth, lastVisit);
  const instructed = instructedProjects(guidanceRows);

  return (
    <div className="relative flex min-h-screen">
      <Sidebar
        initialCost={cost}
        initialHeadline={headline}
        initialQuestions={questions}
        initialSite={{ ...siteHealth, targets: sentryTargets }}
      />
      <main className="relative flex-1 overflow-y-auto">
        <AmbientParticles />
        <VisitMarker />
        <div className="relative mx-auto flex w-full max-w-[1500px] flex-col gap-4 p-4 xl:p-5">
          {sp.welcome === "1" && (
            <div className="rounded-md border border-[var(--accent)] bg-[var(--accent)]/10 px-4 py-3 text-sm text-[var(--text-primary)]">
              Your first sprint is being planned. The crew is speaking — welcome.
              {tenant.plan === "free" && (
                <span className="text-[var(--text-muted)]">
                  {" "}
                  You&apos;re on the free sandbox (one project, a small
                  one-time budget) — approve the sprint decision by email to
                  see a real draft PR.
                </span>
              )}
            </div>
          )}
          {/* #347 Phase 1: the lively Home. The digest answers "what
              changed", the presence strip "who is doing what", then the
              needs-you strip (#243) and the feed, exactly as before. */}
          <AwayDigest
            initialDigest={digest}
            initialEvents={awayEvents}
            initialCost={cost}
            initialHeadline={headline}
            initialQuestions={questions}
            initialSite={{ ...siteHealth, targets: sentryTargets }}
            sinceIso={lastVisit}
            firstVisit={lastVisit === null}
          />
          <HealthEvidence siteHealth={siteHealth} />
          <PresenceStrip initialAgents={agents} />
          {/* #243: what needs the owner first, then what happened; the crew
              roster and meetings are reference material, so they fold away. */}
          <NeedsYouStrip
            data={needsYou}
            cost={cost}
            site={site}
            questionsHref={questionsInboxHref(tenant.founder)}
          />
          <InstructionsCard projects={instructed} pending={pendingApprovals} />
          <AskCrew agents={agents} />
          <section id="activity" aria-label="Activity" className="scroll-mt-16">
            <NewSinceVisit initial={events} watermarkEventId={digest.watermarkEventId} />
          </section>
          <details className="group rounded-xl border border-[var(--line)] bg-[var(--bg-surface)]/60 p-3">
            <summary className="cursor-pointer text-xs font-medium uppercase tracking-wider text-[var(--text-muted)] hover:text-[var(--text-primary)]">
              Crew &amp; meetings
            </summary>
            <div className="mt-3 flex flex-col gap-4">
              <HeroEvent event={hero} />
              <CompanyBenchMeetings agents={agents} meetings={meetings} />
              <Floor initial={agents} />
            </div>
          </details>
        </div>
      </main>
    </div>
  );
}
