"use client";

import { useMemo, useRef, useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { Avatar } from "@/components/Avatar";
import { AgentChatPanel } from "@/components/agent-chat/AgentChatPanel";
import { askTargetGroups, crewInterlocutor } from "@/lib/lively-home";
import { prettyRole, roleShortLabel } from "@/lib/roles";
import type { AgentState } from "@/lib/schemas";

/**
 * "Ask your crew" (#347 Phase 2): a question bar on Home. It is a thin
 * front door on the EXISTING per-agent chat — same POST
 * /api/agents/[id]/chat route, same threads table, same tenant scoping —
 * addressed by default to the crew's spokesperson (crewInterlocutor():
 * product owner, then manager, then CEO, then the busiest agent).
 * Phase 3 adds the "Talking to" picker: any member, grouped by project,
 * can be addressed directly; each member keeps their own thread and
 * exchange list here, so switching members never mixes conversations.
 * No new chat backend, no new store: the thread this bar opens is the
 * same thread the full chat panel shows for that agent.
 *
 * Answers render as cards under the bar, in the feed area. The first
 * message of a thread carries a context_note saying the question came
 * from Home (portfolio-wide view), so a general question gets a
 * whole-crew answer; the note rides that turn only and is never stored
 * (the chat route's contract).
 */

const STARTERS = [
  "What did you do today?",
  "Is anything broken?",
  "Plan the next sprint",
] as const;

const HOME_CONTEXT_NOTE =
  "This question was asked from the HQ Home page, where the owner sees the " +
  "whole portfolio at once: what changed since their last visit, who is " +
  "working, pending approvals, and the activity feed. Answer for the whole " +
  "crew when the question is general, not only for your own project.";

/** A member the owner picked directly (#347 Phase 3) is not speaking for
 *  the crew — their first-turn note says so. */
const DIRECT_CONTEXT_NOTE =
  "This question was asked from the HQ Home page and addressed to you " +
  "directly by the owner — answer for yourself and your own work, not " +
  "for the whole crew.";

type Exchange = {
  id: number;
  question: string;
  answer: string | null;
  error: string | null;
  pending: boolean;
};

/** One member's Home conversation (#347 Phase 3). The chat route is
 *  per-agent (/api/agents/[id]/chat), so each member's thread id and
 *  exchanges are kept apart — a thread minted with one member is never
 *  sent to another member's route. */
type Convo = { threadId: string | null; exchanges: Exchange[] };

const EMPTY_CONVO: Convo = { threadId: null, exchanges: [] };

type ChatPostResponse = {
  thread_id: string;
  message_id: string;
  reply: string;
  model: string;
  prompt_tokens: number;
  response_tokens: number;
};

async function postChat(args: {
  agentId: string;
  threadId: string | null;
  message: string;
  contextNote?: string;
}): Promise<ChatPostResponse> {
  const r = await fetch(`/api/agents/${encodeURIComponent(args.agentId)}/chat`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({
      thread_id: args.threadId ?? undefined,
      message: args.message,
      context_note: args.contextNote,
    }),
  });
  if (!r.ok) {
    const errBody = (await r.json().catch(() => ({}))) as { error?: string };
    throw new Error(errBody.error ?? `chat post failed (${r.status})`);
  }
  return (await r.json()) as ChatPostResponse;
}

