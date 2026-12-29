import { NextResponse } from "next/server";
import { costSummaryFor } from "@/lib/queries";
import { CostSummarySchema } from "@/lib/schemas";
import { buildInfo, dbEndpointLabel } from "@/lib/build-info";
import { readerConnectionString } from "@/lib/db";
import { safeRequestId, withProvenance } from "@/lib/cost-provenance";
import { getTenantId } from "@/lib/tenant";

export const dynamic = "force-dynamic";

// An authenticated, per-tenant answer: never shared or stored (#772).
const PRIVATE = { "Cache-Control": "private, no-store" };

export async function GET(req: Request) {
  const requestId = safeRequestId(req.headers.get("x-vercel-id"));
  try {
    // One scope: the tenant is resolved once, and the read and its
    // provenance both use it (#772).
    const tid = await getTenantId();
    const summary = await costSummaryFor(tid);
    return NextResponse.json(CostSummarySchema.parse(withProvenance(summary, tid, requestId)), {
      headers: PRIVATE,
    });
  } catch (err) {
    // Unreadable stays unavailable: no totals, never a default $0.00.
    // The serving deployment and database still identify the failure.
    console.error("[/api/cost]", requestId, err instanceof Error ? err.name : "error");
    const info = buildInfo();
    return NextResponse.json(
      {
        error: "spend unreadable",
        status: "unreadable",
        provenance: {
          deployment_id: info.deploymentId,
          env: info.env,
          commit: info.commit,
          db_label: dbEndpointLabel(readerConnectionString()),
          request_id: requestId,
        },
      },
      { status: 500, headers: PRIVATE },
    );
  }
}
