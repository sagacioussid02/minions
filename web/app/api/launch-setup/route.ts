import { NextRequest, NextResponse } from "next/server";
import { sql } from "@/lib/db";
import { loadLaunchSetup, parseSetupInput, saveLaunchSetup } from "@/lib/launch-setup";
import { getCurrentTenant } from "@/lib/tenant";

export const dynamic = "force-dynamic";

export async function GET() {
  try {
    const tenant = await getCurrentTenant();
    const rows = await loadLaunchSetup(sql(), tenant.tenant_id);
    if (rows === null) return NextResponse.json({ error: "launch setup unavailable" }, { status: 503 });
    return NextResponse.json({ projects: rows });
  } catch (err) {
    console.error("[/api/launch-setup GET]", err);
    return NextResponse.json({ error: "internal" }, { status: 500 });
  }
}

/** The owner's stage choice and launch brief. Their stage is final. */
export async function POST(req: NextRequest) {
  try {
    const tenant = await getCurrentTenant();
    const input = parseSetupInput(await req.json().catch(() => null));
    if (!input) return NextResponse.json({ error: "invalid" }, { status: 400 });
    const ok = await saveLaunchSetup(sql(), tenant.tenant_id, input, tenant.clerk_user_id);
    if (!ok) return NextResponse.json({ error: "not found" }, { status: 404 });
    return NextResponse.json({ ok: true });
  } catch (err) {
    console.error("[/api/launch-setup POST]", err);
    return NextResponse.json({ error: "internal" }, { status: 500 });
  }
}
