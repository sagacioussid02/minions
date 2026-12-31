/**
 * Anthropic dispatch for Surface B — TS twin of ``minions.agent_chat.chat``.
 *
 * One non-streaming Messages call per operator turn. Default model is Haiku
 * 4.5; CEO/CTO/MD seats use Sonnet 4.6. ``MINIONS_AGENT_CHAT_MODEL`` env
 * overrides everything (useful for ops + smoke tests).
 *
 * Failover (the web side of #225): when Anthropic can't serve the call (no
 * credit, dead key, rate limit, outage), the turn goes to Gemini's free tier
 * through Google's OpenAI-compatible endpoint, if a key is set
 * (``MINIONS_SECRET_GEMINI_API_KEY`` or ``GEMINI_API_KEY``). Google may use
 * free-tier prompts to improve its models, so the route allows it only for
 * the founder's own workspace unless ``MINIONS_CHAT_FREE_FALLBACK=all``.
 */

import Anthropic from "@anthropic-ai/sdk";
import {
  operatorQuestionsSection,
  teamMemberLine,
  workStateSection,
  type ChatContext,
} from "./context";
import type { MessageRow } from "./repo";

export const DEFAULT_MODEL = "claude-haiku-4-5-20251001";
export const EXEC_MODEL = "claude-sonnet-4-6";
export const FALLBACK_MODEL = "gemini-2.5-flash";
export const FALLBACK_URL =
  "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions";
const EXEC_ROLES = new Set(["ceo", "cto", "managing_director"]);
const MAX_REPLY_TOKENS = 1024;
const COLD_START_HINT =
  "If the operator asks about specific past work and you don't see notes on it in your context, say so plainly — don't invent details.";

export type ChatReply = {
  text: string;
  model: string;
  promptTokens: number;
  responseTokens: number;
};

export function selectModelFor(ctx: ChatContext): string {
  const override = process.env.MINIONS_AGENT_CHAT_MODEL;
  if (override) return override;
  if (EXEC_ROLES.has(ctx.role)) return EXEC_MODEL;
  return DEFAULT_MODEL;
}

export function renderSystemPrompt(ctx: ChatContext): string {
  const parts: string[] = [ctx.persona.trimEnd()];

  if (ctx.dossierExcerpt) {
    parts.push(
      "# Project dossier (excerpt)\n" +
        "Use this as background on the project you work on. Do not quote it verbatim; refer to it naturally.\n\n" +
        ctx.dossierExcerpt.trimEnd(),
    );
  }

  if (ctx.teammates.length > 0) {
    const lines = [
      "# Your team",
      "These are the people you work with — your project teammates and the " +
        "leadership above you. Refer to them by name when relevant; you know " +
        "who they are and roughly what they do.",
      "",
      ...ctx.teammates.map(teamMemberLine),
    ];
    parts.push(lines.join("\n"));
  }

  // Live store data (#393) goes before the notes and transcripts: those
  // carry scrum-summary prose whose crew-wide question totals the persona
  // must not mistake for the operator's inbox.
  const questionsSection = operatorQuestionsSection(ctx.operatorQuestions);
  if (questionsSection) {
    parts.push(questionsSection);
  }
  const workSection = workStateSection(ctx.workState);
  if (workSection) {
    parts.push(workSection);
  }

  if (ctx.learning.length > 0) {
    const lines = ["# Your active notes (most-confident first)"];
    ctx.learning.forEach((r, i) => {
      lines.push(`${i + 1}. (${r.kind}, ${r.confidence}) ${r.fact}`);
    });
    parts.push(lines.join("\n"));
  }

  if (ctx.transcriptSnippets.length > 0) {
    const lines = ["# Recent work you and teammates produced"];
    for (const m of ctx.transcriptSnippets) {
      const snippet = m.content.slice(0, 400).replace(/\n/g, " ").trim();
      lines.push(`- [${m.crew}/${m.agent_role}] ${snippet}`);
    }
    parts.push(lines.join("\n"));
  }

  if (ctx.coldStart) {
    parts.push(`# Note\n${COLD_START_HINT}`);
  }

  parts.push(
    `When the operator addresses you, answer in first person as ${ctx.displayName}. ` +
      "Keep replies tight — a few sentences unless the question genuinely needs more.",
  );

  return parts.join("\n\n");
}

