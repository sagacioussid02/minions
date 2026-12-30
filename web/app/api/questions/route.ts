import { NextResponse } from "next/server";
import { sql } from "@/lib/db";
import { mapOpenQuestions, openQuestionsMeta, openQuestionsQuery, type OpenQuestionsPage } from "@/lib/queries";
import { foldSnapshot, parseCursor, waitingSnapshotQuery } from "@/lib/questions-waiting";
import { getTenantId } from "@/lib/tenant";
import { QuestionSchema } from "@/lib/schemas";

export const dynamic = "force-dynamic";

type Tag = (strings: TemplateStringsArray, ...values: unknown[]) => Promise<unknown>;

/**
 * The crew's questions for Decisions and the inbox. #804 (Dot): the waiting
 * counts and the rows under them are read in ONE read-only repeatable-read
 * transaction, so a question settled between two reads can't make them
 * disagree. `?kind=questions|merges&after=<cursor>` continues one waiting
 * kind after the last row a page returned; `remaining` says how many of
 * each kind are still after the rows returned.
 */
export async function GET(req: Request) {
  try {
    const url = new URL(req.url);
    const kind = url.searchParams.get("kind");
    const after = parseCursor(url.searchParams.get("after"));
    const page: OpenQuestionsPage | null =
      (kind === "questions" || kind === "merges") && after ? { kind, after } : null;
    if ((kind !== null || url.searchParams.has("after")) && !page) {
      return NextResponse.json({ error: "kind must be questions or merges, with a valid cursor" }, { status: 400 });
    }
    const tid = await getTenantId();
    const s = sql();
    const [snap, rows] = (await s.transaction(
      (tx) => [
        waitingSnapshotQuery(tx as unknown as Tag, tid, { limit: 0 }) as never,
        openQuestionsQuery(tx as unknown as Tag, tid, page) as never,
      ],
      { readOnly: true, isolationLevel: "RepeatableRead" },
    )) as unknown as [unknown, unknown];
    const waiting = foldSnapshot(snap).counts;
    const validated = mapOpenQuestions(rows).map((q) => QuestionSchema.parse(q));
    const meta = openQuestionsMeta(rows);
    const listed = (merge: boolean) => validated.filter((q) => q.cursor && (q.kind === "merge_pr") === merge).length;
    const remaining = {
      questions: page && page.kind !== "questions" ? 0 : Math.max(meta.questionsAfter - listed(false), 0),
      merges: page && page.kind !== "merges" ? 0 : Math.max(meta.mergesAfter - listed(true), 0),
    };
    return NextResponse.json({ questions: validated, waiting, remaining });
  } catch (err) {
    console.error("[/api/questions]", err);
    return NextResponse.json(
      { error: err instanceof Error ? err.message : "internal" },
      { status: 500 },
    );
  }
}
