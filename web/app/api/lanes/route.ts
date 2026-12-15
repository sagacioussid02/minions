import { NextResponse } from "next/server";
import { sql } from "@/lib/db";
import { loadLaneBoard } from "@/lib/lanes";
import { getCurrentTenant } from "@/lib/tenant";

export const dynamic = "force-dynamic";

// The same read Home renders on first paint, so the board and the page agree.
export async function GET() {
  try {
    const tenant = await getCurrentTenant();
    const board = await loadLaneBoard(sql(), tenant.tenant_id);
    if (board === null) return NextResponse.json({ error: "lanes unavailable" }, { status: 503 });
    return NextResponse.json({ projects: board });
  } catch (err) {
    console.error("[/api/lanes]", err);
    return NextResponse.json(
      { error: err instanceof Error ? err.message : "internal" },
      { status: 500 },
    );
  }
}
