/**
 * The owner's waiting questions, for the overlay (question-overlays D3):
 * asked or escalated, not answered, nearest deadline first, each with what
 * it holds up. `blocksOf` mirrors `questions.ask.blocks_of` in Python.
 */

export type WaitingQuestion = {
  id: string;
  project: string;
  status: string;
  question: string;
  why: string | null;
  default_answer: string | null;
  decide_at: string | null;
  created_at: string;
  authority: string | null;
  direction_id: string | null;
  blocks: string;
  /** merge_pr for a merge request waiting on the owner; counted apart (#789). */
  kind?: string | null;
  /** Its place in the one waiting priority (lib/questions-waiting). */
  cursor?: string;
};

type Payload = Record<string, unknown>;

function str(p: Payload, k: string): string | null {
  const v = p[k];
  return typeof v === "string" && v.length > 0 ? v : v === null || v === undefined ? null : String(v);
}

export function blocksOf(p: Payload): string {
  const stored = str(p, "blocks");
  if (stored) return stored;
  if (p.kind === "sprint_goal" && p.goal_sprint !== null && p.goal_sprint !== undefined) {
    return `sprint_goal:${p.goal_sprint}`;
  }
  const direction = str(p, "direction_id");
  if (direction) return `direction:${direction}`;
  const pr = str(p, "related_pr_url");
  if (pr) return `pr:${pr}`;
  const decision = str(p, "related_decision_id");
  if (decision) return `decision:${decision}`;
  return "nothing";
}

/** "What waits", in words. */
export function blocksWords(blocks: string): string {
  if (blocks.startsWith("pr:")) {
    const n = /\/pull\/(\d+)/.exec(blocks)?.[1];
    return n ? `Pull request #${n} does not merge until this is settled.` : "One pull request waits.";
  }
  if (blocks.startsWith("decision:")) return "One sprint plan's blocked work waits.";
  if (blocks.startsWith("sprint_goal:")) return `The goal for sprint ${blocks.slice(12)} waits; planning goes on.`;
  if (blocks.startsWith("direction:")) return "The project direction waits; sprints go on.";
  return "Nothing waits: the crew carries on.";
}

export function toWaiting(row: {
  id: string;
  project: string;
  status: string;
  payload: Payload;
  cursor?: string;
}): WaitingQuestion {
  const p = row.payload ?? {};
  return {
    id: row.id,
    project: row.project,
    status: row.status,
    question: str(p, "question") ?? "",
    why: str(p, "why"),
    default_answer: str(p, "default_answer"),
    decide_at: str(p, "decide_at"),
    created_at: str(p, "created_at") ?? "",
    authority: str(p, "authority"),
    direction_id: str(p, "direction_id"),
    blocks: blocksOf(p),
    kind: str(p, "kind"),
    ...(row.cursor ? { cursor: row.cursor } : {}),
  };
}

/**
 * Nearest deadline first; no deadline last; then oldest first, then id: the
 * one waiting priority. Rows from the server carry its cursor and are
 * ordered exactly as the SQL orders them (#804, Dot); rows without one fall
 * back to their fields.
 */
export function orderWaiting(qs: WaitingQuestion[]): WaitingQuestion[] {
  if (qs.every((q) => q.cursor)) return [...qs].sort((a, b) => byPriority(a as { cursor: string }, b as { cursor: string }));
  const t = (s: string | null) => (s ? Date.parse(s) : Number.POSITIVE_INFINITY);
  return [...qs].sort(
    (a, b) => t(a.decide_at) - t(b.decide_at) || a.created_at.localeCompare(b.created_at) || a.id.localeCompare(b.id),
  );
}

/**
 * A merge prompt: a merge request waiting on the owner, not a question
 * (#789). A pending prompt alone doesn't prove its PR is still ready.
 */
export function isMergePrompt(q: Pick<WaitingQuestion, "kind">): boolean {
  return q.kind === "merge_pr";
}

