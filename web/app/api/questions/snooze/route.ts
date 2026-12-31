import { NextRequest, NextResponse } from "next/server";
import { getCurrentTenant } from "@/lib/tenant";
import { sql } from "@/lib/db";

export const dynamic = "force-dynamic";

const UUID = /^[0-9a-f-]{36}$/i;
const SNOOZE_MS = 24 * 60 * 60 * 1000;

/**
 * "Not now" on the question overlay, persisted (question-loop fix): the
 * overlay's session hide is only a first layer — a standing question used
 * to resurface in every new browser session. This stamps `snoozed_until`
 * on the question row's payload, and the waiting query
 * (lib/questions-waiting) leaves the row out until it passes. The snooze
 * never runs past the question's own deadline: if the crew would act on
 * the default sooner, the question comes back at that deadline instead.
 * The row stays in the Decisions inbox either way.
 */
export async function POST(req: NextRequest) {
  const tenant = await getCurrentTenant();
  const body = (await req.json().catch(() => null)) as { question_id?: string } | null;
  const questionId = body?.question_id;
  if (!questionId || !UUID.test(questionId)) {
    return NextResponse.json({ error: "invalid question id" }, { status: 400 });
  }

  const db = sql();
  const rows = (await db`
    SELECT payload->>'decide_at' AS decide_at FROM questions
    WHERE id = ${questionId} AND tenant_id = ${tenant.tenant_id}
      AND status IN ('open', 'escalated', 'asked')
  `) as { decide_at: string | null }[];
  if (rows.length === 0) {
    return NextResponse.json({ error: "not found or already settled" }, { status: 409 });
  }

  const now = Date.now();
  let until = now + SNOOZE_MS;
  const decideAt = rows[0].decide_at ? Date.parse(rows[0].decide_at) : NaN;
  if (Number.isFinite(decideAt) && decideAt > now && decideAt < until) until = decideAt;
  const snoozedUntil = new Date(until).toISOString();

  const updated = (await db`
    UPDATE questions
    SET payload = payload || jsonb_build_object('snoozed_until', ${snoozedUntil}::text)
    WHERE id = ${questionId} AND tenant_id = ${tenant.tenant_id}
      AND status IN ('open', 'escalated', 'asked')
    RETURNING id
  `) as { id: string }[];
  if (updated.length === 0) {
    return NextResponse.json({ error: "not found or already settled" }, { status: 409 });
  }
  return NextResponse.json({ ok: true, snoozed_until: snoozedUntil });
}
