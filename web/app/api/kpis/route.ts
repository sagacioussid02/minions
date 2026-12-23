import { NextRequest, NextResponse } from "next/server";
import { getCurrentTenant } from "@/lib/tenant";
import { sql } from "@/lib/db";

export const dynamic = "force-dynamic";

/** The owner sets a KPI's target, or turns it off or on (leadership-kpis task 3). */
export async function POST(req: NextRequest) {
  const tenant = await getCurrentTenant();
  const body = (await req.json().catch(() => null)) as {
    project?: unknown;
    key?: unknown;
    target?: unknown;
    active?: unknown;
  } | null;
  const project = typeof body?.project === "string" ? body.project : "";
  const key = typeof body?.key === "string" ? body.key : "";
  if (!project || !key) return NextResponse.json({ error: "project and key required" }, { status: 400 });

  const hasTarget = body !== null && "target" in body;
  const hasActive = body !== null && "active" in body;
  if (!hasTarget && !hasActive) return NextResponse.json({ error: "nothing to change" }, { status: 400 });
  if (hasTarget && body.target !== null && (typeof body.target !== "number" || !Number.isFinite(body.target))) {
    return NextResponse.json({ error: "target must be a number or null" }, { status: 400 });
  }
  if (hasActive && typeof body.active !== "boolean") {
    return NextResponse.json({ error: "active must be true or false" }, { status: 400 });
  }

  const db = sql();
  const updated = (await db`
    UPDATE project_kpis
    SET target = CASE WHEN ${hasTarget} THEN ${(hasTarget ? body.target : null) as number | null}::double precision ELSE target END,
        active = CASE WHEN ${hasActive} THEN ${(hasActive ? body.active : true) as boolean}::boolean ELSE active END,
        set_by = 'owner'
    WHERE tenant_id = ${tenant.tenant_id}::uuid AND project = ${project} AND key = ${key}
    RETURNING key
  `) as { key: string }[];
  if (updated.length === 0) return NextResponse.json({ error: "no such KPI" }, { status: 404 });
  return NextResponse.json({ ok: true });
}
