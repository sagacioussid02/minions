import { SiteHealthPanel } from "@/components/sentry/SiteHealthPanel";
import { listSiteHealth } from "@/lib/queries";

export const dynamic = "force-dynamic";

export default async function SentryPage() {
  const siteHealth = await listSiteHealth();
  const totalProjects = siteHealth.projects.length;
  const healthy = siteHealth.projects.filter((p) => p.ok).length;

  return (
    <div className="relative flex min-h-screen flex-col">
      <p className="px-6 pt-4 text-xs text-[var(--text-muted)]">
        {healthy} / {totalProjects} projects green
      </p>
      <main className="flex-1 overflow-y-auto p-6">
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
          <SiteHealthPanel initial={siteHealth} />
        </div>
      </main>
    </div>
  );
}
