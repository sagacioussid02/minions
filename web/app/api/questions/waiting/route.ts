import { NextResponse } from "next/server";
import { sql } from "@/lib/db";
import { getCurrentTenant } from "@/lib/tenant";
import { loadWaiting } from "@/lib/question-overlay";

export const dynamic = "force-dynamic";

/** The owner's waiting questions, for the overlay (question-overlays D3). */
export async function GET() {
  const tenant = await getCurrentTenant();
  try {
    return NextResponse.json({ questions: await loadWaiting(sql(), tenant.tenant_id) });
  } catch (err) {
    console.error("[/api/questions/waiting]", err);
    return NextResponse.json({ questions: [] });
  }
}
