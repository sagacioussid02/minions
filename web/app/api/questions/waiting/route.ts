import { NextResponse } from "next/server";
import { sql } from "@/lib/db";
import { getCurrentTenant } from "@/lib/tenant";
import { loadWaiting } from "@/lib/question-overlay";
import { parseCursor, type WaitingKind } from "@/lib/questions-waiting";

export const dynamic = "force-dynamic";

/**
 * The owner's waiting questions, for the overlay (question-overlays D3).
 * #789 / #804: the rows, the counts the "1 of N" uses, and where each kind
 * continues all come from one snapshot. `after_q` / `after_m` continue the
 * questions or merge requests after a cursor the previous page returned;
 * `only=questions|merges` pages that kind alone, so a kind that is done is
 * never read from its start again. A cursor that doesn't parse is refused,
 * never read as page one.
 */
export async function GET(req: Request) {
  const url = new URL(req.url);
  const only = url.searchParams.get("only");
  const afterQ = url.searchParams.get("after_q");
  const afterM = url.searchParams.get("after_m");
  if (
    (only !== null && only !== "questions" && only !== "merges") ||
    (afterQ !== null && !parseCursor(afterQ)) ||
    (afterM !== null && !parseCursor(afterM))
  ) {
    return NextResponse.json({ error: "only must be questions or merges, and cursors must be ones a page returned" }, { status: 400 });
  }
  const tenant = await getCurrentTenant();
  try {
    const out = await loadWaiting(sql(), tenant.tenant_id, {
      questions: afterQ,
      merges: afterM,
      only: only as WaitingKind | null,
    });
    return NextResponse.json(out);
  } catch (err) {
    console.error("[/api/questions/waiting]", err);
    return NextResponse.json({ error: "could not read the waiting questions" }, { status: 500 });
  }
}
