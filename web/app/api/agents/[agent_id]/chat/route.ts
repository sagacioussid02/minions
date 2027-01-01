/**
 * Surface B — operator click-to-chat with a single agent.
 *
 * POST { thread_id?: string, message: string } → ChatPostResponse
 * GET  ?thread_id=<uuid> → { messages: AgentChatMessage[] }
 *
 * Threads + messages live in agent_chat_threads / agent_chat_messages — the
 * same tables the Python side uses, so either runtime can read either's writes.
 */

import { NextResponse, type NextRequest } from "next/server";
import { z } from "zod";
import { buildAgentContext } from "@/lib/agent-chat/context";
import { fallbackKey, freeFallbackAllowed, respond } from "@/lib/agent-chat/chat";
import {
  agentChatSpendTodayAllTenantsUsd,
  agentChatSpendTodayUsd,
  chatRatePerMinute,
  globalDailyBudgetCap,
  recordChatCost,
  tenantDailyCap,
  userTurnsLastMinute,
} from "@/lib/agent-chat/cost";
import { sql } from "@/lib/db";
import { getCurrentTenant } from "@/lib/tenant";
import {
  appendMessage,
  createThread,
  getThread,
  listMessages,
} from "@/lib/agent-chat/repo";
import { parseAgentId } from "@/lib/agent-chat/roster";
import {
  AgentChatMessageSchema,
  ChatPostBodySchema,
  ChatPostResponseSchema,
} from "@/lib/agent-chat/schemas";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

type RouteParams = { params: Promise<{ agent_id: string }> };

function deriveTitle(message: string): string {
  const oneLine = message.replace(/\s+/g, " ").trim();
  return oneLine.length > 80 ? `${oneLine.slice(0, 77)}…` : oneLine;
}

