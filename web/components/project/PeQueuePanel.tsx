import { peStateWords, type PeQuestion } from "@/lib/pe-queue";

export function PeQueuePanel({ questions }: { questions: PeQuestion[] }) {
  if (questions.length === 0) return null;
  return (
    <section
      aria-label="Design questions"
      className="rounded-xl border border-[var(--line)] bg-[var(--bg-surface)]/60 p-4"
    >
      <h2 className="text-xs uppercase tracking-wider text-[var(--text-muted)]">
        Design questions for the Principal Engineer
      </h2>
      <ul className="mt-2 flex flex-col gap-3 text-sm">
        {questions.map((q) => (
          <li key={q.id}>
            <p className="text-[var(--text-primary)]">{q.question}</p>
            {q.answer && <p className="mt-1 text-[var(--text-muted)]">{q.answer}</p>}
            <p className="mt-1 text-xs text-[var(--text-muted)]">
              {peStateWords(q)}
              {q.pr_url && (
                <>
                  {" · "}
                  <a href={q.pr_url} className="text-[var(--accent)] hover:underline">
                    Pull request
                  </a>
                </>
              )}
            </p>
          </li>
        ))}
      </ul>
    </section>
  );
}
