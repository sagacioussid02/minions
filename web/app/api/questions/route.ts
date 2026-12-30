import { NextResponse } from "next/server";
import { sql } from "@/lib/db";
import { listOpenQuestions } from "@/lib/queries";
import { waitingQuestionCounts } from "@/lib/questions-waiting";
import { getTenantId } from "@/lib/tenant";
import { QuestionSchema } from "@/lib/schemas";

export const dynamic = "force-dynamic";

export async function GET() {
  try {
    const [qs, waiting] = await Promise.all([
      listOpenQuestions(),
      // #789: the count every surface shows, never the list's length.
      getTenantId().then((tid) => waitingQuestionCounts(sql(), tid)),
    ]);
    const validated = qs.map((q) => QuestionSchema.parse(q));
    return NextResponse.json({ questions: validated, waiting });
  } catch (err) {
    console.error("[/api/questions]", err);
    return NextResponse.json(
      { error: err instanceof Error ? err.message : "internal" },
      { status: 500 },
    );
  }
}
