import { NextRequest, NextResponse } from "next/server";
import { sql } from "@/lib/db";
import { enqueueJob, prReviewKey, wakeWorker } from "@/lib/jobs";
import { approveDecision, rejectDecision } from "@/lib/mutations";
import { getCurrentTenant } from "@/lib/tenant";

export const dynamic = "force-dynamic";

/**
 * The owner's answer on a dossier pull request (dossier-at-onboarding D5,
 * task 6). Only a pending `dossier_merge` of this workspace. Approving lets
 * the PR review sweep merge it (only if nobody pushed since and it changes
 * only the dossier); declining lets the sweep close it. Either way the sweep
 * is queued now instead of waiting for its next turn.
 */
export async function POST(req: NextRequest, { params }: { params: Promise<{ id: string }> }) {
  try {
    const { id } = await params;
    const body = (await req.json().catch(() => null)) as { action?: string } | null;
    const action = body?.action;
    if (action !== "approve" && action !== "decline") {
      return NextResponse.json({ error: "action must be approve or decline" }, { status: 400 });
    }
    if (!/^[0-9a-f-]{36}$/i.test(id)) return NextResponse.json({ error: "not found" }, { status: 404 });

    const tenant = await getCurrentTenant();
    const db = sql();
    const rows = (await db`
      SELECT type FROM decisions
      WHERE id = ${id}::uuid AND tenant_id = ${tenant.tenant_id}::uuid AND status = 'pending'
    `) as Array<{ type: string }>;
    if (rows[0]?.type !== "dossier_merge") {
      return NextResponse.json({ error: "no pending dossier decision with that id" }, { status: 404 });
    }

    const changed =
      action === "approve"
        ? await approveDecision(id, "approved: merge the dossier as it stands")
        : await rejectDecision(id, "declined: close the dossier PR, keep the dossier");
    if (!changed) {
      return NextResponse.json({ error: "no longer pending" }, { status: 409 });
    }

    if (!tenant.founder) {
      try {
        await enqueueJob(db, {
          tenantId: tenant.tenant_id,
          kind: "pr_review",
          project: null,
          dedupeKey: prReviewKey(tenant.tenant_id),
          payload: { source: "dossier_answer", decision_id: id },
        });
        await wakeWorker();
      } catch (err) {
        // The answer is saved; the scheduler's sweep acts on it at its next turn.
        console.error("[dossier answer] could not queue the PR review sweep", err);
      }
    }
    return NextResponse.json({ ok: true, id, action });
  } catch (err) {
    console.error("[dossier answer]", err);
    return NextResponse.json({ error: "internal" }, { status: 500 });
  }
}
