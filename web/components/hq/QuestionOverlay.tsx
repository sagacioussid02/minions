"use client";

import { usePathname } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import {
  absorb,
  blocksWords,
  draftFor,
  effectiveHidden,
  freshState,
  isMergePrompt,
  kindsToRead,
  MAX_STALLS,
  type AnswerDrafts,
  type OverlayState,
  pageRequest,
  positionWords,
  requestParams,
  snoozeExpiryKey,
  snoozeRefreshDelay,
  snoozeRefreshDue,
  snoozeWatchActive,
  topToShow,
  type WaitingLoad,
  type WaitingQuestion,
  withDraft,
  withoutDraft,
} from "@/lib/question-overlay";
import { formatLocalDate } from "@/lib/time-format";

const HIDDEN_KEY = "minions.overlay.hidden";
// The inbox pages list every question already.
const INBOX_PATHS = ["/hq/decisions"];

/**
 * A question put away from the overlay, and when it comes back: the
 * deadline the snooze route persisted, not "for this session" (#833 r2).
 * The session copy is only the instant first layer — the server's
 * `snoozed_until` governs, an expired entry is pruned (and the read
 * restarted, since the question may outrank rows already read), and a
 * save that fails brings the question back with the failure said out
 * loud. This is an overlay snooze only; the crew's email nudges follow
 * their own schedule.
 */
type HiddenEntry = { id: string; until: number };

const SNOOZE_MS = 24 * 60 * 60 * 1000;

function liveHidden(entries: HiddenEntry[], now: number): string[] {
  return entries.filter((e) => e.until > now).map((e) => e.id);
}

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
 * default, or put it away — snoozed on the server until tomorrow or its
 * deadline, whichever is sooner (it stays in the inbox).
 */
