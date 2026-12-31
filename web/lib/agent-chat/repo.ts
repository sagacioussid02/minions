/**
 * Postgres reads + writes for Surface B chat (B3).
 *
 * Shared with the Python side via the same Neon database. Tables created in
 * minions/db/migrations/0010_agent_chat.sql; learning + transcripts + dossier
 * tables are migrations 0004 / 0008 / 0007.
 */

import { randomUUID } from "node:crypto";
import { sql } from "../db";
import { getTenantId } from "../tenant";

// ---------- Threads + messages (R/W) ----------

export type ThreadRow = {
  id: string;
  agent_id: string;
  project: string | null;
  title: string | null;
  created_at: string;
  last_message_at: string;
};

export type MessageRow = {
  id: string;
  thread_id: string;
  role: "user" | "agent";
  content: string;
  created_at: string;
  model: string | null;
  prompt_tokens: number | null;
  response_tokens: number | null;
};

async function ensureChatTable(): Promise<boolean> {
  const s = sql();
  const rows = (await s`
    SELECT to_regclass('public.agent_chat_threads') IS NOT NULL AS ok
  `) as Array<{ ok: boolean }>;
  return Boolean(rows[0]?.ok);
}

export async function getThread(threadId: string): Promise<ThreadRow | null> {
  if (!(await ensureChatTable())) return null;
  const s = sql();
  const tid = await getTenantId();
  const rows = (await s`
    SELECT id, agent_id, project, title, created_at, last_message_at
    FROM agent_chat_threads
    WHERE id = ${threadId}
      AND tenant_id = ${tid}
    LIMIT 1
  `) as Array<{
    id: string;
    agent_id: string;
    project: string | null;
    title: string | null;
    created_at: Date;
    last_message_at: Date;
  }>;
  const r = rows[0];
  if (!r) return null;
  return {
    ...r,
    created_at: r.created_at.toISOString(),
    last_message_at: r.last_message_at.toISOString(),
  };
}

export async function listThreadsForAgent(agentId: string): Promise<ThreadRow[]> {
  if (!(await ensureChatTable())) return [];
  const s = sql();
  const tid = await getTenantId();
  const rows = (await s`
    SELECT id, agent_id, project, title, created_at, last_message_at
    FROM agent_chat_threads
    WHERE agent_id = ${agentId}
      AND tenant_id = ${tid}
    ORDER BY last_message_at DESC
    LIMIT 100
  `) as Array<{
    id: string;
    agent_id: string;
    project: string | null;
    title: string | null;
    created_at: Date;
    last_message_at: Date;
  }>;
  return rows.map((r) => ({
    ...r,
    created_at: r.created_at.toISOString(),
    last_message_at: r.last_message_at.toISOString(),
  }));
}

export async function listMessages(threadId: string): Promise<MessageRow[]> {
  if (!(await ensureChatTable())) return [];
  const s = sql();
  const tid = await getTenantId();
  const rows = (await s`
    SELECT id, thread_id, role, content, created_at, model, prompt_tokens, response_tokens
    FROM agent_chat_messages
    WHERE thread_id = ${threadId}
      AND tenant_id = ${tid}
    ORDER BY created_at ASC
  `) as Array<{
    id: string;
    thread_id: string;
    role: "user" | "agent";
    content: string;
    created_at: Date;
    model: string | null;
    prompt_tokens: number | null;
    response_tokens: number | null;
  }>;
  return rows.map((r) => ({
    ...r,
    created_at: r.created_at.toISOString(),
  }));
}

export async function createThread(args: {
  agentId: string;
  project: string | null;
  title: string | null;
}): Promise<ThreadRow> {
  const s = sql();
  const tid = await getTenantId();
  const id = randomUUID();
  const now = new Date();
  const payload = {
    id,
    agent_id: args.agentId,
    project: args.project,
    title: args.title,
    created_at: now.toISOString(),
    last_message_at: now.toISOString(),
  };
  await s`
    INSERT INTO agent_chat_threads (
      id, agent_id, project, title, created_at, last_message_at, payload, tenant_id
    ) VALUES (
      ${id}, ${args.agentId}, ${args.project}, ${args.title}, ${now}, ${now}, ${JSON.stringify(payload)}::jsonb, ${tid}
    )
  `;
  return {
    id,
    agent_id: args.agentId,
    project: args.project,
    title: args.title,
    created_at: now.toISOString(),
    last_message_at: now.toISOString(),
  };
}

