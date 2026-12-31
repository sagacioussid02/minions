"use client";

import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { AnswerForm } from "@/components/crew/QuestionsInbox";
import { splitQuestions } from "@/lib/decisions-inbox";
import {
  applyMorePage,
  countsMoved,
  countWords,
  freshMorePages,
  type MorePages,
  type QuestionsWaiting,
  type WaitingKind,
} from "@/lib/questions-waiting";
import type { Question } from "@/lib/schemas";

type Remaining = { questions: number; merges: number };
type QuestionsResponse = { questions: Question[]; waiting?: QuestionsWaiting; remaining?: Remaining };

async function fetchQuestions(params = ""): Promise<QuestionsResponse> {
  const r = await fetch(`/api/questions${params}`, { cache: "no-store" });
  if (!r.ok) throw new Error("could not load questions");
  return r.json();
}

/**
 * The crew's escalations and questions, answerable in place (#287, part D).
 * #804 (Dot): the headline count and the first page of each kind are one
 * server snapshot, both kinds in the one priority every surface uses. When a
 * kind has more than one page, it says how many more wait and continues
 * after its last row; any refresh reads page one again rather than guess.
 */
export function CrewQuestions() {
  const [extra, setExtra] = useState<MorePages<Question>>(() => freshMorePages<Question>(0));
  // #804 r4 (Dot): one request per kind at a time, a generation that a
  // refresh of page one moves on, and a sequence so a late answer never
  // overwrites a newer count.
  const gen = useRef(0);
  const seq = useRef(0);
  const inFlight = useRef(new Set<WaitingKind>());
  const [moreError, setMoreError] = useState<string | null>(null);
  const q = useQuery({
    queryKey: ["questions"],
    queryFn: () => fetchQuestions(),
    // While later pages are open, don't swap page one under them.
    refetchInterval: extra.rows.length ? false : 15000,
  });
  const fetchedAt = q.dataUpdatedAt;
  useEffect(() => {
    gen.current += 1;
    inFlight.current.clear();
    setExtra(freshMorePages<Question>(gen.current));
  }, [fetchedAt]);
  if (q.isError) {
    return <p className="text-xs text-red-400">Could not load the crew&apos;s questions.</p>;
  }
  if (q.isLoading) return null;
  const seen = new Set((q.data?.questions ?? []).map((x) => x.id));
  const all = [...(q.data?.questions ?? []), ...extra.rows.filter((x) => !seen.has(x.id))];
  const { escalations, questions, merges, settled } = splitQuestions(all);
  // #789: the headline is the server's one waiting count, the same number
  // Home and the overlay show; the sections below list the rows.
  // #804 r3 (Dot): each Show more is a later snapshot. The headline takes the
  // newest counts, and says so when they moved since page one, rather than
  // pair page one's count with later rows.
  const first = q.data?.waiting;
  const waiting = extra.waiting ?? first;
  const moved = countsMoved(first, extra.waiting);
  const remaining: Remaining = extra.remaining ?? q.data?.remaining ?? { questions: 0, merges: 0 };
  const listedQuestions = escalations.length + questions.length;
  const more = async (kind: WaitingKind) => {
    if (inFlight.current.has(kind)) return; // a second click waits for the first
    const rows = kind === "merges" ? merges : [...escalations, ...questions];
    const last = rows.filter((x) => x.cursor).map((x) => x.cursor as string).sort().at(-1);
    if (!last) return;
    const myGen = gen.current;
    const mySeq = (seq.current += 1);
    inFlight.current.add(kind);
    setMoreError(null);
    try {
      const d = await fetchQuestions(`?kind=${kind}&after=${encodeURIComponent(last)}`);
      const left = d.remaining?.[kind];
      // A page without its count is no proof nothing is left: say so, never show zero.
      if (typeof left !== "number" || !d.waiting) throw new Error("no count");
      const waitingNow = d.waiting;
      setExtra((e) =>
        applyMorePage(e, {
          gen: myGen,
          seq: mySeq,
          kind,
          rows: d.questions,
          left,
          waiting: waitingNow,
          shownIds: seen,
          fallbackRemaining: remaining,
        }),
      );
    } catch {
      if (myGen === gen.current) setMoreError("Could not load more. Refresh the page to read them again.");
    } finally {
      if (myGen === gen.current) inFlight.current.delete(kind);
    }
  };
  return (
    <>
      {waiting && (
        <p data-waiting-total={waiting.total} className="text-sm text-[var(--text-primary)]">
          {countWords(waiting) ?? "Nothing waiting on you from the crew."}
          {(remaining.questions > 0 || remaining.merges > 0) && (
            <span className="ml-1 text-xs text-[var(--text-muted)]">
              (showing the first {listedQuestions} question{listedQuestions === 1 ? "" : "s"}
              {merges.length > 0 || remaining.merges > 0
                ? ` and ${merges.length} merge request${merges.length === 1 ? "" : "s"}`
                : ""}
              )
            </span>
          )}
        </p>
      )}
      {!waiting && (
        <p className="text-sm text-[var(--text-muted)]">The count of what waits on you couldn&apos;t be read.</p>
      )}
      {moved && (
        <p className="text-xs text-[var(--text-muted)]" data-counts-moved>
          The counts changed while you read, so some rows above may already be settled.{" "}
          <button type="button" onClick={() => void q.refetch()} className="text-[var(--accent)] hover:underline">
            Read the list again
          </button>
        </p>
      )}
      {moreError && <p className="text-xs text-red-400">{moreError}</p>}
      <QuestionSection
        id="escalations"
        title="Escalations"
        hint="What the crew couldn't resolve on its own."
        items={escalations}
        empty="Nothing escalated to you."
        tone="danger"
      />
      <QuestionSection
        id="questions"
        title="Questions from your crew"
        hint="Answer to unblock them. Unanswered, the PO decides by the deadline shown."
        items={questions}
        empty="No questions waiting on you."
        tone="accent"
        remaining={remaining.questions}
        onMore={() => void more("questions")}
      />
      {(merges.length > 0 || remaining.merges > 0) && (
        <QuestionSection
          id="merge-requests"
          title="Merge requests waiting on you"
          hint="The crew asked you to merge these. Check each PR's current checks and review before you merge."
          items={merges}
          empty=""
          tone="accent"
          remaining={remaining.merges}
          onMore={() => void more("merges")}
        />
      )}
      {settled.length > 0 && (
        <QuestionSection
          id="settled-questions"
          title="Recently settled"
          hint="Decided by the crew or dropped. Not waiting on you — answering one reopens it."
          items={settled}
          empty=""
          tone="muted"
        />
      )}
    </>
  );
}