export function QuestionOverlay() {
  const pathname = usePathname();
  const [state, setState] = useState<OverlayState>(() => freshState(null));
  const stateRef = useRef(state);
  stateRef.current = state;
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [hidden, setHidden] = useState<HiddenEntry[]>([]);
  const hiddenRef = useRef(hidden);
  hiddenRef.current = hidden;
  const [ready, setReady] = useState(false);
  // One draft per question (#833 r5): the automatic refresh can put a
  // different question on this card at any focus or tick, so the text is
  // keyed to the question it was typed on and only ever renders, submits
  // or clears for that question (lib/question-overlay: draftFor & co).
  const [drafts, setDrafts] = useState<AnswerDrafts>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // The card last shown, with the counts it was shown under (#833 r6).
  // A refresh restarts the read from page one, so until the re-read lands
  // there is no row the overlay may show — and returning nothing in
  // between unmounted the card, taking the owner's focus (and the
  // textarea's DOM node) with it. While a re-read is pending the last
  // card stays mounted exactly as it was; the fresh read replaces it the
  // moment it can show a row. Cleared when its question is answered or
  // put away, so a settled question never lingers as the fallback.
  const shownRef = useRef<{ q: WaitingQuestion; counts: OverlayState["counts"] } | null>(null);

  // #804 r3 (Dot): each kind keeps its own place and a done kind is never
  // read again; the top row shows only once no unread row can outrank it
  // (lib/question-overlay). The counts are never decremented here: after an
  // answer the overlay starts a fresh read, and an older read's answer is
  // dropped by its generation.
  const storeHidden = useCallback((next: HiddenEntry[]) => {
    setHidden(next);
    try {
      sessionStorage.setItem(HIDDEN_KEY, JSON.stringify(next));
    } catch {}
  }, []);

  const read = useCallback(async () => {
    const s = stateRef.current;
    const kinds = kindsToRead(s, liveHidden(hiddenRef.current, Date.now()));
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
      const raw = JSON.parse(sessionStorage.getItem(HIDDEN_KEY) ?? "[]") as unknown;
      const now = Date.now();
      // Entries are {id, until}; anything else (the old bare-id shape
      // carried no deadline) is dropped — if that put-away reached the
      // server, the snapshot itself leaves the row out while it lasts.
      setHidden(
        Array.isArray(raw)
          ? raw.filter(
              (e): e is HiddenEntry =>
                typeof e === "object" &&
                e !== null &&
                typeof (e as HiddenEntry).id === "string" &&
                typeof (e as HiddenEntry).until === "number" &&
                (e as HiddenEntry).until > now,
            )
          : [],
      );
    } catch {
      setHidden([]);
    }
    setReady(true);
  }, []);

  // When a put-away runs out, prune it and read from the start again: the
  // question whose snooze expired may outrank rows already read, and the
  // cursors only move forward within a read. Checked on focus and on a
  // timer, so a question left open in a tab comes back on time.
  //
  // The server's projected earliest snooze expiry is a second clock
  // (#833 r3): a browser holding no local put-away — a fresh one, or one
  // where the snooze was stamped from another device — has no entry of
  // its own to expire, yet the snooze still runs out. The projection each
  // snapshot carries says when; a timeout is armed for it below, and the
  // focus/timer checks apply it too. Each projection value restarts the
  // read at most once, so a snapshot that keeps reporting the same
  // expiry can't spin the overlay.
  //
  // And while any snooze is in force the same focus/timer checks restart
  // the read outright (#833 r4, snoozeWatchActive): a deadline shortened
  // after the last read can't be seen in the counts already held, so
  // waiting for the projected moment would sleep through it.
  const snoozeRestartRef = useRef<string | null>(null);
  const refreshExpired = useCallback(() => {
    const now = Date.now();
    const cur = hiddenRef.current;
    let restart = false;
    if (cur.some((e) => e.until <= now)) {
      storeHidden(cur.filter((e) => e.until > now));
      restart = true;
    }
    const counts = stateRef.current.counts;
    if (snoozeRefreshDue(counts, now) && counts?.nextSnooze !== snoozeRestartRef.current) {
      snoozeRestartRef.current = counts?.nextSnooze ?? null;
      restart = true;
    }
    // #833 r4: while any snooze is in force, re-read even when nothing
    // held has expired. A deadline shortened after the last read is
    // invisible in the counts already held — the projected wake moment
    // still points at the old deadline — so focus and the 30s tick below
    // restart the read for as long as the watch is active. Bounded by
    // those two triggers, and each restart is a fresh generation, so a
    // stale read's answer is dropped; a due server row then outranks any
    // local put-away (effectiveHidden below).
    if (!restart && snoozeWatchActive(counts, liveHidden(cur, now).length)) restart = true;
    if (restart) setState((cur2) => freshState(cur2));
  }, [storeHidden]);
  useEffect(() => {
    if (!ready) return;
    window.addEventListener("focus", refreshExpired);
    const t = setInterval(refreshExpired, 30_000);
    return () => {
      window.removeEventListener("focus", refreshExpired);
      clearInterval(t);
    };
  }, [ready, refreshExpired]);

  // Re-read at the projected expiry itself, not just on the next focus or
  // timer tick (#833 r3). Each projected expiry is armed once (#833 r6):
  // a browser whose clock runs ahead of the server's sees the same expiry
  // as due in every snapshot, and the r5 effect re-armed a timer for it on
  // every snapshot — the wake fired, re-read, and re-armed forever. The
  // fired expiry is remembered by value; only a different projection arms
  // again.
  const firedSnoozeRef = useRef<string | null>(null);
  useEffect(() => {
    if (!ready) return;
    const key = snoozeExpiryKey(state.counts);
    if (key === null || firedSnoozeRef.current === key) return;
    const delay = snoozeRefreshDelay(state.counts, Date.now());
    if (delay === null) return;
    const t = setTimeout(() => {
      firedSnoozeRef.current = key;
      refreshExpired();
    }, delay + 250);
    return () => clearTimeout(t);
  }, [ready, state.counts, refreshExpired]);

  // A local put-away never overrides a row that has become due (#833 r3):
  // if the deadline moved up after the snooze, the server shows the row
  // again and the card follows the server.
  const activeHidden = effectiveHidden(state.rows, liveHidden(hidden, Date.now()), Date.now());
  const toRead = kindsToRead(state, activeHidden).join();
  useEffect(() => {
    // Read the page each kind needs, one read at a time, until the top row is safe to show.
    if (ready && !loading && !loadError && toRead) void read();
  }, [ready, loading, loadError, toRead, state, read]);

  const hide = useCallback(
    (id: string) => {
      // A put-away question is gone, not pending: it must not resurface
      // as the refresh fallback while the reads it triggers are in
      // flight (#833 r6).
      if (shownRef.current?.q.id === id) shownRef.current = null;
      // Put it away at once, provisionally until the longest snooze the
      // server grants; the persisted deadline replaces the provisional
      // one when the save lands.
      storeHidden([
        ...hiddenRef.current.filter((e) => e.id !== id),
        { id, until: Date.now() + SNOOZE_MS },
      ]);
      setDrafts((cur) => withoutDraft(cur, id));
      setError(null);
      void (async () => {
        try {
          const r = await fetch("/api/questions/snooze", {
            method: "POST",
            headers: { "content-type": "application/json" },
            body: JSON.stringify({ question_id: id }),
          });
          if (!r.ok) throw new Error(String(r.status));
          const d = (await r.json()) as { snoozed_until?: string };
          const until = d.snoozed_until ? Date.parse(d.snoozed_until) : NaN;
          if (!Number.isFinite(until)) throw new Error("snooze without a deadline");
          storeHidden([...hiddenRef.current.filter((e) => e.id !== id), { id, until }]);
        } catch {
          // The put-away did not persist: bring the question back and say
          // so, instead of leaving it hidden on a save that never landed.
          storeHidden(hiddenRef.current.filter((e) => e.id !== id));
          setError("That put-away couldn't be saved, so the question is back. It also stays in your Decisions inbox.");
        }
      })();
    },
    [storeHidden],
  );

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
        // Clear only this question's draft: a slow answer can land after
        // the refresh has put another question — with its own draft typed
        // in the meantime — on the card (#833 r5).
        setDrafts((cur) => withoutDraft(cur, q.id));
        // The answered question is settled, not pending: it must not
        // resurface as the refresh fallback while the re-read it triggers
        // is in flight (#833 r6).
        if (shownRef.current?.q.id === q.id) shownRef.current = null;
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
  const live = topToShow(state, activeHidden);
  if (live) shownRef.current = { q: live, counts: state.counts };
  // While a re-read is pending — the fresh state a refresh restarts into,
  // or a read in flight — the last shown card stays mounted (#833 r6,
  // shownRef above). An error or a stall is NOT pending: the aside below
  // keeps precedence, exactly as before.
  const pending =
    !live && !loadError && !stalled && (loading || kindsToRead(state, activeHidden).length > 0);
  const shown = pending ? shownRef.current : null;
  const q = live ?? shown?.q ?? null;
  const counts = live ? state.counts : (shown?.counts ?? state.counts);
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
  // The text on this card is the displayed question's own draft — never
  // another question's, whatever the last refresh put on top (#833 r5).
  const draft = draftFor(drafts, q.id);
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
        onChange={(e) => setDrafts((cur) => withDraft(cur, q.id, e.target.value))}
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
