import { NextResponse } from "next/server";
import { sql } from "@/lib/db";
import { listSiteHealth } from "@/lib/queries";
import { SiteHealthSchema } from "@/lib/schemas";
import { loadSentryTargets } from "@/lib/sentry";
import { getCurrentTenant } from "@/lib/tenant";

export const dynamic = "force-dynamic";

// Samples and targets together (#300): the sidebar and the Home strip read
// the same two inputs, so they can't disagree about a site.
export async function GET() {
  try {
    const tenant = await getCurrentTenant();
    const [data, targets] = await Promise.all([
      listSiteHealth(),
      loadSentryTargets(sql(), tenant.tenant_id),
    ]);
    return NextResponse.json({ ...SiteHealthSchema.parse(data), targets });
  } catch (err) {
    console.error("[/api/site-health]", err);
    return NextResponse.json(
      { error: err instanceof Error ? err.message : "internal" },
      { status: 500 },
    );
  }
}
