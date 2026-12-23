import { NextRequest, NextResponse } from "next/server";
import { getCurrentTenant } from "@/lib/tenant";
import { sql } from "@/lib/db";
import { dispatchTenantWorkflow } from "@/lib/actions-dispatch";
import { KICKOFF_REPO, KICKOFF_WORKFLOW, kickoffProjectOf } from "@/lib/kickoff-question";

export const dynamic = "force-dynamic";

const UUID = /^[0-9a-f-]{36}$/i;

/**
 * "Approve & run" on a "no active charter" question: starts the project's
 * kickoff meeting in the backend (the same as `minions kickoff <project>`), so
 * the owner needs no CLI. The charter it drafts still waits for approval as a
 * Decision. The question is answered only after the run was accepted.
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
    SELECT payload->>'question' AS question, payload->>'project' AS project
    FROM questions
    WHERE id = ${questionId} AND tenant_id = ${tenant.tenant_id}
      AND status IN ('open', 'escalated', 'asked')
  `) as { question: string | null; project: string | null }[];
  if (rows.length === 0) {
    return NextResponse.json({ error: "not found or already answered" }, { status: 409 });
  }
  const project = kickoffProjectOf({
    question: rows[0].question ?? "",
    project: rows[0].project ?? "",
  });
  if (!project) {
    return NextResponse.json({ error: "not a missing-charter question" }, { status: 400 });
  }

  const started = await dispatchTenantWorkflow(KICKOFF_WORKFLOW, { project }, KICKOFF_REPO);
  if (!started) {
    return NextResponse.json(
      { error: "could not start the kickoff; try again, or run `minions kickoff` yourself" },
      { status: 502 },
    );
  }

  const at = new Date().toISOString();
  await db`
    UPDATE questions
    SET status = 'answered',
        payload = payload || jsonb_build_object('status', 'answered',
            'answer', ${`Approved from the console: kickoff started for ${project}.`}::text,
            'answered_by', 'operator'::text, 'answered_at', ${at}::text)
    WHERE id = ${questionId} AND tenant_id = ${tenant.tenant_id}
      AND status IN ('open', 'escalated', 'asked')
  `;
  return NextResponse.json({ ok: true, project });
}
