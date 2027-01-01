/**
 * The one definition of "waiting on you" for the crew's questions (#789).
 *
 * Home's "Questions for you" line, the "Needs you" tile, the question
 * overlay's "1 of N" and the Decisions page all count and list from here. A
 * question waits on the owner when it is open, asked or escalated, has no
 * answer yet, and isn't a Principal Engineer design question the crew
 * settles itself (one the PE escalated, or that the CTO or owner holds, does
 * wait). A merge prompt (kind merge_pr) waits too, but it is a merge request
 * for the owner, not a question, so every surface counts and pages it apart.
 * A pending prompt alone is no proof its PR is still ready to merge, so the
 * words are "merge requests waiting on you", never "ready to merge".
 *
 * The overlay's "Not now" snooze is an OVERLAY-ONLY put-away (question-loop
 * fix): a snoozed row leaves the overlay's pages until its snooze passes,
 * but it is still an unresolved owner obligation, so every count here —
 * the canonical waiting total included — keeps counting it, and the
 * snapshot reports how many are snoozed apart (`counts.snoozed`). The row
 * also stays in the Decisions inbox, and the crew's email nudges follow
 * their own schedule (they do not read the snooze; that is a separate,
 * known follow-up). A row whose deadline has arrived is never hidden by a
 * snooze, however the snooze got there. The snapshot also projects the
 * earliest moment a snoozed row comes back (`counts.nextSnooze`, either
 * kind: snooze expiry or deadline, whichever is sooner) so the overlay
 * knows when to re-read — a browser that never put anything away itself
 * has no local expiry to notice (#833 r3).
 *
 * Dot's #804 hold: a count and the list under it must be one read. The
 * snapshot below is ONE statement, so its counts and both kinds' pages come
 * from one database snapshot; a question settled mid-read can't make them
 * disagree. Every surface orders waiting rows by one priority (nearest
 * decide_at first, none last, then oldest, then id) and pages each kind
 * apart with an explicit remaining count and a keyset cursor, so no page
 * cap hides work silently.
 *
 * Imports nothing but types, so a native test can load it on its own
 * (web/scripts/hq-sql-dump.cjs).
 */

export type QuestionsWaiting = {
  total: number;
  /** When the PO decides the next one, unless the owner answers (ISO). */
  nextDecide: string | null;
  /** High-risk ones only the owner can decide, and when the next is dropped. */
  highRisk: number;
  nextDrop: string | null;
  /** Merge prompts (kind merge_pr) waiting on the owner, counted apart. */
  mergeRequests?: number;
  /** Waiting questions currently put away from the overlay only (snoozed);
   * they are still inside `total` — an overlay snooze is not a resolution. */
  snoozed?: number;
  /** The earliest moment a snoozed row (either kind) comes back (ISO):
   * its snooze expiry or its deadline, whichever is sooner (#833 r4), or
   * null when nothing is snoozed. The overlay re-reads at that moment: a
   * browser holding no local put-away otherwise never learns a
   * server-only snooze ran out (#833 r3). */
  nextSnooze?: string | null;
};

export const NO_QUESTIONS: QuestionsWaiting = {
  total: 0,
  nextDecide: null,
  highRisk: 0,
  nextDrop: null,
  mergeRequests: 0,
  nextSnooze: null,
};

/** A waiting row as the overlay reads it, with its place in the priority. */
export type WaitingRow = {
  id: string;
  project: string;
  status: string;
  created_at: string;
  payload: Record<string, unknown> | string;
  /** Opaque keyset cursor: continue after this row (see parseCursor). */
  cursor: string;
};

/** One kind's first (or next) page: the rows, how many are after them, where to continue. */
export type WaitingPage = { rows: WaitingRow[]; remaining: number; next: string | null };

export type WaitingSnapshot = {
  counts: QuestionsWaiting;
  questions: WaitingPage;
  merges: WaitingPage;
};

type Sql = (strings: TemplateStringsArray, ...values: unknown[]) => Promise<unknown>;

/** The most rows of one kind a surface lists per page; the counts are never capped. */
export const WAITING_ROW_LIMIT = 200;

/**
 * A keyset cursor is "sort key|created_at|id": both times in UTC with
 * microseconds, so it round-trips exactly and compares as text the way the
 * SQL orders (ids in the C collation). The sort key is decide_at, or
 * 'infinity' for none, which sorts after every time. Anything else is no
 * cursor.
 */
export type Cursor = { k: string; c: string; id: string };

/** UTC with microseconds, as the SQL prints it: compares as text, casts back exactly. */
const TS = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}Z$/;

