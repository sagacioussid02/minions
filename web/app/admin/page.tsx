import Link from "next/link";
import { redirect } from "next/navigation";
import { QuestionsInbox } from "@/components/crew/QuestionsInbox";
import { sql } from "@/lib/db";
import { readOpsHealth } from "@/lib/ops-health";
import { getCurrentTenant } from "@/lib/tenant";

export const dynamic = "force-dynamic";
export const metadata = { title: "Operator" };

/**
 * The platform operator's own workflows, in one place (#287): the crew's
 * questions waiting on the operator, and the platform surfaces (GitHub App,
 * incidents). Founder-only. Tenant owners never see it: what a tenant's
 * crew asks its owner is the product's core loop and lives in the tenant's
 * console, not here.
 */
export default async function OperatorPage() {
  const tenant = await getCurrentTenant();
  if (!tenant.founder) redirect("/hq");
  const health = await readOpsHealth(sql(), new Date());
  const openIncidents = health.incidents.filter((i) => i.status !== "resolved").length;

  return (
    <main className="min-h-screen bg-[var(--bg-canvas)] p-6">
      <div className="mx-auto max-w-5xl space-y-6">
        <header>
          <h1 className="text-lg font-semibold text-[var(--text-primary)]">Operator</h1>
          <p className="text-sm text-[var(--text-muted)]">
            Platform workflows that only you see: what the crew is waiting on you for, and the
            platform itself.
          </p>
        </header>

        <QuestionsInbox showEmpty />

        <section aria-label="Platform" className="grid gap-3 sm:grid-cols-2">
          <OperatorCard
            href="/admin/incidents"
            title="Incidents"
            line={
              openIncidents === 0
                ? "No open incidents."
                : `${openIncidents} open incident${openIncidents === 1 ? "" : "s"}.`
            }
            tone={openIncidents === 0 ? "muted" : "attention"}
          />
          <OperatorCard
            href="/admin/github-app"
            title="GitHub App"
            line="The App customers install from onboarding: configure or rotate it."
            tone="muted"
          />
          <OperatorCard
            href="/admin/tenants"
            title="Tenant preview"
            line="See HQ exactly as a tenant sees it — read-only, one click in and out."
            tone="muted"
          />
        </section>
      </div>
    </main>
  );
}

function OperatorCard({
  href,
  title,
  line,
  tone,
}: {
  href: string;
  title: string;
  line: string;
  tone: "muted" | "attention";
}) {
  return (
    <Link
      href={href}
      data-operator-card={title}
      className={`block rounded-xl border bg-[var(--bg-elevated)] p-4 text-sm transition hover:border-[var(--accent)]/60 ${
        tone === "attention" ? "border-[var(--state-warn)]/60" : "border-[var(--line)]"
      }`}
    >
      <div className="font-medium text-[var(--text-primary)]">{title}</div>
      <div className={tone === "attention" ? "mt-1 text-[var(--state-warn)]" : "mt-1 text-[var(--text-muted)]"}>
        {line}
      </div>
    </Link>
  );
}
