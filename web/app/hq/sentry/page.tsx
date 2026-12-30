import { SentryTargets } from "@/components/sentry/SentryTargets";
import { SiteHealthPanel } from "@/components/sentry/SiteHealthPanel";
import { sql } from "@/lib/db";
import { listSiteHealth } from "@/lib/queries";
import { checkCounts, loadSentryTargets } from "@/lib/sentry";
import { getCurrentTenant } from "@/lib/tenant";

export const dynamic = "force-dynamic";

export default async function SentryPage() {
  const tenant = await getCurrentTenant();
  const [siteHealth, targets] = await Promise.all([
    listSiteHealth(),
    loadSentryTargets(sql(), tenant.tenant_id),
  ]);
  const totalProjects = siteHealth.projects.length;
  // One as-of for the headline (#794 re-review): the same render-time
  // reclassification the panel below applies to its rows.
  const asOf = new Date();
  const counts = siteHealth.projects.map((p) => checkCounts(p, asOf));
  const verified = counts.reduce((n, c) => n + c.verified, 0);
  const totalChecks = counts.reduce((n, c) => n + c.total, 0);

  return (
    <div className="relative flex min-h-screen flex-col">
      <p className="px-4 pt-3 text-xs text-[var(--text-muted)]">
        {verified} / {totalChecks} checks verified · {totalProjects} projects
      </p>
      <main className="flex-1 overflow-y-auto p-4">
        <div className="mx-auto max-w-6xl space-y-4">
          <section>
            <h1 className="mb-1 text-lg font-semibold text-[var(--text-primary)]">
              Site health
            </h1>
            <p className="text-sm text-[var(--text-muted)]">
              Continuous monitoring of each project&apos;s production site and health checks,
              probed every 10 minutes.
            </p>
          </section>
          <SentryTargets targets={targets} />
          <SiteHealthPanel initial={siteHealth} quietWhenEmpty={targets.length > 0} />
        </div>
      </main>
    </div>
  );
}