export async function appendMessage(args: {
  threadId: string;
  role: "user" | "agent";
  content: string;
  model?: string | null;
  promptTokens?: number | null;
  responseTokens?: number | null;
}): Promise<MessageRow> {
  const s = sql();
  const tid = await getTenantId();
  const id = randomUUID();
  const now = new Date();
  const payload = {
    id,
    thread_id: args.threadId,
    role: args.role,
    content: args.content,
    created_at: now.toISOString(),
    model: args.model ?? null,
    prompt_tokens: args.promptTokens ?? null,
    response_tokens: args.responseTokens ?? null,
  };
  await s`
    INSERT INTO agent_chat_messages (
      id, thread_id, role, content, created_at,
      model, prompt_tokens, response_tokens, payload, tenant_id
    ) VALUES (
      ${id}, ${args.threadId}, ${args.role}, ${args.content}, ${now},
      ${args.model ?? null}, ${args.promptTokens ?? null}, ${args.responseTokens ?? null},
      ${JSON.stringify(payload)}::jsonb, ${tid}
    )
  `;
  await s`
    UPDATE agent_chat_threads SET last_message_at = ${now}
    WHERE id = ${args.threadId} AND tenant_id = ${tid}
  `;
  return {
    id,
    thread_id: args.threadId,
    role: args.role,
    content: args.content,
    created_at: now.toISOString(),
    model: args.model ?? null,
    prompt_tokens: args.promptTokens ?? null,
    response_tokens: args.responseTokens ?? null,
  };
}

// ---------- Context inputs (read-only) ----------

export type LearningSnippet = {
  fact: string;
  kind: string;
  confidence: "high" | "medium" | "low";
};

export async function listLearningForAgent(
  agentId: string,
  limit = 15,
): Promise<LearningSnippet[]> {
  const s = sql();
  const hasTable = (await s`
    SELECT to_regclass('public.agent_learning') IS NOT NULL AS ok
  `) as Array<{ ok: boolean }>;
  if (!hasTable[0]?.ok) return [];
  const tid = await getTenantId();
  // Active records only — exclude superseded + expired. Confidence first, recency second.
  const rows = (await s`
    SELECT payload
    FROM agent_learning
    WHERE agent_id = ${agentId}
      AND tenant_id = ${tid}
      -- K-5: a retro lesson reaches a prompt only through scoped presentation.
      AND source_type <> 'retro'
      AND superseded_by IS NULL
      AND (expires_at IS NULL OR expires_at > NOW())
    ORDER BY
      CASE confidence WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END ASC,
      COALESCE(last_used_at, created_at) DESC
    LIMIT ${Math.min(Math.max(limit, 1), 50)}
  `) as Array<{ payload: Record<string, unknown> }>;
  return rows.map((r) => ({
    fact: String(r.payload.fact ?? ""),
    kind: String(r.payload.kind ?? "other"),
    confidence: (r.payload.confidence as LearningSnippet["confidence"]) ?? "low",
  }));
}

export type TranscriptSnippet = {
  crew: string;
  agent_role: string;
  content: string;
};

export async function listRecentTranscripts(
  project: string | null,
  limit = 5,
): Promise<TranscriptSnippet[]> {
  const s = sql();
  const hasTable = (await s`
    SELECT to_regclass('public.crew_transcripts') IS NOT NULL AS ok
  `) as Array<{ ok: boolean }>;
  if (!hasTable[0]?.ok) return [];
  const capped = Math.min(Math.max(limit, 1), 25);
  const tid = await getTenantId();
  const rows = (project
    ? ((await s`
        SELECT crew, agent_role, payload->>'content' AS content
        FROM crew_transcripts
        WHERE project = ${project}
          AND tenant_id = ${tid}
        ORDER BY created_at DESC
        LIMIT ${capped}
      `) as Array<{ crew: string; agent_role: string; content: string | null }>)
    : ((await s`
        SELECT crew, agent_role, payload->>'content' AS content
        FROM crew_transcripts
        WHERE tenant_id = ${tid}
        ORDER BY created_at DESC
        LIMIT ${capped}
      `) as Array<{ crew: string; agent_role: string; content: string | null }>));
  return rows.map((r) => ({
    crew: r.crew,
    agent_role: r.agent_role,
    content: r.content ?? "",
  }));
}

