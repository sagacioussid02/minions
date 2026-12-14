import { NextRequest, NextResponse } from "next/server";
import { sql } from "@/lib/db";
import { getCurrentTenant } from "@/lib/tenant";
import { endWarRoom, warRoomEnabled } from "@/lib/war-room";

export const dynamic = "force-dynamic";

/** End the caller's active war room (#178). */
export async function POST(req: NextRequest) {
  if (!warRoomEnabled()) {
    return NextResponse.json({ error: "War Room mode is not enabled" }, { status: 404 });
  }
  let body: { reason?: unknown } = {};
  try {
    body = await req.json();
  } catch {
    /* no body is fine */
  }
  if (body.reason !== undefined && (typeof body.reason !== "string" || body.reason.length > 500)) {
    return NextResponse.json({ error: "reason must be a string of at most 500 characters" }, { status: 400 });
  }
  const reason = (typeof body.reason === "string" && body.reason.trim()) || "ended by owner";
  const tenant = await getCurrentTenant();
  const ended = await endWarRoom(sql(), tenant.tenant_id, reason);
  if (!ended) return NextResponse.json({ error: "No war room is running" }, { status: 404 });
  return NextResponse.json({ ended: true });
}
