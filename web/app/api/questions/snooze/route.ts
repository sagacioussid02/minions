import { NextRequest, NextResponse } from "next/server";
import { getCurrentTenant } from "@/lib/tenant";
import { sql } from "@/lib/db";
import { snoozeQuestion } from "@/lib/question-snooze";

export const dynamic = "force-dynamic";

const UUID = /^[0-9a-f-]{36}$/i;

/**
 * "Not now" on the question overlay, persisted (question-loop fix): the
 * overlay's session hide is only a first layer — a standing question used
 * to resurface in every new browser session. This stamps `snoozed_until`
 * on the question row's payload via lib/question-snooze — one atomic
 * UPDATE that derives the clamp from the row as it stands at write time,
 * so the snooze never runs past the question's own deadline and a due
 * question cannot be snoozed at all. The waiting snapshot
 * (lib/questions-waiting) leaves the row out of the overlay's pages until
 * the snooze passes. It is an overlay snooze only: the row stays in the
 * Decisions inbox, still counts as waiting, and the crew's email nudges
 * do not read it.
 */
export async function POST(req: NextRequest) {
  const tenant = await getCurrentTenant();
  const body = (await req.json().catch(() => null)) as { question_id?: string } | null;
  const questionId = body?.question_id;
  if (!questionId || !UUID.test(questionId)) {
    return NextResponse.json({ error: "invalid question id" }, { status: 400 });
  }

  const done = await snoozeQuestion(sql(), tenant.tenant_id, questionId);
  if (!done) {
    return NextResponse.json(
      { error: "not found, already settled, or already due" },
      { status: 409 },
    );
  }
  return NextResponse.json({ ok: true, snoozed_until: done.snoozed_until });
}