export function parseCursor(s: string | null | undefined): Cursor | null {
  if (!s) return null;
  const parts = s.split("|");
  if (parts.length !== 3) return null;
  const [k, c, id] = parts;
  if (!(k === "infinity" || TS.test(k)) || !TS.test(c) || !/^[0-9A-Za-z_-]{1,64}$/.test(id)) return null;
  return { k, c, id };
}

/** The two waiting kinds, each paged apart. */
export type WaitingKind = "questions" | "merges";

type SnapshotOptions = {
  limit?: number;
  afterQuestion?: string | null;
  afterMerge?: string | null;
  /** Page only this kind; the other kind's page is empty (its counts stay). */
  only?: WaitingKind | null;
};

type SnapshotRow = {
  total: number;
  next_decide: Date | string | null;
  high_risk: number;
  next_drop: Date | string | null;
  merge_requests: number;
  snoozed: number;
  next_snooze: Date | string | null;
  question_rows: WaitingRow[] | string | null;
  question_after: number;
  merge_rows: WaitingRow[] | string | null;
  merge_after: number;
};

/**
 * The counts and each kind's page, in ONE statement (one snapshot). Returns
 * the query without awaiting it, so a caller can also run it inside a
 * read-only transaction next to another read (see /api/questions).
 */
export function waitingSnapshotQuery(db: Sql, tenantId: string, opts: SnapshotOptions = {}): Promise<unknown> {
  const limit = Math.max(0, Math.min(opts.limit ?? WAITING_ROW_LIMIT, WAITING_ROW_LIMIT));
  // #804 r3 (Dot): a continuation asks for one kind only when the other is
  // done, so a done kind is never read again from its start.
  const qLimit = opts.only === "merges" ? 0 : limit;
  const mLimit = opts.only === "questions" ? 0 : limit;
  const q = parseCursor(opts.afterQuestion);
  const m = parseCursor(opts.afterMerge);
  return db`
    WITH w AS (
      SELECT id::text AS id, project, status, created_at, payload,
             COALESCE(payload->>'kind', '') = 'merge_pr' AS is_merge,
             COALESCE((payload->>'decide_at')::timestamptz, 'infinity'::timestamptz) AS sort_k,
             -- Overlay snooze (#833 r4): the stored value must pass THREE
             -- guards before any cast. (1) The strict absolute-ISO shape:
             -- pg_input_is_valid alone also accepts special and relative
             -- inputs ('infinity', 'tomorrow', 'now'), which are not a
             -- persisted snooze — 'infinity' cast fine, then threw in
             -- foldSnapshot and blanked the whole snapshot; 'tomorrow'
             -- silently hid its row behind a moving deadline. (2)
             -- pg_input_is_valid BEFORE the cast (PostgreSQL 16+ — CI
             -- tests on postgres:16 and PGlite is built on 17; nothing in
             -- the repo targets an older server): the shape alone let
             -- ISO-shaped but impossible values through (2027-02-30, a
             -- +23:59 offset) and the cast then threw, taking every
             -- waiting question down with it. (3) A finite check on the
             -- parsed value, so no infinity can reach the projection even
             -- if the first two guards ever loosen. A value that fails
             -- any guard is NULL here: no snooze, never an exception.
             CASE WHEN payload->>'snoozed_until' ~ '^\\d{4}-\\d{2}-\\d{2}T\\d{2}:\\d{2}(:\\d{2}(\\.\\d+)?)?(Z|[+-]\\d{2}:\\d{2})$'
                    AND pg_input_is_valid(payload->>'snoozed_until', 'timestamptz')
                  THEN CASE WHEN (payload->>'snoozed_until')::timestamptz IN ('infinity'::timestamptz, '-infinity'::timestamptz)
                            THEN NULL
                            ELSE (payload->>'snoozed_until')::timestamptz END
             END AS snoozed_at
      FROM questions
      WHERE tenant_id = ${tenantId}::uuid
        AND status IN ('open', 'escalated', 'asked')
        AND payload->>'answer' IS NULL
        AND NOT (COALESCE(payload->>'target_role', '') = 'principal_engineer'
          AND payload->>'escalated_at' IS NULL
          AND COALESCE(payload->>'authority', '') NOT IN ('cto', 'owner'))
    ),
    wc AS (
      SELECT w.*,
             -- Put away from the overlay only while the snooze is in the
             -- future AND the row is not due — a deadline at or past now
             -- is never hidden, even if it was shortened after the snooze
             -- was stamped (#833 r2).
             (snoozed_at IS NOT NULL AND snoozed_at > now() AND sort_k > now()) AS overlay_snoozed,
             CASE WHEN sort_k = 'infinity'::timestamptz THEN 'infinity'
               ELSE to_char(sort_k AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"') END
             || '|' || to_char(created_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"')
             || '|' || id AS cursor
      FROM w
    ),
    qa AS (
      SELECT * FROM wc WHERE NOT is_merge AND NOT overlay_snoozed
        AND (${q?.k ?? null}::text IS NULL
          OR (sort_k, created_at, id COLLATE "C") > (${q?.k ?? null}::timestamptz, ${q?.c ?? null}::timestamptz, ${q?.id ?? null}::text COLLATE "C"))
    ),
    ma AS (
      SELECT * FROM wc WHERE is_merge AND NOT overlay_snoozed
        AND (${m?.k ?? null}::text IS NULL
          OR (sort_k, created_at, id COLLATE "C") > (${m?.k ?? null}::timestamptz, ${m?.c ?? null}::timestamptz, ${m?.id ?? null}::text COLLATE "C"))
    ),
    qp AS (SELECT * FROM qa ORDER BY sort_k, created_at, id COLLATE "C" LIMIT ${qLimit}),
    mp AS (SELECT * FROM ma ORDER BY sort_k, created_at, id COLLATE "C" LIMIT ${mLimit})
    SELECT
      (SELECT count(*) FROM w WHERE NOT is_merge)::int AS total,
      (SELECT min((payload->>'decide_at')::timestamptz) FROM w
        WHERE NOT is_merge AND COALESCE(payload->>'authority', 'po') <> 'owner') AS next_decide,
      (SELECT count(*) FROM w WHERE NOT is_merge AND payload->>'authority' = 'owner')::int AS high_risk,
      (SELECT min((payload->>'decide_at')::timestamptz) FROM w
        WHERE NOT is_merge AND payload->>'authority' = 'owner') AS next_drop,
      (SELECT count(*) FROM w WHERE is_merge)::int AS merge_requests,
      (SELECT count(*) FROM wc WHERE NOT is_merge AND overlay_snoozed)::int AS snoozed,
      -- The earliest moment a snoozed row (either kind) comes back: its
      -- snooze expiry OR its deadline, whichever is sooner (#833 r4) —
      -- a deadline shortened under a snooze is when the row resurfaces,
      -- not the raw snooze, which may be a day away. sort_k is
      -- 'infinity' for no deadline, so LEAST keeps the snooze then. The
      -- overlay re-reads at this moment even in a browser that holds no
      -- local put-away of its own (#833 r3).
      (SELECT min(LEAST(snoozed_at, sort_k)) FROM wc WHERE overlay_snoozed) AS next_snooze,
      (SELECT COALESCE(json_agg(json_build_object(
          'id', id, 'project', project, 'status', status, 'created_at', created_at,
          'payload', payload, 'cursor', cursor)
        ORDER BY sort_k, created_at, id COLLATE "C"), '[]'::json) FROM qp) AS question_rows,
      (SELECT count(*) FROM qa)::int AS question_after,
      (SELECT COALESCE(json_agg(json_build_object(
          'id', id, 'project', project, 'status', status, 'created_at', created_at,
          'payload', payload, 'cursor', cursor)
        ORDER BY sort_k, created_at, id COLLATE "C"), '[]'::json) FROM mp) AS merge_rows,
      (SELECT count(*) FROM ma)::int AS merge_after
  `;
}

