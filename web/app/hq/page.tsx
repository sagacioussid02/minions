import Link from "next/link";
import { cookies } from "next/headers";
import { Floor } from "@/components/floor/Floor";
import { Sidebar } from "@/components/sidebar/Sidebar";
import { HeroEvent } from "@/components/hero/HeroEvent";
import { CompanyBenchMeetings } from "@/components/bench/CompanyBenchMeetings";
import { AmbientParticles } from "@/components/AmbientParticles";
import { NeedsYouStrip } from "@/components/home/NeedsYouStrip";
import { AwayDigest } from "@/components/home/AwayDigest";
import { PresenceStrip } from "@/components/home/PresenceStrip";
import { MeetTheCrew } from "@/components/home/MeetTheCrew";
import { InstructionsCard } from "@/components/home/InstructionsCard";
import { HealthEvidence } from "@/components/home/HealthEvidence";
import { PendingDecisions } from "@/components/home/PendingDecisions";
import { LaneBoard } from "@/components/home/LaneBoard";
import { LaunchSetupCard } from "@/components/home/LaunchSetupCard";
import { AskCrew } from "@/components/home/AskCrew";
import { NewSinceVisit, VisitMarker } from "@/components/home/NewSinceVisit";
import { loadOnboardingRecovery } from "@/lib/onboarding-recovery";
import { sql } from "@/lib/db";
import { withProvenance } from "@/lib/cost-provenance";
import { loadNeedsYou, questionsInboxHref } from "@/lib/needs-you";
import { agentNameMap, digestSince, LAST_VISIT_KEY } from "@/lib/lively-home";
import { crewIntros } from "@/lib/meet-the-crew";
import { listPendingApprovals } from "@/lib/decisions-inbox";
import { loadLaneBoard } from "@/lib/lanes";
import { loadLaunchSetup } from "@/lib/launch-setup";
import { loadAutonomy } from "@/lib/autonomy";
import { AutonomyCard } from "@/components/home/AutonomyCard";
import { IntentOverlay } from "@/components/project/IntentOverlay";
import { DoneWithoutYouCard, LaunchProgressCard, ReviewQueueCard } from "@/components/home/LaunchHome";
import { ComingUp } from "@/components/home/ComingUp";
import { loadUpcoming } from "@/lib/upcoming";
import { projectRefs } from "@/lib/project-page";
import { loadLaunchProgress, loadLedger, loadReviewQueue } from "@/lib/launch-home";
import { loadSentryTargets } from "@/lib/sentry";
import { getCurrentTenant } from "@/lib/tenant";
import { describeTime } from "@/lib/cron-schedule";
import {
  costSummaryFor,
  getHeroEvent,
  headlineCounters,
  listActiveAgents,
  listAgentProfiles,
  listCrewHellos,
  listMeetings,
  listOpenQuestions,
  listOpenPrs,
  openPrApprovalLine,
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
  const visitCookie = (await cookies()).get(LAST_VISIT_KEY)?.value ?? null;
  const lastVisit = visitCookie && Number.isFinite(Date.parse(visitCookie)) ? visitCookie : null;
  // Initial paint server-rendered from a single snapshot. Client takes over
  // with TanStack Query 3-second polling after hydration.
  const openPrs = listOpenPrs();
  const [tenant, agents, profiles, cost, headline, questions, hero, meetings] = await Promise.all([
    getCurrentTenant(),
    listActiveAgents(),
    listAgentProfiles().catch(() => []),
    // #772: one scope for the read and its provenance.
    getCurrentTenant().then(async (t) => withProvenance(await costSummaryFor(t.tenant_id), t.tenant_id)),
    openPrs.then((prs) => headlineCounters(prs)),
    listOpenQuestions(),
    getHeroEvent(),
    listMeetings({ windowMinutes: 7 * 24 * 60 }),
  ]);
  // The "Meet your crew" overlay's member list: the same roster the
  // presence strip derives, with intros composed from stored profiles.
  const crewMembers = crewIntros(agents, profiles);
  // team-presets D6: members who said hello recently, so the overlay can
  // reopen for newcomers.
  const crewHellos = await listCrewHellos().catch(() => []);
  // One 24h window for both the digest and the feed below it, so the two
  // can't disagree about what happened.
  const awayEvents = await listRecentEvents({ limit: 200, windowMinutes: 24 * 60 });
  const [needsYou, siteHealth, sentryTargets, pendingApprovals, lanes, launchSetup, autonomy, launchProgress, reviewQueue, ledger] = await Promise.all([
    loadNeedsYou(sql(), tenant.tenant_id, tenant.founder),
    listSiteHealth(),
    loadSentryTargets(sql(), tenant.tenant_id),
    listPendingApprovals(sql(), tenant.tenant_id),
    loadLaneBoard(sql(), tenant.tenant_id),
    loadLaunchSetup(sql(), tenant.tenant_id),
    loadAutonomy(sql(), tenant.tenant_id),
    loadLaunchProgress(sql(), tenant.tenant_id),
    openPrs.then((prs) => loadReviewQueue(sql(), tenant.tenant_id, prs)),
    loadLedger(sql(), tenant.tenant_id),
  ]);
  // One loader feeds the Coming up card and the meetings panel's "Next" line, so
  // they cannot disagree about when the next standup is.
  const nowDate = new Date();
  const upcoming = await loadUpcoming(sql(), tenant, nowDate, 7);
  // project-direction A3: each project's page (what changed). Best-effort.
  const projects = await projectRefs(tenant.tenant_id).catch(() => []);
  const onboardingRecovery = await loadOnboardingRecovery(sql(), tenant.tenant_id, tenant.founder).catch(() => null);
  const nextRituals = (upcoming?.items ?? [])
    .filter((i) => i.kind === "ritual" && i.at !== null)
    .slice(0, 2)
    .map((i) => ({ label: i.project ? `${i.title} (${i.project})` : i.title, when: describeTime(new Date(i.at as string), nowDate) }));
  const digest = digestSince(awayEvents, needsYou, headline.merged_at, cost, siteHealth, lastVisit);
  // loadNeedsYou decides which decisions are waiting; the plan items and
  // their origin stamps come from the approvals read, matched by id.
  const pinned = needsYou.pending.flatMap((p) => pendingApprovals.filter((a) => a.decision_id === p.decision_id));
  // Platform and email alerts stay above the feed; otherwise the strip
  // follows it, since the decision is already pinned.
  const alerting = Boolean(needsYou.emailFailing) || (needsYou.platform?.length ?? 0) > 0;
  const prApprovalLine = openPrApprovalLine(await openPrs);
  const needsStrip = (
    <NeedsYouStrip data={needsYou} questionsHref={questionsInboxHref(tenant.founder)} prApprovalLine={prApprovalLine} />
  );

  return (
    <div className="relative flex min-h-screen">
      <Sidebar
        initialCost={cost}
        initialHeadline={headline}
        initialSite={{ ...siteHealth, targets: sentryTargets }}
      />
      <main className="relative flex-1 overflow-y-auto">
        <AmbientParticles />
        <VisitMarker />
        <div className="relative mx-auto flex w-full max-w-[1500px] flex-col gap-3 p-3 xl:p-4">
          {sp.welcome === "1" && (
            <div className="rounded-md border border-[var(--accent)] bg-[var(--accent)]/10 px-4 py-3 text-sm text-[var(--text-primary)]">
              Welcome. Check each project’s first analysis below.
              {tenant.plan === "free" && (
                <span className="text-[var(--text-muted)]">
                  {" "}
                  You&apos;re on the free sandbox (one project, a small
                  one-time budget). Approve the crew&apos;s sprint plan in
                  Decisions to see a real draft PR.
                </span>
              )}
            </div>
          )}
          {onboardingRecovery === null ? (
            <p className="text-sm text-[var(--text-muted)]">Project setup status is unavailable right now.</p>
          ) : onboardingRecovery.length > 0 && (
            <section aria-label="Project setup status" className="rounded-md border border-[var(--line)] p-4 text-sm">
              <h2 className="font-medium">Project setup</h2>
              <ul className="mt-2 space-y-2">
                {onboardingRecovery.map((row) => (
                  <li key={row.slug}>
                    <Link className="underline" href={`/hq/projects/${encodeURIComponent(row.slug)}`}>{row.name}</Link>
                    {": "}{row.analysis}
                    {row.unsavedGoals && (
                      <details>
                        <summary>Goals were not saved. Review the draft and retry in the project’s Your goals editor.</summary>
                        <p className="whitespace-pre-wrap">{row.unsavedGoals}</p>
                      </details>
                    )}
                  </li>
                ))}
              </ul>
            </section>
          )}
          {/* #347: the crew now, then one feed: what changed, the decision
              waiting on you, and events newest first. */}
          <PresenceStrip initialAgents={agents} />
          <MeetTheCrew members={crewMembers} tenantId={tenant.tenant_id} hellos={crewHellos} />
          <div className="flex flex-wrap items-center justify-end gap-x-3 gap-y-1">
            {projects.length > 0 && (
              <nav aria-label="Your projects" className="flex flex-wrap items-center gap-x-2 text-xs text-[var(--text-muted)]">
                <span>What changed:</span>
                {projects.map((p) => (
                  <span key={p.slug} className="inline-flex items-center gap-1">
                    <Link
                      href={`/hq/projects/${encodeURIComponent(p.slug)}`}
                      className="font-medium text-[var(--text-primary)] hover:text-[var(--accent)] hover:underline"
                    >
                      {p.name}
                    </Link>
                    {/* ten-sprint-plan task 2: the owner's goals, from the project's link. */}
                    <IntentOverlay project={p.slug} trigger="(goals)" />
                  </span>
                ))}
              </nav>
            )}
            <Link
              href="/hq/projects/add"
              className="text-xs font-medium text-[var(--text-muted)] hover:text-[var(--accent)] hover:underline"
            >
              Working on another repo? Add a project →
            </Link>
          </div>
          <AwayDigest
            initialDigest={digest}
            initialEvents={awayEvents}
            initialCost={cost}
            initialHeadline={headline}
            initialQuestions={questions}
            initialWaiting={needsYou.questions}
            initialSite={{ ...siteHealth, targets: sentryTargets }}
            sinceIso={digest.cutoffIso}
            firstVisit={lastVisit === null}
          />
          {alerting && needsStrip}
          {launchSetup !== null && launchSetup.length > 0 && <LaunchSetupCard rows={launchSetup} />}
          {/* Compactness: the four launch status cards are peers — two-up on
              wide screens instead of four full-width rows. Every card still
              renders, unchanged; only the stacking changes. */}
          <div className="grid grid-cols-1 gap-3 xl:grid-cols-2 xl:items-start">
            {launchProgress !== null && <LaunchProgressCard rows={launchProgress} />}
            {autonomy !== null && <AutonomyCard rows={autonomy} nowMs={Date.now()} />}
            {ledger !== null && <DoneWithoutYouCard rows={ledger} nowMs={Date.now()} />}
            {reviewQueue !== null && <ReviewQueueCard items={reviewQueue} nowMs={Date.now()} />}
          </div>
          <PendingDecisions items={pinned} total={needsYou.pendingTotal} initialHeadline={headline} />
          {/* Activity is the past, Coming up is the future: side by side on wide
              screens so neither costs a scroll; stacked with Coming up first
              (it is the shorter) on small ones. */}
          <div className="grid grid-cols-1 gap-4 xl:grid-cols-[minmax(0,1fr)_360px] xl:items-start">
            <section id="activity" aria-label="Activity" className="scroll-mt-16 min-w-0 xl:order-first">
              <NewSinceVisit initial={awayEvents} cutoffIso={digest.cutoffIso} firstVisit={lastVisit === null} agentNames={agentNameMap(agents)} />
            </section>
            <div className="order-first scroll-mt-16 xl:sticky xl:top-4 xl:order-last">
              <ComingUp result={upcoming} now={nowDate} />
            </div>
          </div>
          {lanes !== null && <LaneBoard initial={lanes} renderedAt={new Date().toISOString()} />}
          {!alerting && needsStrip}
          {/* Compactness: instructions + health evidence stack in one column,
              ask-the-crew beside them, instead of three full-width rows. */}
          <div className="grid grid-cols-1 gap-3 xl:grid-cols-2 xl:items-start">
            <div className="flex min-w-0 flex-col gap-3">
              <InstructionsCard pendingCount={needsYou.pendingTotal} />
              <HealthEvidence siteHealth={siteHealth} />
            </div>
            <AskCrew agents={agents} />
          </div>
          <details className="group rounded-xl border border-[var(--line)] bg-[var(--bg-surface)]/60 p-3">
            <summary className="cursor-pointer text-xs font-medium uppercase tracking-wider text-[var(--text-muted)] hover:text-[var(--text-primary)]">
              Crew &amp; meetings
            </summary>
            <div className="mt-3 flex flex-col gap-4">
              <HeroEvent event={hero} />
              <CompanyBenchMeetings agents={agents} meetings={meetings} next={nextRituals} />
              <Floor initial={agents} />
            </div>
          </details>
        </div>
      </main>
    </div>
  );
}
