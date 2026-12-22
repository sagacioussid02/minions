// Why a task is blocked, read from the task's own record — the one
// record both the Python sweeps write and HQ reads (crew-ships-end-to-end
// D5). Two stamps land on task.payload:
//
//   * `blocked_reason` — set when the task itself was blocked (an
//     engineer guardrail stop, or a machinery failure that ran out of
//     retries), alongside `blocked_since`.
//   * `last_dispatch_skip` — set by execute_approved when a dispatch
//     skip fires before any run record exists (task 1): {code, reason,
//     at} with a stable reason code from the Python skip vocabulary.
//
// The task-specific blocked_reason wins over the decision-level
// dispatch stamp. A blocked task with neither stamp has no recorded
// reason — the surface shows the task as blocked and says no reason was
// recorded, rather than inventing one.
import type { Task } from "@/lib/schemas";

export interface TaskSkipStamp {
  code: string | null;
  reason: string | null;
  at: string | null;
}

function asString(value: unknown): string | null {
  return typeof value === "string" && value.length > 0 ? value : null;
}

export function taskDispatchSkip(task: Task): TaskSkipStamp | null {
  const raw = task.payload?.["last_dispatch_skip"];
  if (raw === null || typeof raw !== "object") return null;
  const stamp = raw as Record<string, unknown>;
  const parsed: TaskSkipStamp = {
    code: asString(stamp["code"]),
    reason: asString(stamp["reason"]),
    at: asString(stamp["at"]),
  };
  return parsed.code !== null || parsed.reason !== null ? parsed : null;
}

/** The recorded reason a blocked task is blocked, or null when the
 * task is not blocked or no reason was recorded. */
export function blockedTaskReason(task: Task): string | null {
  if (task.status !== "blocked") return null;
  const own = asString(task.payload?.["blocked_reason"]);
  if (own) return own;
  return taskDispatchSkip(task)?.reason ?? null;
}

/** The stable skip reason code for a blocked task, when one was recorded. */
export function blockedTaskCode(task: Task): string | null {
  if (task.status !== "blocked") return null;
  return taskDispatchSkip(task)?.code ?? null;
}

/** When the task was blocked, from the payload stamp, when recorded. */
export function blockedTaskSince(task: Task): string | null {
  if (task.status !== "blocked") return null;
  return asString(task.payload?.["blocked_since"]);
}