function rowsOf(v: WaitingRow[] | string | null): WaitingRow[] {
  if (v == null) return [];
  return typeof v === "string" ? (JSON.parse(v) as WaitingRow[]) : v;
}

function page(rows: WaitingRow[], after: number): WaitingPage {
  const remaining = Math.max(Number(after) - rows.length, 0);
  return { rows, remaining, next: remaining > 0 && rows.length ? rows[rows.length - 1].cursor : null };
}

/** Fold the snapshot statement's one row. */
export function foldSnapshot(result: unknown): WaitingSnapshot {
  const r = (result as SnapshotRow[])[0];
  if (!r) {
    return { counts: NO_QUESTIONS, questions: page([], 0), merges: page([], 0) };
  }
  // #833 r4: a non-finite Date folds to null, never a throw — an
  // 'infinity' that reached this fold in r3 raised RangeError and blanked
  // the whole snapshot, unrelated questions included. The SQL guards
  // keep such values out; this is the last line of defence.
  const iso = (v: Date | string | null) => {
    if (v == null) return null;
    const d = new Date(v);
    return Number.isFinite(d.getTime()) ? d.toISOString() : null;
  };
  return {
    counts: {
      total: Number(r.total),
      nextDecide: iso(r.next_decide),
      highRisk: Number(r.high_risk),
      nextDrop: iso(r.next_drop),
      mergeRequests: Number(r.merge_requests ?? 0),
      snoozed: Number(r.snoozed ?? 0),
      nextSnooze: iso(r.next_snooze),
    },
    questions: page(rowsOf(r.question_rows), r.question_after),
    merges: page(rowsOf(r.merge_rows), r.merge_after),
  };
}

