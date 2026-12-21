import { NextRequest, NextResponse } from "next/server";
import { approveDecision, recordEngineerDispatch } from "@/lib/mutations";
import { getCurrentTenant } from "@/lib/tenant";
import { dispatchTenantWorkflow } from "@/lib/actions-dispatch";
import { sql } from "@/lib/db";
import { dispatchViaActions, enqueueJob, executeKey, wakeWorker } from "@/lib/jobs";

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

    // Tenant approvals queue an execute_approved job in this request (C6).
    // The job row is the durable record: it runs even if everything after
    // this insert fails. Then a best-effort wake starts a worker now (A18);
    // with MINIONS_DISPATCH_VIA_ACTIONS=1 the pre-queue workflow is
    // dispatched instead (cutover fallback). The founder's approvals ride
    // the org repo's crons and are unchanged.
    const tenant = await getCurrentTenant();
    if (!tenant.founder) {
      let queued = true;
      try {
        await enqueueJob(sql(), {
          tenantId: tenant.tenant_id,
          kind: "execute_approved",
          project: null,
          dedupeKey: executeKey(tenant.tenant_id, id),
          payload: { decision_id: id, source: "approval" },
        });
      } catch (err) {
        queued = false;
        console.error("[approve] could not queue the engineer run", err);
      }

      const dispatched = dispatchViaActions()
        ? await dispatchTenantWorkflow("tenant_execute_approved.yml", {
            tenant_id: tenant.tenant_id,
          })
        : queued && (await wakeWorker());
      try {
        await recordEngineerDispatch(id, queued || dispatched);
      } catch (err) {
        // The approval itself is saved; the card falls back to the backstop text.
        console.error("[approve] could not record dispatch state", err);
      }

      if (!queued) {
        return NextResponse.json({
          ok: true,
          id,
          job: "failed",
          warning:
            "Approval saved, but the engineer run could not be queued. The hourly safety-net sweep will pick it up.",
        });
      }
      if (dispatchViaActions() && !dispatched) {
        return NextResponse.json({
          ok: true,
          id,
          job: "queued",
          warning:
            "Approval saved. The engineer run could not be started right away; the hourly backstop sweep will pick it up.",
        });
      }
      return NextResponse.json({ ok: true, id, job: "queued" });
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
