import { NextRequest, NextResponse } from "next/server";
import { getCurrentTenant } from "@/lib/tenant";
import { sql } from "@/lib/db";

export const dynamic = "force-dynamic";

/** The owner reports today's value for an outcome KPI (leadership-kpis task 4). */
export async function POST(req: NextRequest) {
  const tenant = await getCurrentTenant();
  const body = (await req.json().catch(() => null)) as {
    project?: unknown;
    key?: unknown;
    value?: unknown;
    unit?: unknown;
  } | null;
  const project = typeof body?.project === "string" ? body.project : "";
  const key = typeof body?.key === "string" ? body.key : "";
  if (!project || !key.startsWith("outcome:")) {
    return NextResponse.json({ error: "project and an outcome key required" }, { status: 400 });
  }
  if (typeof body?.value !== "number" || !Number.isFinite(body.value)) {
    return NextResponse.json({ error: "value must be a number" }, { status: 400 });
  }
  const unit = typeof body.unit === "string" ? body.unit.trim().slice(0, 20) : "";

  const db = sql();
  const found = (await db`
    UPDATE project_kpis SET unit = ${unit}
    WHERE tenant_id = ${tenant.tenant_id}::uuid AND project = ${project} AND key = ${key}
      AND kind = 'outcome'
    RETURNING key
  `) as { key: string }[];
  if (found.length === 0) return NextResponse.json({ error: "no such KPI" }, { status: 404 });

  await db`
    INSERT INTO kpi_values (tenant_id, project, key, day, value, samples, reason, evidence, computed_at)
    VALUES (${tenant.tenant_id}::uuid, ${project}, ${key}, (now() at time zone 'utc')::date,
            ${body.value}::double precision, 1, NULL, '["reported by you"]'::jsonb, now())
    ON CONFLICT (tenant_id, project, key, day)
    DO UPDATE SET value = EXCLUDED.value, computed_at = EXCLUDED.computed_at
  `;
  return NextResponse.json({ ok: true });
}