export async function latestMergedDossierMarkdown(project: string): Promise<string | null> {
  const s = sql();
  const hasTable = (await s`
    SELECT to_regclass('public.dossier_drafts') IS NOT NULL AS ok
  `) as Array<{ ok: boolean }>;
  if (!hasTable[0]?.ok) return null;
  const tid = await getTenantId();
  const rows = (await s`
    SELECT payload->>'markdown' AS markdown
    FROM dossier_drafts
    WHERE project = ${project} AND status = 'merged'
      AND tenant_id = ${tid}
    ORDER BY merged_at DESC NULLS LAST, generated_at DESC
    LIMIT 1
  `) as Array<{ markdown: string | null }>;
  return rows[0]?.markdown ?? null;
}

export type OperatorQuestions = {
  /** Unanswered questions addressed to the operator, live statuses only. */
  waiting: number;
  /** The oldest few waiting questions (text + asker), oldest first. */
  questions: Array<{ question: string; askerRole: string }>;
};

/**
 * Questions waiting on the operator, for persona chat context (#393).
 *
 * The slice is the operator inbox's own definition — target_role 'operator',
 * no answer recorded, live status — read from the same questions table the
 * inbox queries (cf. listOpenQuestions in lib/queries). Personas cite these
 * figures only; the crew-wide live total in scrum summaries is a different
 * slice and must never reach the operator as "waiting on you".
 */
export async function listWaitingOperatorQuestions(
  project: string | null,
  limit = 5,
): Promise<OperatorQuestions | null> {
  const s = sql();
  const hasTable = (await s`
    SELECT to_regclass('public.questions') IS NOT NULL AS ok
  `) as Array<{ ok: boolean }>;
  if (!hasTable[0]?.ok) return null;
  const tid = await getTenantId();
  const capped = Math.min(Math.max(limit, 1), 10);
  const rows = (await s`
    SELECT payload->>'question' AS question,
           payload->>'asker_role' AS asker_role,
           count(*) OVER ()::int AS total
    FROM questions
    WHERE tenant_id = ${tid}
      AND target_role = 'operator'
      AND status IN ('open', 'escalated', 'asked')
      AND payload->>'answer' IS NULL
      AND (${project}::text IS NULL OR project = ${project})
    ORDER BY created_at ASC
    LIMIT ${capped}
  `) as Array<{ question: string | null; asker_role: string | null; total: number }>;
  if (rows.length === 0) return { waiting: 0, questions: [] };
  return {
    waiting: Number(rows[0].total),
    questions: rows
      .filter((r) => r.question)
      .map((r) => ({ question: r.question as string, askerRole: r.asker_role ?? "crew" })),
  };
}

export async function lookupDisplayName(args: {
  project: string | null;
  role: string;
}): Promise<string | null> {
  const s = sql();
  const tid = await getTenantId();
  const rows = (await s`
    SELECT payload->>'proposer_display_name' AS display_name
    FROM decisions
    WHERE payload->>'proposer_role' = ${args.role}
      AND tenant_id = ${tid}
      AND (
        ${args.project}::text IS NULL OR project = ${args.project}
      )
      AND payload ? 'proposer_display_name'
      AND payload->>'proposer_display_name' <> ''
    ORDER BY created_at DESC
    LIMIT 1
  `) as Array<{ display_name: string | null }>;
  return rows[0]?.display_name ?? null;
}

/**
 * The project's work as it stands, read live (first-user test B1).
 *
 * Ask your crew answered "nothing is broken" while the bug sat unfixed on
 * main and the owner's "Request changes" review sat on the only PR: its
 * context held crew prose (transcripts, notes) and nothing about PR state,
 * reviews or task status. These rows are the facts it may state.
 */
export type WorkStatePr = {
  number: number | null;
  title: string | null;
  ci: string | null;
  crewReview: string | null;
  githubReview: string | null;
  lastSyncedAt: string | null;
};
/**
 * Counts are taken over every row before any sample is cut (review of #602:
 * counting after LIMIT turned a 45-task sprint into "20 tasks"). A failed
 * read is reported as unavailable, never as an empty project.
 */
