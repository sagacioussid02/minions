import { NextRequest, NextResponse } from "next/server";
import { sql } from "@/lib/db";
import { parseAutonomyInput, saveAutonomy } from "@/lib/autonomy";
import { getCurrentTenant } from "@/lib/tenant";

export const dynamic = "force-dynamic";

/** The owner's autonomy choice for one project: consent, pause, or a test notification. */
export async function POST(req: NextRequest) {
  try {
    const tenant = await getCurrentTenant();
    const input = parseAutonomyInput(await req.json().catch(() => null));
    if (!input) return NextResponse.json({ error: "invalid" }, { status: 400 });
    const ok = await saveAutonomy(sql(), tenant.tenant_id, input, tenant.clerk_user_id);
    if (!ok) return NextResponse.json({ error: "not found" }, { status: 404 });
    return NextResponse.json({ ok: true });
  } catch (err) {
    console.error("[/api/autonomy POST]", err);
    return NextResponse.json({ error: "internal" }, { status: 500 });
  }
}