/** Counts and each kind's first (or next) page, from one snapshot. */
export async function waitingSnapshot(db: Sql, tenantId: string, opts: SnapshotOptions = {}): Promise<WaitingSnapshot> {
  return foldSnapshot(await waitingSnapshotQuery(db, tenantId, opts));
}

/** The counts alone: the same statement with empty pages. */
export async function waitingQuestionCounts(db: Sql, tenantId: string): Promise<QuestionsWaiting> {
  return (await waitingSnapshot(db, tenantId, { limit: 0 })).counts;
}

/** Order a mix of both kinds' rows by the one priority: the SQL's, compared as cursor text. */
export function byPriority<T extends { cursor: string }>(a: T, b: T): number {
  return a.cursor < b.cursor ? -1 : a.cursor > b.cursor ? 1 : 0;
}

/** "33 questions waiting on you · 6 merge requests waiting on you", the same words everywhere. */
export function countWords(q: Pick<QuestionsWaiting, "total" | "mergeRequests">): string | null {
  const parts: string[] = [];
  const merges = q.mergeRequests ?? 0;
  if (q.total > 0) parts.push(`${q.total} question${q.total === 1 ? "" : "s"} waiting on you`);
  if (merges > 0) parts.push(`${merges} merge request${merges === 1 ? "" : "s"} waiting on you`);
  return parts.length ? parts.join(" · ") : null;
}

/** Whether a later snapshot's counts differ from an earlier one's (a list read across both may be stale). */
export function countsMoved(
  earlier: Pick<QuestionsWaiting, "total" | "mergeRequests"> | null | undefined,
  later: Pick<QuestionsWaiting, "total" | "mergeRequests"> | null | undefined,
): boolean {
  if (!earlier || !later) return false;
  return earlier.total !== later.total || (earlier.mergeRequests ?? 0) !== (later.mergeRequests ?? 0);
}

/**
 * #804 r4 (Dot): the Decisions page's later pages, as one pure merge. A
 * page is applied to the generation it was asked for (a refresh of page one
 * starts a new generation, and an answer from the old one is dropped); its
 * rows are added once each by id; and its counts replace the shown counts
 * only when it was asked after the page whose counts are shown, so an older
 * answer that arrives late never overwrites a newer count.
 */
export type MorePages<R extends { id: string }> = {
  gen: number;
  rows: R[];
  remaining: { questions: number; merges: number } | null;
  waiting: QuestionsWaiting | null;
  /** The request sequence whose global waiting counts are shown. */
  countsSeq: number;
  /** Per kind, the request sequence its own remaining count came from
   * (#804 r5): a kind's progress always lands from its own page. */
  kindSeq: { questions: number; merges: number };
};

export function freshMorePages<R extends { id: string }>(gen: number): MorePages<R> {
  return {
    gen,
    rows: [],
    remaining: null,
    waiting: null,
    countsSeq: -1,
    kindSeq: { questions: -1, merges: -1 },
  };
}

export function applyMorePage<R extends { id: string }>(
  prev: MorePages<R>,
  page: {
    gen: number;
    seq: number;
    kind: WaitingKind;
    rows: R[];
    left: number;
    waiting: QuestionsWaiting;
    shownIds: ReadonlySet<string>;
    fallbackRemaining: { questions: number; merges: number };
  },
): MorePages<R> {
  if (page.gen !== prev.gen) return prev;
  const have = new Set([...page.shownIds, ...prev.rows.map((r) => r.id)]);
  const added: R[] = [];
  for (const r of page.rows) {
    if (have.has(r.id)) continue;
    have.add(r.id);
    added.push(r);
  }
  // #804 r5 (Dot): the global waiting counts take only a newer snapshot,
  // but a kind's own remaining count always comes from that kind's latest
  // page, whichever kind answered last.
  const newer = page.seq > prev.countsSeq;
  const kindNewer = page.seq > prev.kindSeq[page.kind];
  const base = prev.remaining ?? page.fallbackRemaining;
  return {
    gen: prev.gen,
    rows: added.length ? [...prev.rows, ...added] : prev.rows,
    remaining: kindNewer ? { ...base, [page.kind]: page.left } : base,
    waiting: newer ? page.waiting : prev.waiting,
    countsSeq: newer ? page.seq : prev.countsSeq,
    kindSeq: kindNewer ? { ...prev.kindSeq, [page.kind]: page.seq } : prev.kindSeq,
  };
}
