/**
 * The overlay's "Not now", persisted (question-loop fix, #833 r2).
 *
 * This is an OVERLAY snooze only: it puts one question away from the HQ
 * overlay until the earlier of tomorrow and the question's own deadline.
 * The question stays in the Decisions inbox, still counts as waiting
 * everywhere counts are canonical (lib/questions-waiting), and the crew's
 * email nudges follow their own schedule — they do not read this field
 * (a separate, known follow-up).
 *
 * The clamp is derived inside the one UPDATE, from the row as it stands at
 * write time: r1 read the deadline first and clamped in JS, so a deadline
 * shortened between the read and the write left a too-long snooze, and an
 * already-past deadline still earned a full day's snooze. Here a row whose
 * deadline is at or before now matches no row at all — a due question
 * cannot be snoozed — and the read side (lib/questions-waiting) likewise
 * never hides a due row, however its deadline moved after the fact.
 *
 * Imports nothing but types, so a native test can load it on its own.
 */

type Sql = (strings: TemplateStringsArray, ...values: unknown[]) => Promise<unknown>;

/** How long "Not now" puts a question away, unless its deadline is sooner. */
export const SNOOZE_HOURS = 24;

/**
 * Stamp `snoozed_until` on one live, unanswered question of this tenant.
 * Returns the stamped instant (ISO), or null when no row matched — the
 * question is unknown to this tenant, already settled or answered, or
 * already due.
 */
export async function snoozeQuestion(
  db: Sql,
  tenantId: string,
  questionId: string,
): Promise<{ snoozed_until: string } | null> {
  const rows = (await db`
    UPDATE questions
    SET payload = payload || jsonb_build_object(
      'snoozed_until',
      to_char(
        LEAST(now() + ${SNOOZE_HOURS} * interval '1 hour',
              COALESCE((payload->>'decide_at')::timestamptz,
                       now() + ${SNOOZE_HOURS} * interval '1 hour'))
          AT TIME ZONE 'UTC',
        'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"'))
    WHERE id = ${questionId} AND tenant_id = ${tenantId}::uuid
      AND status IN ('open', 'escalated', 'asked')
      AND payload->>'answer' IS NULL
      AND ((payload->>'decide_at')::timestamptz IS NULL
           OR (payload->>'decide_at')::timestamptz > now())
    RETURNING payload->>'snoozed_until' AS snoozed_until
  `) as { snoozed_until: string }[];
  return rows.length ? { snoozed_until: rows[0].snoozed_until } : null;
}