export function AskCrew({ agents }: { agents: AgentState[] }) {
  const interlocutor = useMemo(() => crewInterlocutor(agents), [agents]);
  const groups = useMemo(() => askTargetGroups(agents), [agents]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [draft, setDraft] = useState("");
  const [convos, setConvos] = useState<Record<string, Convo>>({});
  const [showFullChat, setShowFullChat] = useState(false);
  const nextId = useRef(1);

  const patchConvo = (agentId: string, fn: (c: Convo) => Convo) =>
    setConvos((prev) => ({
      ...prev,
      [agentId]: fn(prev[agentId] ?? EMPTY_CONVO),
    }));

  const sendMutation = useMutation({
    mutationFn: postChat,
    onSuccess: (resp, vars) => {
      patchConvo(vars.agentId, (c) => ({
        threadId: resp.thread_id,
        exchanges: c.exchanges.map((x) =>
          x.question === vars.message && x.pending
            ? { ...x, answer: resp.reply, pending: false }
            : x,
        ),
      }));
    },
    onError: (e: Error, vars) => {
      patchConvo(vars.agentId, (c) => ({
        ...c,
        exchanges: c.exchanges.map((x) =>
          x.question === vars.message && x.pending
            ? { ...x, error: e.message, pending: false }
            : x,
        ),
      }));
    },
  });

  if (!interlocutor) return null;
  // The picker defaults to the spokesperson; a picked member stays picked
  // until they leave the roster, then the spokesperson takes over again.
  const agent =
    (selectedId ? agents.find((a) => a.id === selectedId) : undefined) ??
    interlocutor;
  const convo = convos[agent.id] ?? EMPTY_CONVO;
  const threadId = convo.threadId;
  const exchanges = convo.exchanges;
  const isSpokesperson = agent.id === interlocutor.id;
  const displayName = agent.display_name?.trim() || roleShortLabel(agent.role);
  const optionLabel = (a: AgentState) =>
    `${a.display_name?.trim() || roleShortLabel(a.role)} · ${prettyRole(a.role)}`;

  function send(raw: string) {
    const message = raw.trim();
    if (!message || sendMutation.isPending) return;
    const id = nextId.current++;
    patchConvo(agent.id, (c) => ({
      ...c,
      exchanges: [
        ...c.exchanges,
        { id, question: message, answer: null, error: null, pending: true },
      ],
    }));
    sendMutation.mutate({
      agentId: agent.id,
      threadId,
      message,
      // The Home context belongs to the thread's first turn only — the
      // thread's own history carries it from there. A directly picked
      // member gets the direct-address note instead of the spokesperson's.
      contextNote:
        threadId === null
          ? isSpokesperson
            ? HOME_CONTEXT_NOTE
            : DIRECT_CONTEXT_NOTE
          : undefined,
    });
    setDraft("");
  }

  return (
    <section
      aria-label="Ask your crew"
      className="rounded-xl border border-[var(--line)] bg-[var(--bg-surface)] p-4"
    >
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <h2 className="text-base font-semibold tracking-tight text-[var(--text-primary)]">
          Ask your crew
        </h2>
        <span className="flex items-center gap-1.5 text-xs text-[var(--text-muted)]">
          <Avatar seed={agent.id} size={18} />
          {isSpokesperson
            ? `${displayName} · ${prettyRole(agent.role)} answers for the crew`
            : `${displayName} · ${prettyRole(agent.role)} — answering directly`}
        </span>
        <span className="ml-auto flex items-center gap-2">
          <label className="flex items-center gap-2 text-xs text-[var(--text-muted)]">
            Talking to
            <select
              aria-label="Choose who to talk to"
              value={agent.id}
              onChange={(e) => setSelectedId(e.target.value)}
              className="rounded-md border border-[var(--line)] bg-[var(--bg-elevated)] px-2 py-1 text-xs text-[var(--text-primary)]"
            >
              {groups.length > 1
                ? groups.map((g) => (
                    <optgroup
                      key={g.project ?? "__shared"}
                      label={g.project ?? "Shared crew"}
                    >
                      {g.agents.map((a) => (
                        <option key={a.id} value={a.id}>
                          {optionLabel(a)}
                        </option>
                      ))}
                    </optgroup>
                  ))
                : groups.flatMap((g) =>
                    g.agents.map((a) => (
                      <option key={a.id} value={a.id}>
                        {optionLabel(a)}
                      </option>
                    )),
                  )}
            </select>
          </label>
          {threadId && (
            <button
              type="button"
              onClick={() => setShowFullChat(true)}
              className="text-xs text-[var(--accent)] hover:underline"
            >
              Continue in full chat →
            </button>
          )}
        </span>
      </div>

      <div className="mt-3 flex flex-wrap gap-2">
        {STARTERS.map((s) => (
          <button
            key={s}
            type="button"
            disabled={sendMutation.isPending}
            onClick={() => send(s)}
            className="rounded-full border border-[var(--line)] px-3 py-1 text-xs text-[var(--text-muted)] transition-colors hover:border-[var(--accent)]/60 hover:text-[var(--text-primary)] disabled:cursor-not-allowed disabled:opacity-50"
          >
            {s}
          </button>
        ))}
      </div>

      <form
        className="mt-3 flex gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          send(draft);
        }}
      >
        <input
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          placeholder={`Ask ${displayName} anything…`}
          disabled={sendMutation.isPending}
          className="min-w-0 flex-1 rounded-md border border-[var(--line)] bg-[var(--bg-elevated)] px-3 py-2 text-sm text-[var(--text-primary)] outline-none placeholder:text-[var(--text-muted)] focus:border-[var(--accent)]/60 disabled:opacity-50"
        />
        <button
          type="submit"
          disabled={!draft.trim() || sendMutation.isPending}
          className="shrink-0 rounded-md border border-[var(--accent)]/40 px-4 py-2 text-sm text-[var(--accent)] transition hover:bg-[var(--accent)]/10 disabled:cursor-not-allowed disabled:opacity-50"
        >
          {sendMutation.isPending ? "asking…" : "Ask"}
        </button>
      </form>

      {exchanges.length > 0 && (
        <ul className="mt-4 flex flex-col gap-3">
          {exchanges.map((x) => (
            <li
              key={x.id}
              className="rounded-xl border border-[var(--line)] bg-[var(--bg-elevated)] p-3"
            >
              <div className="text-xs font-medium uppercase tracking-wider text-[var(--text-muted)]">
                You asked
              </div>
              <p className="mt-0.5 text-sm text-[var(--text-primary)]">{x.question}</p>
              <div className="mt-2 flex items-start gap-2">
                <Avatar seed={agent.id} size={22} />
                <div className="min-w-0 flex-1">
                  <div className="text-xs text-[var(--text-muted)]">
                    {displayName} · {prettyRole(agent.role)}
                  </div>
                  {x.pending ? (
                    <p className="mt-0.5 animate-pulse text-sm italic text-[var(--text-muted)]">
                      …thinking
                    </p>
                  ) : x.error ? (
                    <p className="mt-0.5 rounded border border-rose-400/40 bg-rose-400/10 px-2 py-1 text-sm text-rose-700">
                      The crew couldn&apos;t answer: {x.error}
                    </p>
                  ) : (
                    <p className="mt-0.5 whitespace-pre-wrap break-words text-sm text-[var(--text-primary)]">
                      {x.answer}
                    </p>
                  )}
                </div>
              </div>
            </li>
          ))}
        </ul>
      )}

      <p className="mt-3 text-[10px] text-[var(--text-muted)]">
        agent persona · simulated from learning store + recent work · the same
        conversation as {displayName}&apos;s Talk chat on the Roster
      </p>

      {showFullChat && (
        <AgentChatPanel agent={agent} onClose={() => setShowFullChat(false)} />
      )}
    </section>
  );
}
