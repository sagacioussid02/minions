import { NextRequest, NextResponse } from "next/server";
import { approveDecision, recordEngineerDispatch } from "@/lib/mutations";
import { getCurrentTenant } from "@/lib/tenant";
import { dispatchTenantWorkflow } from "@/lib/actions-dispatch";

export const dynamic = "force-dynamic";

export async function POST(
  req: NextRequest,
  { params }: { params: Promise<{ id: string }> },
) {
  try {
    const { id } = await params;
    let body: { reason?: string } = {};
    try {
      body = await req.json();
    } catch {
      /* no body is fine */
    }
    if (
      body?.reason !== undefined &&
      (typeof body.reason !== "string" || body.reason.length > 4000)
    ) {
      return NextResponse.json({ error: "reason must be a string of at most 4000 characters" }, { status: 400 });
    }
    const changed = await approveDecision(id, body?.reason?.trim() || undefined);
    if (!changed) {
      return NextResponse.json(
        { error: "decision not found or no longer pending", id },
        { status: 404 },
      );
    }

    // Tenant approvals dispatch a tenant-scoped execute-approved sweep
    // immediately, so the real draft PR appears in minutes. The founder's own
    // approvals ride the org repo's Mon/Wed/Fri cron, so no dispatch there.
    // The outcome is stored on the decision so the card keeps showing it
    // (#197). A failed dispatch is not lost: the hourly tenant sweep picks
    // up every approved, unexecuted tenant decision.
    const tenant = await getCurrentTenant();
    if (!tenant.founder) {
      const dispatched = await dispatchTenantWorkflow("tenant_execute_approved.yml", {
        tenant_id: tenant.tenant_id,
      });
      try {
        await recordEngineerDispatch(id, dispatched);
      } catch (err) {
        // The approval itself is saved; the card falls back to the backstop text.
        console.error("[approve] could not record dispatch state", err);
      }
      if (!dispatched) {
        return NextResponse.json({
          ok: true,
          id,
          warning:
            "Approval saved. The engineer run could not be started right away; the hourly backstop sweep will pick it up.",
        });
      }
    }

    return NextResponse.json({ ok: true, id });
  } catch (err) {
    console.error("[approve]", err);
    return NextResponse.json(
      { error: err instanceof Error ? err.message : "internal" },
      { status: 500 },
    );
  }
}