/**
 * The overlay's "1 of N" (#789): N is the same count Home shows, questions
 * apart from merge requests, from the server's count, not the rows the
 * overlay happens to hold or the ones put away this session.
 */
export function positionWords(
  q: Pick<WaitingQuestion, "kind">,
  counts: { total: number; mergeRequests?: number } | null,
): string | null {
  if (!counts) return null;
  const n = isMergePrompt(q) ? (counts.mergeRequests ?? 0) : counts.total;
  if (n <= 1) return null;
  return isMergePrompt(q) ? `1 of ${n} merge requests` : `1 of ${n} questions`;
}

/** Questions not put away this session. */
export function visible(qs: WaitingQuestion[], hidden: string[]): WaitingQuestion[] {
  const h = new Set(hidden);
  return qs.filter((q) => !h.has(q.id));
}

/**
 * The put-aways that actually hide something (#833 r3): a locally hidden
 * row never overrides a server row that has become due. If a question's
 * deadline was shortened to now-or-past after it was put away, the server
 * shows it again (the snapshot never hides a due row) — the local entry
 * must not keep it off the card in the meantime.
 */
export function effectiveHidden(rows: WaitingQuestion[], hidden: string[], now: number): string[] {
  if (hidden.length === 0) return hidden;
  const due = new Set(
    rows
      .filter((q) => {
        const at = q.decide_at ? Date.parse(q.decide_at) : Number.NaN;
        return Number.isFinite(at) && at <= now;
      })
      .map((q) => q.id),
  );
  return due.size ? hidden.filter((id) => !due.has(id)) : hidden;
}

/**
 * Whether the server's projected earliest snooze expiry has arrived, so
 * the overlay must read again (#833 r3). A browser that holds no local
 * put-away — a fresh one, or one where the snooze was stamped elsewhere —
 * has no local expiry to notice; the projection in the counts is the only
 * signal that a snoozed question is about to resurface.
 */
export function snoozeRefreshDue(counts: QuestionsWaiting | null | undefined, now: number): boolean {
  if (!counts?.nextSnooze) return false;
  const at = Date.parse(counts.nextSnooze);
  return Number.isFinite(at) && at <= now;
}

/**
 * How long from `now` until the projected earliest snooze expiry, as a
 * timer delay for the overlay's re-read (#833 r3): null when nothing is
 * snoozed (no timer to arm), 0 when it is already due.
 */
export function snoozeRefreshDelay(counts: QuestionsWaiting | null | undefined, now: number): number | null {
  if (!counts?.nextSnooze) return null;
  const at = Date.parse(counts.nextSnooze);
  if (!Number.isFinite(at)) return null;
  return Math.max(0, at - now);
}

/**
 * The identity of the projected snooze expiry a wake timer is armed for
 * (#833 r6): the expiry value itself, or null when nothing valid is
 * projected. A browser whose clock runs ahead of the server's sees the
 * same expiry as due in every snapshot it holds; arming is keyed by this
 * value so that expiry gets exactly one wake — a DIFFERENT projected
 * expiry (a new snooze, a moved deadline) is a different key and arms
 * afresh.
 */
export function snoozeExpiryKey(counts: QuestionsWaiting | null | undefined): string | null {
  if (!counts?.nextSnooze) return null;
  return Number.isFinite(Date.parse(counts.nextSnooze)) ? counts.nextSnooze : null;
}

/**
 * Whether any snooze is in force — the server projects a wake moment, or
 * this browser holds a put-away of its own (#833 r4). While one is, a
 * deadline shortened AFTER the last read is invisible in the counts
 * already held: the projected wake moment still points at the old
 * deadline, which may be a day away, and nothing the overlay holds can
 * reveal the change. So for as long as the watch is active the overlay
 * re-reads on focus and on its bounded interval, not only when something
 * it knows expires. Each re-read starts a fresh generation, so a stale
 * read's answer is dropped and reads never pile up in parallel.
 */
