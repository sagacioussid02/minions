"use client";

import { useQuery } from "@tanstack/react-query";

type ReqQuestion = { id: string; status: string; question: string; answer: string | null };
type WorkRequest = {
  id: string;
  project: string;
  text: string;
  status: "queued" | "clarifying" | "filed" | "refused" | "failed";
  result: {
    reason?: string;
    issues?: number[];
    decisions?: string[];
    assumptions?: string[];
  } | null;
  created_at: string;
  questions: ReqQuestion[];
};

async function fetchRequests(): Promise<{ requests: WorkRequest[] }> {
  const r = await fetch("/api/requests", { cache: "no-store" });
  if (!r.ok) throw new Error("could not load requests");
  return r.json();
}

const STATUS_LABEL: Record<WorkRequest["status"], string> = {
  queued: "paused",
  clarifying: "paused",
  filed: "scoped",
  refused: "not taken",
  failed: "failed",
};

/**
 * Past one-off requests for one project, shown in that project's row on the
 * Crew dashboard. The request form is gone: its worker isn't part of this
 * deployment (#183), and a box nobody can type in read as broken. It returns
 * when requests run on the job queue. Use "Your instructions" on Home for guidance.
 * Renders nothing for a project with no past requests.
 */
export function RequestBox({ project }: { project: string }) {
  const list = useQuery({
    queryKey: ["work-requests"],
    queryFn: fetchRequests,
    refetchInterval: 60_000,
  });
  const mine = (list.data?.requests ?? []).filter((r) => r.project === project);
  if (mine.length === 0) return null;

  return (
    <details className="mt-4 rounded-lg border border-[var(--line)] bg-[var(--bg-surface)] p-3">
      <summary className="cursor-pointer text-xs uppercase tracking-wider text-[var(--text-muted)]">
        Past requests · {mine.length}
      </summary>
      <div className="mt-3 flex flex-col gap-3">
        {mine.map((r) => (
          <RequestCard key={r.id} req={r} />
        ))}
      </div>
    </details>
  );
}

function RequestCard({ req }: { req: WorkRequest }) {
  const res = req.result ?? {};
  return (
    <article className="rounded-xl border border-[var(--line)] bg-[var(--bg-elevated)] p-4">
      <div className="mb-1 flex items-center justify-between gap-3">
        <span className="font-mono text-xs text-[var(--accent)]">{req.project}</span>
        <span className="rounded border border-[var(--line)] px-2 py-0.5 text-[10px] uppercase tracking-wider text-[var(--text-muted)]">
          {STATUS_LABEL[req.status]}
        </span>
      </div>
      {/* Request text is user input: rendered as text, never as HTML. */}
      <p className="whitespace-pre-wrap text-sm">{req.text}</p>

      {(req.status === "queued" || req.status === "clarifying") && (
        <p className="mt-2 text-xs text-[var(--text-muted)]">
          Not picked up: one-off requests are paused until they run on the job queue.
        </p>
      )}
      {req.status === "filed" && (
        <p className="mt-2 text-xs text-[var(--text-muted)]">
          {res.issues?.length ? `Filed ${res.issues.length} issue(s). ` : ""}
          {res.decisions?.length
            ? `${res.decisions.length} item(s) wait for your approval in the decisions queue.`
            : "Approved work is queued for the crew."}
        </p>
      )}
      {(req.status === "refused" || req.status === "failed") && res.reason && (
        <p className="mt-2 text-xs text-[var(--text-muted)]">{res.reason}</p>
      )}
    </article>
  );
}
