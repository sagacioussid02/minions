"use client";

import { useQuery } from "@tanstack/react-query";
import { AnswerForm } from "@/components/crew/QuestionsInbox";
import { splitQuestions } from "@/lib/decisions-inbox";
import type { Question } from "@/lib/schemas";

async function fetchQuestions(): Promise<{ questions: Question[] }> {
  const r = await fetch("/api/questions", { cache: "no-store" });
  if (!r.ok) throw new Error("could not load questions");
  return r.json();
}

/** The crew's escalations and questions, answerable in place (#287, part D). */
export function CrewQuestions() {
  const q = useQuery({ queryKey: ["questions"], queryFn: fetchQuestions, refetchInterval: 15000 });
  if (q.isError) {
    return <p className="text-xs text-red-400">Could not load the crew&apos;s questions.</p>;
  }
  if (q.isLoading) return null;
  const { escalations, questions, settled } = splitQuestions(q.data?.questions ?? []);
  return (
    <>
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
      />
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
}: {
  id: string;
  title: string;
  hint: string;
  items: Question[];
  empty: string;
  tone: "danger" | "accent" | "muted";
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
    </section>
  );
}
