"use client";

import { usePathname } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import {
  absorb,
  blocksWords,
  freshState,
  isMergePrompt,
  kindsToRead,
  MAX_STALLS,
  type OverlayState,
  pageRequest,
  positionWords,
  requestParams,
  topToShow,
  type WaitingLoad,
  type WaitingQuestion,
} from "@/lib/question-overlay";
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
 * default, or put it away — hidden for this session at once and snoozed on
 * the server until tomorrow or its deadline (it stays in the inbox).
 */
export function QuestionOverlay() {
  const pathname = usePathname();
  const [state, setState] = useState<OverlayState>(() => freshState(null));
  const stateRef = useRef(state);
  stateRef.current = state;
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [hidden, setHidden] = useState<string[]>([]);
  const hiddenRef = useRef(hidden);
  hiddenRef.current = hidden;
  const [ready, setReady] = useState(false);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // #804 r3 (Dot): each kind keeps its own place and a done kind is never
  // read again; the top row shows only once no unread row can outrank it
  // (lib/question-overlay). The counts are never decremented here: after an
  // answer the overlay starts a fresh read, and an older read's answer is
  // dropped by its generation.
  const read = useCallback(async () => {
    const s = stateRef.current;
    const kinds = kindsToRead(s, hiddenRef.current);
    if (kinds.length === 0) return;
    setLoading(true);
    try {
      const r = await fetch(`/api/questions/waiting${requestParams(pageRequest(s, kinds))}`);
      if (!r.ok) throw new Error(String(r.status));
      const d = (await r.json()) as WaitingLoad;
      setState((cur) => absorb(cur, s.gen, d));
      setLoadError(null);
    } catch {
      // A failed read from an older generation says nothing about this one.
      if (stateRef.current.gen === s.gen) setLoadError("Couldn't load the next questions waiting on you.");
    } finally {
      setLoading(false);
    }
  }, []);
  useEffect(() => {
    try {
      setHidden(JSON.parse(sessionStorage.getItem(HIDDEN_KEY) ?? "[]") as string[]);
    } catch {
      setHidden([]);
    }
    setReady(true);
  }, []);

  const toRead = kindsToRead(state, hidden).join();
  useEffect(() => {
    // Read the page each kind needs, one read at a time, until the top row is safe to show.
    if (ready && !loading && !loadError && toRead) void read();
  }, [ready, loading, loadError, toRead, state, read]);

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
    // Persist the put-away server-side too (question-loop fix): the
    // session hide above is the instant first layer, but on its own the
    // same standing question resurfaced in every new browser session.
    // Fire-and-forget — a failed snooze changes nothing on screen.
    void fetch("/api/questions/snooze", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ question_id: id }),
    }).catch(() => {});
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
        setDraft("");
        // Read the counts and rows again from the start rather than guess them.
        setState((cur) => freshState(cur));
      } catch (e) {
        setError(e instanceof Error ? e.message : "failed");
      } finally {
        setBusy(false);
      }
    },
    [],
  );

  if (INBOX_PATHS.some((p) => pathname?.startsWith(p))) return null;
  const stalled = state.stalls >= MAX_STALLS;
  const q = topToShow(state, hidden);
  const counts = state.counts;
  if (!q) {
    if (!loadError && !stalled) return null;
    return (
      <aside
        aria-label="Questions for you"
        className="fixed bottom-4 right-4 z-40 w-[22rem] max-w-[calc(100vw-2rem)] rounded-xl border border-[var(--line)] bg-[var(--bg-surface)] p-4 text-sm shadow-lg"
      >
        <p className="text-xs text-red-500">
          {loadError ?? "The next questions waiting on you didn't load."} The Decisions page lists them all.
        </p>
        <button
          type="button"
          onClick={() => {
            setLoadError(null);
            if (stalled) setState((cur) => ({ ...cur, stalls: 0 }));
          }}
          className="mt-2 rounded-md border border-[var(--line)] px-3 py-1 text-xs text-[var(--text-primary)]"
        >
          Try again
        </button>
      </aside>
    );
  }
  const clock = deadline(q);
  return (
    <aside
      aria-label="A question for you"
      className="fixed bottom-4 right-4 z-40 w-[22rem] max-w-[calc(100vw-2rem)] rounded-xl border border-[var(--line)] bg-[var(--bg-surface)] p-4 text-sm shadow-lg"
    >
      <p className="text-xs uppercase tracking-wider text-[var(--text-muted)]">
        {isMergePrompt(q) ? "A merge request for you" : "A question for you"} · {q.project}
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
      {(stalled || loadError) && (
        <p className="mt-1 text-xs text-red-500">
          The rest of the waiting list didn&apos;t load, so an earlier one may be waiting. The Decisions page lists them all.
        </p>
      )}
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