/** True when Anthropic failed for a reason another provider can route around. */
export function isProviderOutage(err: unknown): boolean {
  const e = err as { status?: number; name?: string; message?: string } | null;
  if (!e) return false;
  const status = typeof e.status === "number" ? e.status : undefined;
  const msg = String(e.message ?? "");
  if (status === undefined) {
    // No HTTP status: a connection error or timeout from the SDK.
    return /connection|timeout|timed out|network|fetch failed/i.test(`${e.name ?? ""} ${msg}`);
  }
  if ([401, 402, 403, 408, 429, 529].includes(status) || status >= 500) return true;
  return status === 400 && /credit balance|billing|quota/i.test(msg);
}

export function fallbackKey(env: Record<string, string | undefined> = process.env): string | null {
  return env.MINIONS_SECRET_GEMINI_API_KEY || env.GEMINI_API_KEY || null;
}

/** May this workspace's chat go to the free tier? */
export function freeFallbackAllowed(
  founder: boolean,
  env: Record<string, string | undefined> = process.env,
): boolean {
  return founder || env.MINIONS_CHAT_FREE_FALLBACK === "all";
}

type Turn = { role: "user" | "assistant"; content: string };

export async function fallbackRespond(args: {
  system: string;
  messages: Turn[];
  key: string;
  fetchImpl?: typeof fetch;
}): Promise<ChatReply> {
  const doFetch = args.fetchImpl ?? fetch;
  const r = await doFetch(FALLBACK_URL, {
    method: "POST",
    headers: { "Content-Type": "application/json", Authorization: `Bearer ${args.key}` },
    body: JSON.stringify({
      model: FALLBACK_MODEL,
      max_tokens: MAX_REPLY_TOKENS,
      messages: [{ role: "system", content: args.system }, ...args.messages],
    }),
  });
  if (!r.ok) {
    const detail = (await r.text()).slice(0, 300);
    throw new Error(`fallback ${FALLBACK_MODEL} failed: ${r.status} ${detail}`);
  }
  const data = (await r.json()) as {
    choices?: Array<{ message?: { content?: string | null } }>;
    usage?: { prompt_tokens?: number; completion_tokens?: number };
  };
  const text = (data.choices?.[0]?.message?.content ?? "").trim();
  if (!text) throw new Error(`fallback ${FALLBACK_MODEL} returned no text`);
  return {
    text,
    model: FALLBACK_MODEL,
    promptTokens: data.usage?.prompt_tokens ?? 0,
    responseTokens: data.usage?.completion_tokens ?? 0,
  };
}

export async function respond(args: {
  history: MessageRow[];
  userMessage: string;
  context: ChatContext;
  /**
   * Caller-supplied context for this turn only (e.g. the Sprint page's Talk
   * button, #294). Appended to the system prompt; never persisted.
   */
  contextNote?: string | null;
  apiKey: string;
  model?: string;
  client?: Anthropic;
  /** Gemini key for failover; null turns failover off. */
  fallbackKey?: string | null;
  fetchImpl?: typeof fetch;
}): Promise<ChatReply> {
  const chosen = args.model ?? selectModelFor(args.context);
  const baseSystem = renderSystemPrompt(args.context);
  const system = args.contextNote
    ? `${baseSystem}\n\n## Context supplied by the operator for this conversation\n${args.contextNote}`
    : baseSystem;

  const messages: Turn[] = args.history.map((m) => ({
    role: m.role === "user" ? ("user" as const) : ("assistant" as const),
    content: m.content,
  }));
  messages.push({ role: "user" as const, content: args.userMessage });

  const client = args.client ?? new Anthropic({ apiKey: args.apiKey });
  let response: Awaited<ReturnType<typeof client.messages.create>>;
  try {
    response = await client.messages.create({
      model: chosen,
      max_tokens: MAX_REPLY_TOKENS,
      system,
      messages,
    });
  } catch (err) {
    if (!args.fallbackKey || !isProviderOutage(err)) throw err;
    console.warn(`[agent-chat] ${chosen} unavailable; falling back to ${FALLBACK_MODEL}`);
    return fallbackRespond({ system, messages, key: args.fallbackKey, fetchImpl: args.fetchImpl });
  }

  const text = response.content
    .map((block) => (block.type === "text" ? block.text : ""))
    .join("")
    .trim();

  return {
    text,
    model: chosen,
    promptTokens: response.usage?.input_tokens ?? 0,
    responseTokens: response.usage?.output_tokens ?? 0,
  };
}
