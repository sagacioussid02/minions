import { NextResponse } from "next/server";
import { sql } from "@/lib/db";
import { getCurrentTenant } from "@/lib/tenant";
import { loadWaiting } from "@/lib/question-overlay";

export const dynamic = "force-dynamic";

/**
 * The owner's waiting questions, for the overlay (question-overlays D3).
 * #789 / #804: the rows, the counts the "1 of N" uses, and where each kind
 * continues all come from one snapshot. `after_q` / `after_m` continue the
 * questions or merge requests after a cursor the previous page returned.
 */
export async function GET(req: Request) {
  const tenant = await getCurrentTenant();
  const url = new URL(req.url);
  try {
    const out = await loadWaiting(sql(), tenant.tenant_id, {
      questions: url.searchParams.get("after_q"),
      merges: url.searchParams.get("after_m"),
    });
    return NextResponse.json(out);
  } catch (err) {
    console.error("[/api/questions/waiting]", err);
    return NextResponse.json({ questions: [], counts: null, remaining: null, next: null });
  }
}
