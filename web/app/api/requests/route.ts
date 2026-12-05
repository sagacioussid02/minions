import { NextRequest, NextResponse } from "next/server";
import { getCurrentTenant } from "@/lib/tenant";
import { sql } from "@/lib/db";

export const dynamic = "force-dynamic";

/**
 * The one-off request worker is not present in this deployment. Do not
 * accept requests that cannot be processed.
 */
export async function POST() {
  await getCurrentTenant();
  return NextResponse.json(
    { error: "One-off requests are unavailable; use project guidance for future planning." },
    { status: 503 },
  );
}

/** Status of the signed-in tenant's requests (newest first), or one by ?id=. */
export async function GET(req: NextRequest) {
  const tenant = await getCurrentTenant();
  const id = req.nextUrl.searchParams.get("id");
  if (id && !/^[0-9a-f-]{36}$/i.test(id)) {
    return NextResponse.json({ error: "invalid id" }, { status: 400 });
  }
  const db = sql();
  const rows = (id
    ? await db`
        SELECT id, project, text, status, question_ids, result, created_at
        FROM work_requests WHERE tenant_id = ${tenant.tenant_id} AND id = ${id}
      `
    : await db`
        SELECT id, project, text, status, question_ids, result, created_at
        FROM work_requests WHERE tenant_id = ${tenant.tenant_id}
        ORDER BY created_at DESC LIMIT 50
      `) as { id: string; question_ids: string[] }[];

  // Attach the crew's clarifying questions so the console can answer them inline.
  const qids = rows.flatMap((r) => r.question_ids ?? []);
  const qrows = qids.length
    ? ((await db`
        SELECT id, status, payload->>'question' AS question, payload->>'answer' AS answer
        FROM questions WHERE tenant_id = ${tenant.tenant_id} AND id = ANY(${qids})
      `) as { id: string; status: string; question: string; answer: string | null }[])
    : [];
  const byId = new Map(qrows.map((q) => [q.id, q]));
  return NextResponse.json({
    requests: rows.map((r) => ({
      ...r,
      questions: (r.question_ids ?? []).flatMap((q) => (byId.has(q) ? [byId.get(q)] : [])),
    })),
  });
}
