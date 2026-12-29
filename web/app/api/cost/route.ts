import { NextResponse } from "next/server";
import { costSummary } from "@/lib/queries";
import { CostSummarySchema } from "@/lib/schemas";
import { buildInfo, servingDbEndpointLabel } from "@/lib/build-info";
import { safeRequestId, withProvenance } from "@/lib/cost-provenance";
import { getTenantId } from "@/lib/tenant";

export const dynamic = "force-dynamic";

// An authenticated, per-tenant answer: never shared or stored (#772).
const PRIVATE = { "Cache-Control": "private, no-store" };

export async function GET(req: Request) {
  const requestId = safeRequestId(req.headers.get("x-vercel-id"));
  try {
    const [summary, tid] = await Promise.all([costSummary(), getTenantId()]);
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
          db_label: servingDbEndpointLabel(),
          request_id: requestId,
        },
      },
      { status: 500, headers: PRIVATE },
    );
  }
}
