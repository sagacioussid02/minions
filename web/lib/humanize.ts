/**
 * The one presentation layer for errors, raw payloads and status names in
 * HQ (#244). Raw exception text, Python dicts and JSON never render as
 * primary UI text: they become a short human sentence plus the error class,
 * with the raw text kept for an expandable "details" view.
 */

export type HumanError = {
  /** One short sentence an owner can act on. */
  headline: string;
  /** The exception class, when there is one (e.g. "ValidationError"). */
  kind: string | null;
  /** The raw text, for a "details" disclosure. */
  raw: string;
};

/** Cut at a word boundary, never mid-word. */
export function clip(text: string, max: number): string {
  if (text.length <= max) return text;
  const cut = text.slice(0, max);
  const lastSpace = cut.lastIndexOf(" ");
  return `${(lastSpace > max * 0.6 ? cut.slice(0, lastSpace) : cut).trimEnd()}…`;
}

type Rule = { test: RegExp; headline: (m: RegExpMatchArray) => string; kind?: string };

// Most specific first. Each maps a known failure to a sentence; anything
// unknown falls back to the error's own first sentence (see humanizeError).
const RULES: Rule[] = [
  {
    test: /(\d+) validation errors? for (\w+)\s*\n?\s*(\w+)/,
    headline: (m) => `A stored ${m[2]} record didn't match the expected format (${m[3]}).`,
    kind: "ValidationError",
  },
  {
    test: /violates row-level security policy/i,
    headline: () => "The database refused a write for this workspace (access rule).",
    kind: "InsufficientPrivilege",
  },
  {
    test: /connection (?:unexpectedly closed|reset|refused)|server closed the connection/i,
    headline: () => "Lost the connection to the database; it will be retried.",
  },
  {
    test: /all LLM providers exhausted/i,
    headline: () => "No AI provider was available for this run.",
    kind: "LLMProvidersExhaustedError",
  },
  {
    test: /credit balance is too low|insufficient_quota/i,
    headline: () => "The AI provider account is out of credit.",
  },
  {
    test: /invalid[_ ]api[_ ]key|invalid x-api-key|authentication_error|\b401\b/i,
    headline: () => "The AI provider rejected the API key.",
  },
  {
    test: /rate limit|\b429\b|overloaded|\b529\b/i,
    headline: () => "The AI provider was busy (rate limited); it will be retried.",
  },
  {
    test: /project '([^']+)' not found in tenant manifests/,
    headline: (m) => `The settings for project ${m[1]} couldn't be loaded.`,
  },
  {
    test: /worker lost: no heartbeat/i,
    headline: () => "The worker running this job stopped responding; it was requeued.",
  },
];

const CLASS_PREFIX = /^([A-Z][A-Za-z0-9_.]*(?:Error|Exception|Exhausted\w*|Privilege|Timeout)):\s*/;

export function humanizeError(raw: string | null | undefined): HumanError | null {
  if (!raw || !raw.trim()) return null;
  const text = raw.trim();
  const classMatch = text.match(CLASS_PREFIX);
  for (const rule of RULES) {
    const m = text.match(rule.test);
    if (m) {
      return { headline: rule.headline(m), kind: rule.kind ?? classMatch?.[1] ?? null, raw: text };
    }
  }
  // Unknown: the error's own first sentence, minus the class prefix, minus
  // anything that looks like a dumped dict/JSON payload.
  let body = classMatch ? text.slice(classMatch[0].length) : text;
  body = body.split(/\n/)[0];
  body = body.replace(/\s*[[{].*$/, "").trim() || "Something went wrong.";
  return { headline: clip(body, 160), kind: classMatch?.[1] ?? null, raw: text };
}

/**
 * Text that is really a serialized chat message ('{"role": "assistant",
 * "content": "..."}') becomes just its content.
 */
export function unwrapMessage(text: string): string {
  const trimmed = text.trim();
  if (!trimmed.startsWith("{")) return text;
  try {
    const parsed = JSON.parse(trimmed) as unknown;
    if (parsed && typeof parsed === "object" && "content" in parsed) {
      const content = (parsed as { content: unknown }).content;
      if (typeof content === "string") return content;
      if (Array.isArray(content)) {
        return content
          .map((part) => (part && typeof part === "object" && "text" in part ? String((part as { text: unknown }).text) : ""))
          .join("")
          .trim();
      }
    }
  } catch {
    // Not JSON after all: show it as it is.
  }
  return text;
}

/**
 * One job-status vocabulary across HQ. A job that ran out of retries is
 * "failed" everywhere, never "dead" on one page and "FAILED" on another.
 */
export function jobStatusLabel(status: string, lastError?: string | null): string {
  switch (status) {
    case "dead":
      return "failed";
    case "pending":
      return lastError ? "retrying" : "queued";
    case "running":
      return "running";
    case "succeeded":
      return "done";
    default:
      return status.replace(/_/g, " ");
  }
}
