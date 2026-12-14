import { NextRequest, NextResponse } from "next/server";
import { sql } from "@/lib/db";
import { getCurrentTenant } from "@/lib/tenant";
import {
  declareWarRoom,
  getLiveWarRoom,
  validateDeclare,
  warRoomProjects,
} from "@/lib/war-room";

export const dynamic = "force-dynamic";

/** The caller's live war room (#178), or `{ room: null }`. */
export async function GET() {
  const tenant = await getCurrentTenant();
  const room = await getLiveWarRoom(sql(), tenant.tenant_id);
  return NextResponse.json({ room });
}

/** Declare a war room on one of the caller's projects. */
export async function POST(req: NextRequest) {
  let body: unknown;
  try {
    body = await req.json();
  } catch {
    return NextResponse.json({ error: "body must be JSON" }, { status: 400 });
  }
  const tenant = await getCurrentTenant();
  const db = sql();
  const projects = await warRoomProjects(db, tenant.tenant_id, tenant.founder);
  const checked = validateDeclare(body, projects);
  if (!checked.ok) return NextResponse.json({ error: checked.error }, { status: 400 });
  const result = await declareWarRoom(db, tenant.tenant_id, checked.value, "owner");
  if (!result.ok) {
    return NextResponse.json(
      { error: "A war room is already running. End it before declaring another." },
      { status: 409 },
    );
  }
  return NextResponse.json({ room: result.room }, { status: 201 });
}