export function snoozeWatchActive(counts: QuestionsWaiting | null | undefined, localHidden: number): boolean {
  return localHidden > 0 || counts?.nextSnooze != null;
}

/**
 * Answer drafts, one per question (#833 r5). The overlay's automatic
 * refresh (r4) can put a different question on the card while text sits
 * unsubmitted, so a draft keyed to nothing would render under the new
 * question and submit TO it — and an answer landing late would clear
 * whatever text the card now holds. A draft therefore belongs to the
 * exact question it was typed on: the row carries no revision, so the
 * question id is the whole key. Only that question's card renders it,
 * enables Answer for it, or clears it.
 */
export type AnswerDrafts = Record<string, string>;

/** The draft belonging to one question; every other question's is "". */
export function draftFor(drafts: AnswerDrafts, id: string): string {
  return drafts[id] ?? "";
}

/** Record text against the question it was typed on, and no other. */
export function withDraft(drafts: AnswerDrafts, id: string, text: string): AnswerDrafts {
  return { ...drafts, [id]: text };
}

/** Drop one question's draft — its answer landed, or it was put away. */
export function withoutDraft(drafts: AnswerDrafts, id: string): AnswerDrafts {
  if (!(id in drafts)) return drafts;
  const next = { ...drafts };
  delete next[id];
  return next;
}

import { byPriority, type QuestionsWaiting, type WaitingKind, waitingSnapshot } from "./questions-waiting";

type Sql = (strings: TemplateStringsArray, ...values: unknown[]) => Promise<unknown>;

/** What the overlay loads: rows, counts and where each kind continues, from one snapshot. */
export type WaitingLoad = {
  questions: WaitingQuestion[];
  counts: QuestionsWaiting;
  remaining: { questions: number; merges: number };
  next: { questions: string | null; merges: string | null };
  /** The kinds this read paged; another kind's remaining and next mean nothing here. */
  fetched: WaitingKind[];
};

/** Where to read: from the start (both kinds), or after each kind's cursor, maybe one kind only. */
export type WaitingRequest = { questions?: string | null; merges?: string | null; only?: WaitingKind | null };

export async function loadWaiting(db: Sql, tenantId: string, after: WaitingRequest = {}): Promise<WaitingLoad> {
  // #789 / #804: the counts and both kinds' pages are one statement, so
  // they can't disagree (lib/questions-waiting).
  const only = after.only ?? null;
  const snap = await waitingSnapshot(db, tenantId, {
    afterQuestion: only === "merges" ? null : (after.questions ?? null),
    afterMerge: only === "questions" ? null : (after.merges ?? null),
    only,
  });
  const rows = [...snap.questions.rows, ...snap.merges.rows].map((r) =>
    toWaiting({ ...r, payload: (typeof r.payload === "string" ? JSON.parse(r.payload) : r.payload) as Payload }),
  );
  return {
    questions: orderWaiting(rows),
    counts: snap.counts,
    remaining: { questions: snap.questions.remaining, merges: snap.merges.remaining },
    next: { questions: snap.questions.next, merges: snap.merges.next },
    fetched: only ? [only] : ["questions", "merges"],
  };
}

/*
 * #804 r3 (Dot): continuing the overlay's pages.
 *
 * Each kind keeps its own place: the cursor of the last row it has read, and
 * whether it is done (no row after that). A done kind is never asked for
 * again, so it can't restart from its first page; a cursor only moves
 * forward. The overlay shows its top row only when no kind that isn't done
 * could still hold a row that outranks it: if the top row sorts after a
 * kind's last read row, that kind's next page is read first. A read that
 * moves no cursor is a stall, and the overlay stops and says so rather than
 * read again. Every read carries the generation it was started in; a fresh
 * read (after an answer) starts a new generation, and an older read's
 * answer is dropped.
 */

export const WAITING_KINDS: readonly WaitingKind[] = ["questions", "merges"];

