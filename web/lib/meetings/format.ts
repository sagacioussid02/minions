/**
 * Render helpers for turning raw agent transcript content into something
 * a human can read at a glance — chat bubbles, transcript previews,
 * latest-turn panels all flow through these.
 *
 * The planning crew often outputs structured JSON (a sprint plan), so a
 * naked "first 140 chars" truncation produces things like
 * `{"goal":"Stabilize archi…` which is useless. `humanize()` detects JSON
 * and extracts a one-sentence summary (the `goal`, first feature title,
 * etc.) so the bubble actually says something.
 */

export interface HumanizedContent {
  /** One-line preview suitable for a chat bubble. */
  preview: string;
  /** Full body for the transcript drawer. Structured turns keep the complete
   * original content behind the explicit raw-details toggle. */
  body: string;
  /** Whether the original content was structured JSON. */
  isJson: boolean;
}

const MAX_PREVIEW_CHARS = 160;
const STRUCTURED_FALLBACK = "Structured output (full turn available in meeting details)";

export function humanize(rawContent: string): HumanizedContent {
  const trimmed = (rawContent ?? "").trim();
  if (!trimmed) return { preview: "", body: "", isJson: false };

  // Work from the complete turn, BEFORE clipping it. Stored/legacy
  // summaries may contain an incomplete JSON prefix; don't print that
  // prefix as prose just because JSON.parse cannot finish it.
  const structured = structuredText(trimmed);
  if (structured !== null) {
    let preview = STRUCTURED_FALLBACK;
    try {
      preview = extractHeadline(JSON.parse(structured)) || STRUCTURED_FALLBACK;
    } catch {
      // Producer may still be streaming, or the stored output was truncated.
      // Do not guess a field value from an incomplete payload.
    }
    return { preview: clamp(preview, MAX_PREVIEW_CHARS), body: trimmed, isJson: true };
  }

  return {
    preview: clamp(cleanInlineText(trimmed), MAX_PREVIEW_CHARS),
    body: trimmed,
    isJson: false,
  };
}

/** Find standalone/line-leading structured output, including fenced LLM
 * JSON. JSON-like incomplete prefixes also count; markdown links and
 * ordinary bracketed labels must still read as prose.
 */
function structuredText(text: string): string | null {
  const fence = /(?:^|\n)\s*```json\b[^\S\n]*\n?([\s\S]*)/i.exec(text);
  if (fence) return fence[1].replace(/(?:^|\n)[ \t]*```[ \t]*(?:\r?\n|$)[\s\S]*$/, "").trim();

  const plainFence = /^\s*```[^\S\n]*\n([\s\S]*)/.exec(text);
  const candidate = plainFence
    ? plainFence[1].replace(/(?:^|\n)[ \t]*```[ \t]*(?:\r?\n|$)[\s\S]*$/, "").trim()
    : text;
  // A braced object is recognizable even when its last bytes are absent.
  // For bracket-leading text, distinguish arrays from ordinary markdown
  // links, labels and dates. A complete array parses; incomplete ones need
  // a clear JSON prefix, never a speculative read of a field.
  for (const start of candidate.matchAll(/(?:^|\n)[ \t]*(?=[{\[])/g)) {
    const found = candidate.slice(start.index + start[0].length);
    if (found.startsWith("{")) return found;
    if (/^\[[^\]\n]+\]\(/.test(found)) continue;
    try {
      if (Array.isArray(JSON.parse(found))) return found;
    } catch {
      if (/^\[\s*(?:[{"\[]|$|(?:true|false|null|-?\d+(?:\.\d+)?)(?=\s*(?:,|$)))/.test(found)) return found;
    }
  }
  return null;
}

/**
 * Strip lightweight markdown so a single sentence reads cleanly inside a
 * chat bubble or transcript preview. Removes leading heading markers,
 * list bullets, bold/italic/code markers, and collapses whitespace. Does
 * NOT try to render formatting — that belongs to the prose renderer.
 */
export function cleanInlineText(raw: string): string {
  return raw
    .replace(/^#{1,6}\s+/gm, "")                // ## Heading → Heading
    .replace(/^\s*[-*+]\s+/gm, "")              // - bullet  → bullet
    .replace(/^\s*\d+\.\s+/gm, "")              // 1. item   → item
    .replace(/```[\s\S]*?```/g, "")             // drop fenced code blocks
    .replace(/`([^`]+)`/g, "$1")                // inline `code` → code
    .replace(/\*\*([^*]+)\*\*/g, "$1")          // **bold**     → bold
    .replace(/__([^_]+)__/g, "$1")              // __bold__     → bold
    .replace(/(^|[^\w])\*([^*\n]+)\*/g, "$1$2") // *em*         → em
    .replace(/(^|[^\w])_([^_\n]+)_/g, "$1$2")   // _em_         → em
    .replace(/\[([^\]]+)\]\(([^)]+)\)/g, "$1")  // [text](url)  → text
    .replace(/\s+/g, " ")
    .trim();
}

/**
 * Walk a parsed planning-crew JSON object looking for the most
 * representative human-readable line. The planning crew typically yields
 * shapes like `{goal, features:[…], bugs:[…], tech_debt:[…]}` — `goal`
 * is the operator-facing one-liner.
 */
function extractHeadline(parsed: unknown, depth = 0): string {
  if (depth > 12) return "";
  if (typeof parsed === "string") {
    // A string containing another serialized object is not a readable
    // headline. Leave that content to the explicit raw-details toggle.
    return structuredText(parsed.trim()) === null ? cleanInlineText(parsed) : "";
  }
  if (Array.isArray(parsed)) {
    for (const item of parsed) {
      const inner = extractHeadline(item, depth + 1);
      if (inner) return inner;
    }
    return "";
  }
  if (parsed && typeof parsed === "object") {
    const obj = parsed as Record<string, unknown>;
    const candidates = [
      "goal",
      "summary",
      "rationale",
      "title",
      "description",
      "verdict",
      "decision",
    ];
    for (const key of candidates) {
      const v = obj[key];
      if (typeof v === "string" && v.trim().length > 0) {
        const headline = extractHeadline(v, depth + 1);
        if (headline) return headline;
      }
    }
    // Try the first item of any list-shaped values (features, bugs, …).
    for (const key of ["features", "items", "bugs", "tech_debt", "plan_items"]) {
      const v = obj[key];
      if (Array.isArray(v) && v.length > 0) {
        for (const item of v) {
          const inner = extractHeadline(item, depth + 1);
          if (inner) return inner;
        }
      }
    }
    return "";
  }
  return "";
}

function clamp(s: string, max: number): string {
  const compact = s.replace(/\s+/g, " ").trim();
  if (compact.length <= max) return compact;
  const cut = compact.slice(0, max);
  const lastSpace = cut.lastIndexOf(" ");
  return (lastSpace > max * 0.6 ? cut.slice(0, lastSpace) : cut) + "…";
}
