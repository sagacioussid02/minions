/**
 * One presentation layer for errors and statuses in HQ (issue #244).
 *
 * Raw backend errors — Pydantic validation dumps, provider JSON, stack
 * fragments — must never be the primary text a user reads. Every error
 * shown in HQ goes through `presentError`: a short human headline, with
 * the raw text kept available as expandable detail. Statuses go through
 * the label maps here so every page uses the same vocabulary (a dead
 * job is "Failed" everywhere, never "DEAD" on one page and "FAILED" on
 * another).
 */

export type PresentedError = {
  /** Short human sentence, safe as primary UI text. */
  headline: string;
  /** The raw error, for an expandable details view. */
  detail: string;
  /** True when the headline is a rewrite rather than the raw text. */
  rewritten: boolean;
};

const HEADLINE_CHARS = 160;

/** Truncate at a word boundary; hard-cut only when no boundary exists. */
export function truncateAtWord(text: string, max: number): string {
  if (text.length <= max) return text;
  const cut = text.slice(0, max);
  const boundary = cut.lastIndexOf(" ");
  return `${(boundary > max * 0.5 ? cut.slice(0, boundary) : cut).trimEnd()}…`;
}

const VALIDATION_RE = /validation errors? for ([A-Za-z_][\w.]*)/;
const FIELD_RE = /validation errors? for [A-Za-z_][\w.]*[\s:]+([A-Za-z_][\w.]*)/;

function validationHeadline(raw: string): string | null {
  const model = VALIDATION_RE.exec(raw)?.[1];
  if (!model) return null;
  const field = FIELD_RE.exec(raw)?.[1];
  let reason = "did not match the expected shape";
  if (/type=missing|Field required/i.test(raw)) reason = "was missing";
  else if (/Input should be/i.test(raw)) reason = "had an unexpected value";
  return field
    ? `The crew produced a ${model} record that failed validation — its '${field}' field ${reason}.`
    : `The crew produced a ${model} record that failed validation — it ${reason}.`;
}

/**
 * Classify a raw error into a human headline. Known failure families
 * (validation dumps, provider auth/credit/rate-limit, database
 * permission) get specific sentences; anything else falls back to its
 * first line, word-truncated — short plain errors pass through as-is.
 */
export function presentError(raw: string | null | undefined): PresentedError {
  const detail = (raw ?? "").trim();
  if (!detail) return { headline: "", detail: "", rewritten: false };

  const validation = validationHeadline(detail);
  if (validation) return { headline: validation, detail, rewritten: true };
  if (/invalid_api_key|api key.*(invalid|rejected)|["']?status["']?: ?401|\b401\b.*unauthor/i.test(detail)) {
    return {
      headline: "The AI provider rejected the API key (401) — the run could not call the model.",
      detail,
      rewritten: true,
    };
  }
  if (/credit balance|insufficient.*credit|billing/i.test(detail)) {
    return {
      headline: "The AI provider account is out of credits — the run could not call the model.",
      detail,
      rewritten: true,
    };
  }
  if (/insufficient_privilege|insufficient privilege|row-level security|permission denied/i.test(detail)) {
    return {
      headline: "A database permission check blocked this run.",
      detail,
      rewritten: true,
    };
  }
  if (/rate.?limit|\b429\b|overloaded/i.test(detail)) {
    return {
      headline: "The AI provider rate-limited or was overloaded for this run.",
      detail,
      rewritten: true,
    };
  }
  // Plain human-written errors pass through whole (they are already
  // primary-text-safe); only dump-shaped text — JSON/dict fragments,
  // validation internals — is cut down to its first line.
  const dumpShaped = /input_value|\[type=|\{['"]|\{\s*"/.test(detail);
  if (!dumpShaped && detail.length <= 300) {
    return { headline: detail, detail, rewritten: false };
  }
  const firstLine = detail.split("\n")[0].trim();
  const headline = truncateAtWord(firstLine, HEADLINE_CHARS);
  return { headline, detail, rewritten: headline !== detail };
}

/** The one job-status vocabulary for every HQ page. */
export const JOB_STATUS_LABEL: Record<"pending" | "running" | "succeeded" | "dead", string> = {
  pending: "Pending",
  running: "Running",
  succeeded: "Succeeded",
  dead: "Failed",
};

/** `crew_finished` → "Crew finished": internal enum names as prose. */
export function humanizeEventName(name: string): string {
  const words = name.replace(/_/g, " ").trim();
  return words ? words.charAt(0).toUpperCase() + words.slice(1) : name;
}