export type KindPlace = { after: string | null; done: boolean };

export type OverlayState = {
  gen: number;
  rows: WaitingQuestion[];
  counts: QuestionsWaiting | null;
  place: Record<WaitingKind, KindPlace>;
  /** Reads in a row that moved no cursor. */
  stalls: number;
};

/** The most reads in a row that may move no cursor before the overlay stops. */
export const MAX_STALLS = 2;

const kindOf = (q: Pick<WaitingQuestion, "kind">): WaitingKind => (isMergePrompt(q) ? "merges" : "questions");

/** The state a fresh read (page one of both kinds) starts in, one generation on. */
export function freshState(prev: Pick<OverlayState, "gen"> | null): OverlayState {
  return {
    gen: (prev?.gen ?? 0) + 1,
    rows: [],
    counts: null,
    place: { questions: { after: null, done: false }, merges: { after: null, done: false } },
    stalls: 0,
  };
}

/** The read to make for these kinds: page one when nothing is read yet, else after each cursor. */
export function pageRequest(state: OverlayState, kinds: WaitingKind[]): WaitingRequest {
  const started = WAITING_KINDS.some((k) => state.place[k].after !== null || state.place[k].done);
  if (!started) return {};
  const req: WaitingRequest = kinds.length === 1 ? { only: kinds[0] } : {};
  if (kinds.includes("questions")) req.questions = state.place.questions.after;
  if (kinds.includes("merges")) req.merges = state.place.merges.after;
  return req;
}

/** The request as the waiting route's query string. */
export function requestParams(req: WaitingRequest): string {
  const qs = new URLSearchParams();
  if (req.only) qs.set("only", req.only);
  if (req.questions) qs.set("after_q", req.questions);
  if (req.merges) qs.set("after_m", req.merges);
  const s = qs.toString();
  return s ? `?${s}` : "";
}

/**
 * The kinds to read before the overlay may show its top row: none once every
 * kind is done or the top row outranks every unread row. Empty after a stall,
 * because the overlay has stopped reading.
 */
export function kindsToRead(state: OverlayState, hidden: string[]): WaitingKind[] {
  if (state.stalls >= MAX_STALLS) return [];
  const open = WAITING_KINDS.filter((k) => !state.place[k].done);
  const top = orderWaiting(visible(state.rows, hidden))[0];
  if (!top || !top.cursor) return open;
  return open.filter((k) => {
    const after = state.place[k].after;
    return after === null || top.cursor! > after;
  });
}

/** The row the overlay may show now, or none while a kind could still outrank it. */
export function topToShow(state: OverlayState, hidden: string[]): WaitingQuestion | null {
  if (kindsToRead(state, hidden).length > 0) return null;
  return orderWaiting(visible(state.rows, hidden))[0] ?? null;
}

/**
 * Fold one read's answer in. A read from an older generation changes
 * nothing. Only the kinds the read paged move, only forward, and a kind is
 * done when the read says nothing is after its last row.
 */
export function absorb(state: OverlayState, gen: number, load: WaitingLoad): OverlayState {
  if (gen !== state.gen) return state;
  const seen = new Set(state.rows.map((x) => x.id));
  const rows = orderWaiting([...state.rows, ...load.questions.filter((x) => !seen.has(x.id))]);
  const place = { ...state.place };
  let moved = false;
  for (const k of load.fetched) {
    const was = place[k];
    if (was.done) continue;
    const next = load.next[k];
    const last = load.questions.filter((x) => kindOf(x) === k && x.cursor).map((x) => x.cursor as string).sort().at(-1) ?? null;
    if (next === null) {
      place[k] = { after: last ?? was.after, done: true };
      moved = true;
    } else if (was.after === null || next > was.after) {
      place[k] = { after: next, done: false };
      moved = true;
    }
  }
  return { ...state, rows, counts: load.counts, place, stalls: moved ? 0 : state.stalls + 1 };
}
