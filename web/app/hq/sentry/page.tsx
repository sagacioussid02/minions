import { SiteHealthPanel } from "@/components/sentry/SiteHealthPanel";
import { sql } from "@/lib/db";
import { listSiteHealth } from "@/lib/queries";
import { loadSentryTargets } from "@/lib/sentry";
import { getCurrentTenant } from "@/lib/tenant";

export const dynamic = "force-dynamic";

export default async function SentryPage() {
  const tenant = await getCurrentTenant();
  const [siteHealth, targets] = await Promise.all([
    listSiteHealth(),
    loadSentryTargets(sql(), tenant.tenant_id),
  ]);
  // The live Sentry view owns both the inventory and the check summary.
  // Seeding both together avoids a server-only headline diverging from
  // the refetched project cards (#810).
  return <SiteHealthPanel initial={{ ...siteHealth, targets }} />;
}
