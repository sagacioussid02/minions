"use client";

import { usePathname } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import {
  blocksWords,
  isMergePrompt,
  positionWords,
  visible,
  type WaitingQuestion,
} from "@/lib/question-overlay";
import type { QuestionsWaiting } from "@/lib/questions-waiting";
import { formatLocalDate } from "@/lib/time-format";

const HIDDEN_KEY = "minions.overlay.hidden";
// The inbox pages list every question already.
const INBOX_PATHS = ["/hq/decisions"];

function deadline(q: WaitingQuestion): string | null {
  if (!q.decide_at) return null;
  const at = new Date(q.decide_at);
  const day = formatLocalDate(at, { weekday: true });
  const late = at.getTime() <= Date.now();
  if (q.direction_id) return late ? "Past its deadline: the crew goes ahead on the default." : `On ${day} the crew goes ahead on the default.`;
  if (q.authority === "owner") return late ? "Past its deadline: dropped on the next sweep unless you answer." : `Only you can decide this. Dropped on ${day} unless you answer.`;
  return late ? "The Product Owner is deciding this now." : `The Product Owner decides on ${day} unless you answer.`;
}

/**
 * Waiting questions as a non-blocking overlay on every HQ page (R10): a card
 * in the corner, no backdrop, so the page stays usable. Answer, go with the
 * default, or put it away for this session (it stays in the inbox).
 */
export function QuestionOverlay() {
  const pathname = usePathname();
  const [all, setAll] = useState<WaitingQuestion[]>([]);
  const [counts, setCounts] = useState<QuestionsWaiting | null>(null);
  const [hidden, setHidden] = useState<string[]>([]);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    try {
      setHidden(JSON.parse(sessionStorage.getItem(HIDDEN_KEY) ?? "[]") as string[]);
    } catch {
      setHidden([]);
    }
    fetch("/api/questions/waiting")
      .then((r) => (r.ok ? r.json() : { questions: [] }))
      .then((d: { questions?: WaitingQuestion[]; counts?: QuestionsWaiting | null }) => {
        setAll(d.questions ?? []);
        setCounts(d.counts ?? null);
      })
      .catch(() => setAll([]));
  }, []);

  const hide = useCallback((id: string) => {
    setHidden((h) => {
      const next = [...h, id];
      try {
        sessionStorage.setItem(HIDDEN_KEY, JSON.stringify(next));
      } catch {}
      return next;
    });
    setDraft("");
    setError(null);
  }, []);

  const answer = useCallback(
    async (q: WaitingQuestion, text: string) => {
      setBusy(true);
      setError(null);
      try {
        const r = await fetch("/api/questions/answer", {
          method: "POST",
          headers: { "content-type": "application/json" },
          body: JSON.stringify({ question_id: q.id, answer: text }),
        });
        if (!r.ok) throw new Error(((await r.json().catch(() => ({}))) as { error?: string }).error ?? "failed");
        setAll((qs) => qs.filter((x) => x.id !== q.id));
        // One fewer waiting, in the same count Home shows.
        setCounts((c) =>
          c
            ? isMergePrompt(q)
              ? { ...c, readyToMerge: Math.max((c.readyToMerge ?? 0) - 1, 0) }
              : { ...c, total: Math.max(c.total - 1, 0) }
            : c,
        );
        setDraft("");
      } catch (e) {
        setError(e instanceof Error ? e.message : "failed");
      } finally {
        setBusy(false);
      }
    },
    [],
  );

  if (INBOX_PATHS.some((p) => pathname?.startsWith(p))) return null;
  const shown = visible(all, hidden);
  const q = shown[0];
  if (!q) return null;
  const clock = deadline(q);
  return (
    <aside
      aria-label="A question for you"
      className="fixed bottom-4 right-4 z-40 w-[22rem] max-w-[calc(100vw-2rem)] rounded-xl border border-[var(--line)] bg-[var(--bg-surface)] p-4 text-sm shadow-lg"
    >
      <p className="text-xs uppercase tracking-wider text-[var(--text-muted)]">
        {isMergePrompt(q) ? "A PR ready for you to merge" : "A question for you"} · {q.project}
        {positionWords(q, counts) && <span> · {positionWords(q, counts)}</span>}
      </p>
      <p className="mt-2 font-medium text-[var(--text-primary)]">{q.question}</p>
      {q.why && <p className="mt-2 text-xs text-[var(--text-muted)]">Why it matters: {q.why}</p>}
      {q.default_answer && (
        <p className="mt-1 text-xs text-[var(--text-muted)]">If you don&apos;t answer: {q.default_answer}</p>
      )}
      {clock && <p className="mt-1 text-xs text-[var(--text-muted)]">{clock}</p>}
      <p className="mt-1 text-xs text-[var(--text-muted)]">What waits: {blocksWords(q.blocks)}</p>
      <textarea
        aria-label="Your answer"
        value={draft}
        onChange={(e) => setDraft(e.target.value)}
        rows={2}
        maxLength={2000}
        className="mt-3 w-full rounded-md border border-[var(--line)] bg-transparent p-2 text-sm text-[var(--text-primary)]"
        placeholder="Your answer"
      />
      {error && <p className="mt-1 text-xs text-red-500">{error}</p>}
      <div className="mt-2 flex flex-wrap gap-2">
        <button
          type="button"
          disabled={busy || !draft.trim()}
          onClick={() => answer(q, draft.trim())}
          className="rounded-md bg-[var(--accent)] px-3 py-1 text-xs text-white disabled:opacity-50"
        >
          Answer
        </button>
        {q.default_answer && (
          <button
            type="button"
            disabled={busy}
            onClick={() => answer(q, q.default_answer as string)}
            className="rounded-md border border-[var(--line)] px-3 py-1 text-xs text-[var(--text-primary)] disabled:opacity-50"
          >
            Go with the default
          </button>
        )}
        <button
          type="button"
          disabled={busy}
          onClick={() => hide(q.id)}
          className="rounded-md px-3 py-1 text-xs text-[var(--text-muted)] hover:text-[var(--text-primary)]"
        >
          Not now
        </button>
      </div>
    </aside>
  );
}