function QuestionSection({
  id,
  title,
  hint,
  items,
  empty,
  tone,
  remaining = 0,
  onMore,
}: {
  id: string;
  title: string;
  hint: string;
  items: Question[];
  empty: string;
  tone: "danger" | "accent" | "muted";
  remaining?: number;
  onMore?: () => void;
}) {
  const border =
    items.length === 0 || tone === "muted"
      ? "border-[var(--line)]"
      : tone === "danger"
        ? "border-[var(--state-danger)]/50"
        : "border-[var(--accent)]/50";
  return (
    <section id={id} aria-label={title} data-count={items.length} className={`scroll-mt-16 rounded-xl border ${border} p-4`}>
      <h2 className="flex items-center gap-2 text-xs uppercase tracking-wider text-[var(--text-muted)]">
        {title}
        <span className="rounded bg-[var(--bg-surface)] px-1.5 font-mono text-[10px]">{items.length}</span>
      </h2>
      <p className="mb-3 mt-1 text-xs text-[var(--text-muted)]">{hint}</p>
      {items.length === 0 ? (
        <p className="text-sm text-[var(--text-muted)]">{empty}</p>
      ) : (
        <ul className="flex flex-col gap-4">
          {items.map((item) => (
            <li key={item.id}>
              <AnswerForm q={item} />
            </li>
          ))}
        </ul>
      )}
      {remaining > 0 && (
        <p className="mt-3 text-xs text-[var(--text-muted)]" data-remaining={remaining}>
          {remaining} more waiting.{" "}
          {onMore && (
            <button type="button" onClick={onMore} className="text-[var(--accent)] hover:underline">
              Show more
            </button>
          )}
        </p>
      )}
    </section>
  );
}
