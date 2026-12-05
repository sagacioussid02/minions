import { NextRequest, NextResponse } from "next/server";
import { sql } from "@/lib/db";
import { getTenantId } from "@/lib/tenant";

export const dynamic = "force-dynamic";
const MAX_GUIDANCE = 4000;

export async function GET() {
  const tid = await getTenantId();
  const db = sql();
  const projects = await db`
    SELECT project, COALESCE(manifest_json->>'name', project) AS name,
           COALESCE(manifest_json->>'planning_guidance', '') AS guidance
    FROM tenant_projects WHERE tenant_id = ${tid} ORDER BY project
  `;
  return NextResponse.json({ projects });
}

export async function PUT(req: NextRequest) {
  const tid = await getTenantId();
  const body: unknown = await req.json().catch(() => null);
  if (
    typeof body !== "object" || body === null ||
    !("project" in body) || typeof body.project !== "string" ||
    !("guidance" in body) || typeof body.guidance !== "string" ||
    body.guidance.length > MAX_GUIDANCE
  ) {
    return NextResponse.json({ error: "Invalid project or guidance (maximum 4000 characters)" }, { status: 400 });
  }
  const db = sql();
  const rows = await db`
    UPDATE tenant_projects
    SET manifest_json = jsonb_set(manifest_json, '{planning_guidance}', to_jsonb(${body.guidance.trim()}::text))
    WHERE tenant_id = ${tid} AND project = ${body.project}
    RETURNING project
  `;
  if (rows.length === 0) {
    return NextResponse.json({ error: "Project not found" }, { status: 404 });
  }
  return NextResponse.json({ ok: true });
}
