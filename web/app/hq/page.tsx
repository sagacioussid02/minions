import { Floor } from "@/components/floor/Floor";
import { River } from "@/components/river/River";
import { Sidebar } from "@/components/sidebar/Sidebar";
import { HeroEvent } from "@/components/hero/HeroEvent";
import { CompanyBenchMeetings } from "@/components/bench/CompanyBenchMeetings";
import { AmbientParticles } from "@/components/AmbientParticles";
import { NeedsYouStrip } from "@/components/home/NeedsYouStrip";
import { sql } from "@/lib/db";
import { loadNeedsYou, questionsInboxHref } from "@/lib/needs-you";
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
  const [needsYou, siteHealth, sentryTargets] = await Promise.all([
    loadNeedsYou(sql(), tenant.tenant_id, tenant.founder),
    listSiteHealth(),
    loadSentryTargets(sql(), tenant.tenant_id),
  ]);
  const site = siteTile(siteHealth, sentryTargets);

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
          {/* #243: what needs the owner first, then what happened; the crew
              roster and meetings are reference material, so they fold away. */}
          <NeedsYouStrip
            data={needsYou}
            cost={cost}
            site={site}
            questionsHref={questionsInboxHref(tenant.founder)}
          />
          <section id="activity" aria-label="Activity" className="scroll-mt-16">
            <River initial={events} />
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
