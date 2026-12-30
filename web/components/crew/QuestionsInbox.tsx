"use client";

import Link from "next/link";
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { isWaitingQuestion } from "@/lib/decisions-inbox";
import { formatLocalDate } from "@/lib/time-format";
import { askerOf } from "@/lib/question-asker";
import { kickoffProjectOf } from "@/lib/kickoff-question";
import { type QuestionsWaiting } from "@/lib/questions-waiting";
import { type Question } from "@/lib/schemas";

async function fetchQuestions(): Promise<{ questions: Question[]; waiting?: QuestionsWaiting }> {
  const r = await fetch("/api/questions", { cache: "no-store" });
  if (!r.ok) throw new Error("could not load questions");
  return r.json();
}

/**
 * Questions the crew is blocked on, answerable in place. Hidden when there
 * are none, unless `showEmpty` (the Operator page, where it is the point).
 */
export function QuestionsInbox({ showEmpty = false }: { showEmpty?: boolean } = {}) {
  const q = useQuery({ queryKey: ["questions"], queryFn: fetchQuestions, refetchInterval: 15000 });
  // /api/questions also carries recently settled rows (answering one
  // reopens it); only the waiting set counts as "waiting on you" — the
  // same WAITING_QUESTION_STATUSES Home and Decisions use.
  const all = q.data?.questions ?? [];
  const open = all.filter(isWaitingQuestion);
  const settled = all.filter((item) => !isWaitingQuestion(item));
  if (q.isError) {
    return <p className="text-xs text-red-400">Could not load the crew&apos;s questions.</p>;
  }
  if (open.length === 0) {
    if (!showEmpty || q.isLoading) return null;
    return (
      <section
        id="questions"
        aria-label="Questions for you"
        className="rounded-xl border border-[var(--line)] p-4 text-sm text-[var(--text-muted)]"
      >
        No questions waiting on you.
      </section>
    );
  }
  return (
    <section
      id="questions"
      aria-label="Questions for you"
      className="rounded-xl border border-[var(--accent)]/50 bg-[var(--accent)]/5 p-4"
    >
      <h2 className="mb-3 flex items-center gap-2 text-xs uppercase tracking-wider text-[var(--text-muted)]">
        Questions for you
        {/* #789: the server's one waiting count (questions; merge requests apart). */}
        <span className="rounded bg-[var(--bg-surface)] px-1.5 font-mono text-[10px]">
          {q.data?.waiting?.total ?? open.filter((item) => item.kind !== "merge_pr").length}
        </span>
        {(q.data?.waiting?.mergeRequests ?? 0) > 0 && (
          <span className="normal-case tracking-normal">
            · {q.data?.waiting?.mergeRequests} merge request{q.data?.waiting?.mergeRequests === 1 ? "" : "s"}
          </span>
        )}
      </h2>
      <ul className="flex flex-col gap-4">
        {open.map((item) => (
          <li key={item.id}>
            <AnswerForm q={item} />
          </li>
        ))}
      </ul>
      {settled.length > 0 && (
        <>
          <h3 className="mb-3 mt-5 text-[10px] uppercase tracking-wider text-[var(--text-muted)]">
            Recently settled — answering reopens
          </h3>
          <ul className="flex flex-col gap-4">
            {settled.map((item) => (
              <li key={item.id}>
                <AnswerForm q={item} />
              </li>
            ))}
          </ul>
        </>
      )}
    </section>
  );
}

