import { NextResponse } from "next/server";
import { sql } from "@/lib/db";
import { getCurrentTenant } from "@/lib/tenant";
import { loadWaiting } from "@/lib/question-overlay";
import { waitingQuestionCounts } from "@/lib/questions-waiting";

export const dynamic = "force-dynamic";

/** The owner's waiting questions, for the overlay (question-overlays D3). */
export async function GET() {
  const tenant = await getCurrentTenant();
  try {
    const db = sql();
    // #789: the rows and the count the "1 of N" uses, by one definition.
    const [questions, counts] = await Promise.all([
      loadWaiting(db, tenant.tenant_id),
      waitingQuestionCounts(db, tenant.tenant_id),
    ]);
    return NextResponse.json({ questions, counts });
  } catch (err) {
    console.error("[/api/questions/waiting]", err);
    return NextResponse.json({ questions: [], counts: null });
  }
}