export type WorkState =
  | { available: false; readAt: string }
  | {
      available: true;
      readAt: string;
      /** Distinct open PRs, by PR URL. */
      openPrCount: number;
      /** A sample of at most WORK_STATE_PR_SAMPLE of them, newest first. */
      openPrs: WorkStatePr[];
      /** The newest sprint that has tasks, or null when there are none. */
      sprintNumber: number | null;
      taskTotal: number;
      tasksByStatus: Record<string, number>;
      openTaskCount: number;
      /** A sample of at most WORK_STATE_TASK_SAMPLE open tasks. */
      openTasks: Array<{ title: string; status: string }>;
    };

export const WORK_STATE_PR_SAMPLE = 5;
export const WORK_STATE_TASK_SAMPLE = 20;
const CLOSED_TASK = ["done", "cancelled"];

export async function loadWorkState(project: string | null): Promise<WorkState | null> {
  if (!project) return null;
  const readAt = new Date().toISOString();
  try {
    const s = sql();
    const tid = await getTenantId();
    // One row per PR (a re-saved or repair run must not count twice), and
    // repair rows never stand for a PR of their own.
    const prRows = (await s`
      WITH open_prs AS (
        SELECT DISTINCT ON (pr_url)
               pr_url,
               completed_at,
               (payload->>'pr_number')::int AS number,
               payload->>'pr_title' AS title,
               COALESCE(payload->>'gh_check_conclusion', payload->>'ci_conclusion') AS ci,
               payload->>'review_status' AS crew_review,
               payload->>'gh_review_state' AS github_review,
               payload->>'last_synced_at' AS last_synced_at
        FROM engineer_runs
        WHERE tenant_id = ${tid} AND project = ${project}
          AND pr_url IS NOT NULL AND (pr_state IS NULL OR pr_state = 'open')
          AND COALESCE(payload->>'repair_of_decision_id', '') = ''
        ORDER BY pr_url, completed_at DESC
      )
      SELECT *, COUNT(*) OVER () AS total
      FROM open_prs
      ORDER BY completed_at DESC
      LIMIT ${WORK_STATE_PR_SAMPLE}
    `) as Array<{
      number: number | null;
      title: string | null;
      ci: string | null;
      crew_review: string | null;
      github_review: string | null;
      last_synced_at: string | null;
      total: number | string;
    }>;
    const sprint = (await s`
      SELECT MAX(sprint_number) AS n FROM tasks WHERE tenant_id = ${tid} AND project = ${project}
    `) as Array<{ n: number | null }>;
    const sprintNumber = sprint[0]?.n ?? null;
    const counts = (sprintNumber === null
      ? []
      : await s`
          SELECT status, COUNT(*) AS n
          FROM tasks
          WHERE tenant_id = ${tid} AND project = ${project} AND sprint_number = ${sprintNumber}
          GROUP BY status
        `) as Array<{ status: string; n: number | string }>;
    const openTasks = (sprintNumber === null
      ? []
      : await s`
          SELECT title, status
          FROM tasks
          WHERE tenant_id = ${tid} AND project = ${project} AND sprint_number = ${sprintNumber}
            AND status NOT IN ('done', 'cancelled')
          ORDER BY created_at
          LIMIT ${WORK_STATE_TASK_SAMPLE}
        `) as Array<{ title: string; status: string }>;
    const tasksByStatus: Record<string, number> = {};
    for (const c of counts) tasksByStatus[c.status] = Number(c.n);
    const taskTotal = Object.values(tasksByStatus).reduce((a, n) => a + n, 0);
    const openTaskCount = Object.entries(tasksByStatus)
      .filter(([k]) => !CLOSED_TASK.includes(k))
      .reduce((a, [, n]) => a + n, 0);
    return {
      available: true,
      readAt,
      openPrCount: prRows.length ? Number(prRows[0].total) : 0,
      openPrs: prRows.map((p) => ({
        number: p.number,
        title: p.title,
        ci: p.ci,
        crewReview: p.crew_review,
        githubReview: p.github_review,
        lastSyncedAt: p.last_synced_at,
      })),
      sprintNumber,
      taskTotal,
      tasksByStatus,
      openTaskCount,
      openTasks,
    };
  } catch {
    return { available: false, readAt };
  }
}