export async function POST(req: NextRequest, ctx: RouteParams): Promise<Response> {
  const { agent_id } = await ctx.params;
  const parsed = parseAgentId(agent_id);
  if (!parsed) {
    return NextResponse.json({ error: "invalid agent_id" }, { status: 400 });
  }

  let body: z.infer<typeof ChatPostBodySchema>;
  try {
    body = ChatPostBodySchema.parse(await req.json());
  } catch (err) {
    return NextResponse.json(
      { error: err instanceof Error ? err.message : "invalid body" },
      { status: 400 },
    );
  }

  const apiKey = process.env.ANTHROPIC_API_KEY;
  if (!apiKey) {
    return NextResponse.json(
      { error: "ANTHROPIC_API_KEY is not configured on this deployment" },
      { status: 503 },
    );
  }

  // Limits on the shared Anthropic key (see lib/agent-chat/cost.ts):
  // per-tenant rate, per-tenant daily cap, then a global daily hard cap.
  const tenant = await getCurrentTenant();
  const rate = chatRatePerMinute();
  const recentTurns = await userTurnsLastMinute();
  if (recentTurns >= rate) {
    return NextResponse.json(
      { error: `too many messages: ${rate} per minute. Try again shortly.` },
      { status: 429, headers: { "Retry-After": "60" } },
    );
  }

  // One UTC window for the whole admission (#166): capture the instant
  // once and pass it to both spend reads, so the tenant and global checks
  // can't straddle midnight into different days.
  const admissionAsOf = new Date();
  const cap = tenantDailyCap(tenant);
  const spentToday = await agentChatSpendTodayUsd(admissionAsOf);
  // A nonfinite spend means today's total is UNKNOWN (the ledger read
  // failed, or its aggregate was missing/nonfinite) — not that a cap was
  // reached. Answer a distinct 503 with no invented spend figure, before
  // any thread mutation or provider dispatch, so the operator learns the
  // ledger is unavailable instead of waiting for a midnight reset (#166).
  if (!Number.isFinite(spentToday)) {
    return NextResponse.json(
      {
        error:
          "agent chat is temporarily unavailable: today's spend could not be verified. Try again shortly.",
      },
      { status: 503, headers: { "Retry-After": "30" } },
    );
  }
  if (spentToday >= cap) {
    return NextResponse.json(
      {
        error: `agent chat is over your daily spend cap ($${spentToday.toFixed(4)} of $${cap.toFixed(2)}). Resets at midnight UTC.`,
        spent_today_usd: spentToday,
        cap_usd: cap,
      },
      { status: 429 },
    );
  }

  const globalCap = globalDailyBudgetCap();
  const globalSpent = await agentChatSpendTodayAllTenantsUsd(admissionAsOf);
  if (!Number.isFinite(globalSpent)) {
    return NextResponse.json(
      {
        error:
          "agent chat is temporarily unavailable: the service-wide spend could not be verified. Try again shortly.",
      },
      { status: 503, headers: { "Retry-After": "30" } },
    );
  }
  if (globalSpent >= globalCap) {
    return NextResponse.json(
      {
        error:
          "agent chat is paused for today: the service-wide daily limit is reached. Resets at midnight UTC.",
      },
      { status: 429 },
    );
  }

  try {
    // Resolve or open the thread.
    let thread = body.thread_id ? await getThread(body.thread_id) : null;
    if (body.thread_id && !thread) {
      return NextResponse.json({ error: "thread not found" }, { status: 404 });
    }
    if (thread && thread.agent_id !== agent_id) {
      return NextResponse.json(
        { error: "thread belongs to a different agent" },
        { status: 409 },
      );
    }
    if (!thread) {
      thread = await createThread({
        agentId: agent_id,
        project: parsed.project,
        title: deriveTitle(body.message),
      });
    }

    // Build context + dispatch.
    const [context, history] = await Promise.all([
      buildAgentContext(parsed),
      listMessages(thread.id),
    ]);

    // Persist the user turn first so it's durable even if the LLM call fails.
    await appendMessage({
      threadId: thread.id,
      role: "user",
      content: body.message,
    });

    const reply = await respond({
      history,
      userMessage: body.message,
      context,
      contextNote: body.context_note ?? null,
      apiKey,
      fallbackKey: freeFallbackAllowed(Boolean(tenant.founder)) ? fallbackKey() : null,
    });

    const agentMsg = await appendMessage({
      threadId: thread.id,
      role: "agent",
      content: reply.text,
      model: reply.model,
      promptTokens: reply.promptTokens,
      responseTokens: reply.responseTokens,
    });

    // Best-effort cost record. Failure here must not break the reply.
    await recordChatCost({
      agentId: agent_id,
      threadId: thread.id,
      project: parsed.project,
      role: parsed.role,
      model: reply.model,
      inputTokens: reply.promptTokens,
      outputTokens: reply.responseTokens,
    });

    const payload = ChatPostResponseSchema.parse({
      thread_id: thread.id,
      message_id: agentMsg.id,
      reply: reply.text,
      model: reply.model,
      prompt_tokens: reply.promptTokens,
      response_tokens: reply.responseTokens,
    });
    return NextResponse.json(payload);
  } catch (err) {
    console.error("[/api/agents/.../chat POST]", err);
    // First-user test B1: an Ask failure was only logged here, so Home said
    // "No new failures" while the owner read a raw API error. Record it as
    // an activity event the Failures tile counts. Best effort.
    try {
      await sql()`
        INSERT INTO activity_log (ts, event, project, decision_id, crew, run_id, error, payload, tenant_id)
        VALUES (
          NOW(), 'ask_failed', ${parsed.project ?? null}, '', 'agent_chat',
          ${`ask-failed-${agent_id}-${Date.now()}`},
          ${(err instanceof Error ? err.message : String(err)).slice(0, 500)},
          ${JSON.stringify({ agent_id, agents: [parsed.role] })}::jsonb, ${tenant.tenant_id}
        )
      `;
    } catch (logErr) {
      console.error("[/api/agents/.../chat POST] could not record ask_failed", logErr);
    }
    return NextResponse.json(
      { error: err instanceof Error ? err.message : "internal" },
      { status: 500 },
    );
  }
}

export async function GET(req: NextRequest, ctx: RouteParams): Promise<Response> {
  const { agent_id } = await ctx.params;
  const parsed = parseAgentId(agent_id);
  if (!parsed) {
    return NextResponse.json({ error: "invalid agent_id" }, { status: 400 });
  }

  const threadId = req.nextUrl.searchParams.get("thread_id");
  if (!threadId) {
    return NextResponse.json({ error: "thread_id query param required" }, { status: 400 });
  }

  try {
    const thread = await getThread(threadId);
    if (!thread) {
      return NextResponse.json({ error: "thread not found" }, { status: 404 });
    }
    if (thread.agent_id !== agent_id) {
      return NextResponse.json(
        { error: "thread belongs to a different agent" },
        { status: 409 },
      );
    }
    const rows = await listMessages(threadId);
    const messages = rows.map((r) => AgentChatMessageSchema.parse(r));
    return NextResponse.json({ messages });
  } catch (err) {
    console.error("[/api/agents/.../chat GET]", err);
    return NextResponse.json(
      { error: err instanceof Error ? err.message : "internal" },
      { status: 500 },
    );
  }
}