export function AnswerForm({ q }: { q: Question }) {
  const qc = useQueryClient();
  const [answer, setAnswer] = useState("");
  const send = useMutation({
    mutationFn: async () => {
      const r = await fetch("/api/questions/answer", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ question_id: q.id, answer }),
      });
      const j = (await r.json().catch(() => ({}))) as { error?: string };
      if (!r.ok) throw new Error(j.error ?? `failed (${r.status})`);
    },
    onSuccess: () => {
      setAnswer("");
      void qc.invalidateQueries({ queryKey: ["questions"] });
      void qc.invalidateQueries({ queryKey: ["work-requests"] });
    },
  });
  const kickoffProject = q.status === "decided" || q.status === "dropped" ? null : kickoffProjectOf(q);
  const kickoff = useMutation({
    mutationFn: async () => {
      const r = await fetch("/api/questions/kickoff", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ question_id: q.id }),
      });
      const j = (await r.json().catch(() => ({}))) as { error?: string };
      if (!r.ok) throw new Error(j.error ?? `failed (${r.status})`);
    },
    onSuccess: () => void qc.invalidateQueries({ queryKey: ["questions"] }),
  });
  return (
    <form
      className="flex flex-col gap-2"
      onSubmit={(e) => {
        e.preventDefault();
        if (answer.trim()) send.mutate();
      }}
    >
      <AskerLine q={q} />
      {/* Question text can originate from the crew/LLM: rendered as text only. */}
      <p className="whitespace-pre-wrap text-sm">{q.question}</p>
      {q.why && <p className="whitespace-pre-wrap text-xs text-[var(--text-muted)]">Why: {q.why}</p>}
      {q.default_answer && (
        <p className="whitespace-pre-wrap text-xs text-[var(--text-muted)]">
          If you don&apos;t answer: {q.default_answer}
        </p>
      )}
      {questionClock(q) && <p className="text-xs text-[var(--text-muted)]">{questionClock(q)}</p>}
      <QuestionMeta q={q} />
      {q.recommendation && q.status !== "decided" && (
        <p className="whitespace-pre-wrap text-xs text-[var(--text-muted)]">
          CTO&apos;s recommendation: {q.recommendation}
        </p>
      )}
      {kickoffProject && (
        <div className="flex flex-col gap-1">
          <button
            type="button"
            onClick={() => kickoff.mutate()}
            disabled={kickoff.isPending || send.isPending}
            className="self-start rounded-md border border-[var(--accent)] bg-[var(--accent)]/10 px-3 py-1.5 text-xs uppercase tracking-wider disabled:opacity-40"
          >
            {kickoff.isPending ? "Starting…" : "Approve & run kickoff"}
          </button>
          <p className="text-[11px] text-[var(--text-muted)]">
            Runs it for you, no CLI needed. The crew drafts the charter (a few cents of model
            use) and it waits for your approval before anything is built.
          </p>
          {kickoff.isError && (
            <p role="alert" className="text-xs text-red-400">
              {(kickoff.error as Error).message}
            </p>
          )}
        </div>
      )}
      <div className="flex gap-2">
        <input
          value={answer}
          onChange={(e) => setAnswer(e.target.value)}
          maxLength={2000}
          aria-label={`Answer: ${q.question}`}
          className="flex-1 rounded border border-[var(--line)] bg-[var(--bg-surface)] px-2 py-1.5 text-sm"
        />
        <button
          type="submit"
          disabled={!answer.trim() || send.isPending}
          className="rounded-md border border-[var(--accent)] bg-[var(--accent)]/10 px-3 text-xs uppercase tracking-wider disabled:opacity-40"
        >
          {send.isPending ? "…" : answerLabel(q)}
        </button>
      </div>
      {send.isError && (
        <p role="alert" className="text-xs text-red-400">
          {(send.error as Error).message}
        </p>
      )}
    </form>
  );
}

/** Who is asking: a named crew member with role and team, or the system process. */
export function AskerLine({ q }: { q: Question }) {
  const asker = askerOf(q.asker_role, q.asker_display_name);
  return (
    <div className="text-xs text-[var(--text-muted)]">
      {q.project} ·{" "}
      {asker.kind === "crew" ? (
        <>
          {asker.name && <span className="font-medium text-[var(--text-primary)]">{asker.name}</span>}
          {asker.name ? " · " : ""}
          {asker.title}, {asker.team} asks
        </>
      ) : (
        <>
          <span className="font-medium text-[var(--text-primary)]">Raised by the system</span> · {asker.process}
        </>
      )}
    </div>
  );
}

/** What happens if the owner stays silent (question-deadlines D1). Null before the PO asks. */
export function questionClock(q: Question, now: Date = new Date()): string | null {
  if (q.status === "decided") {
    const who = q.decided_by === "cto" ? "The CTO" : "The Product Owner";
    return `${who} decided: ${q.decision ?? "(see the meeting)"}. Answer to override it.`;
  }
  if (q.status === "dropped") {
    return `Dropped: ${q.dropped_reason ?? "no answer in time"}. Answer it to reopen.`;
  }
  if (!q.decide_at) return null;
  const at = new Date(q.decide_at);
  const day = formatLocalDate(at, { weekday: true });
  const late = at.getTime() <= now.getTime();
  if (q.direction_id) {
    return late
      ? "The crew is going ahead on its default; it is listed as an assumption in the direction."
      : `On ${day} the crew goes ahead on its default unless you answer.`;
  }
  if (q.authority === "owner") {
    return late
      ? "High risk: past its deadline, it is dropped on the next sweep unless you answer."
      : `High risk: only you can decide. Dropped on ${day} unless you answer.`;
  }
  return late
    ? "The Product Owner is deciding this now. You'll be told and can override."
    : `The Product Owner decides on ${day} unless you answer.`;
}

/** The button says what answering does: override a crew decision, reopen a drop. */
export function answerLabel(q: Question): string {
  if (q.status === "decided") return "override";
  if (q.status === "dropped") return "reopen";
  return "answer";
}

/** Risk, who holds it, reminders sent: the clock's context (question-deadlines D7). */
export function questionFacts(q: Question): string[] {
  const facts: string[] = [];
  if (q.risk) facts.push(`${q.risk} risk`);
  if (q.authority === "owner") facts.push("only you decide");
  else if (q.authority === "cto") facts.push("with the CTO");
  const n = q.nudges_sent ?? 0;
  if (n > 0) facts.push(`reminded ${n}×`);
  return facts;
}

function QuestionMeta({ q }: { q: Question }) {
  const facts = questionFacts(q);
  if (facts.length === 0 && !q.meeting_run_id) return null;
  return (
    <p className="flex flex-wrap gap-x-2 text-[11px] text-[var(--text-muted)]">
      {facts.map((f) => (
        <span key={f}>{f}</span>
      ))}
      {q.meeting_run_id && (
        <Link
          href={`/hq/meetings/${encodeURIComponent(q.meeting_run_id)}`}
          className="underline hover:text-[var(--accent)]"
        >
          see the meeting
        </Link>
      )}
    </p>
  );
}
