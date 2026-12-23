"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import {
  approvalHref,
  waitingLabel,
  type ApprovalItem,
  type ApprovalPlanItem,
} from "@/lib/decisions-inbox";
import type { HeadlineCounters } from "@/lib/schemas";

async function fetchHeadline(): Promise<HeadlineCounters> {
  const r = await fetch("/api/headline", { cache: "no-store" });
  if (!r.ok) throw new Error("headline fetch failed");
  return r.json();
}

type Resolution = { id: string; summary: string; text: string };

async function resolve(args: {
  id: string;
  action: "approve" | "reject";
  reason?: string;
}): Promise<{ text: string }> {
  const r = await fetch(`/api/decisions/${args.id}/${args.action}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ reason: args.reason }),
  });
  const body = (await r.json().catch(() => ({}))) as {
    error?: string;
    job?: string;
    warning?: string;
  };
  if (!r.ok) throw new Error(body.error ?? `${args.action} failed (${r.status})`);
  if (args.action === "reject") return { text: "Rejected." };
  // Only claim a queued run when the route says it queued one.
  return { text: body.warning ?? (body.job === "queued" ? "Approved · engineer run queued." : "Approved.") };
}

/**
 * The decision waiting on the owner, pinned at the top of Home's feed. This
 * is the one place Home lists it; everything else on the page links here.
 * Rows come from loadNeedsYou (the same set the counters count), plan items
 * and their provenance stamps from listPendingApprovals.
 */
export function PendingDecisions({
  items,
  total,
  initialHeadline,
}: {
  items: ApprovalItem[];
  total: number;
  initialHeadline: HeadlineCounters;
}) {
  const router = useRouter();
  const [resolved, setResolved] = useState<Resolution[]>([]);

  // A proposal that arrives (or is answered by email) while Home is open
  // changes the polled count; re-render the server snapshot when it does.
  const headline = useQuery({
    queryKey: ["headline"],
    queryFn: fetchHeadline,
    initialData: initialHeadline,
  });
  const count = headline.data?.pending_approvals;
  const seen = useRef(count);
  useEffect(() => {
    if (count !== seen.current) {
      seen.current = count;
      router.refresh();
    }
  }, [count, router]);

  const open = items.filter((i) => !resolved.some((r) => r.id === i.decision_id));
  if (open.length === 0 && resolved.length === 0) return null;
  const more = total - items.length;

  return (
    <section id="pending-decision" aria-label="Waiting for your OK" className="flex scroll-mt-16 flex-col gap-3">
      {resolved.map((r) => (
        <p key={r.id} role="status" className="rounded-xl border border-[var(--line)] bg-[var(--bg-surface)] p-3 text-sm">
          <span className="font-medium">{r.text}</span>{" "}
          <span className="text-[var(--text-muted)]">{r.summary}</span>
        </p>
      ))}
      {open.map((item) => (
        <DecisionCard
          key={item.decision_id}
          item={item}
          onResolved={(text) => {
            setResolved((prev) => [...prev, { id: item.decision_id, summary: item.summary, text }]);
            router.refresh();
          }}
        />
      ))}
      {more > 0 && (
        <Link href="/hq/decisions" className="text-xs text-[var(--text-muted)] hover:text-[var(--accent)]">
          +{more} more waiting on Decisions
        </Link>
      )}
    </section>
  );
}

function DecisionCard({ item, onResolved }: { item: ApprovalItem; onResolved: (text: string) => void }) {
  const [rejecting, setRejecting] = useState(false);
  const [reason, setReason] = useState("");
  const act = useMutation({ mutationFn: resolve, onSuccess: (res) => onResolved(res.text) });
  const busy = act.isPending || act.isSuccess;

  return (
    <article className="rounded-xl border-2 border-[var(--accent)]/70 bg-[var(--bg-surface)] p-4">
      <div className="flex flex-wrap items-baseline gap-x-3 text-xs uppercase tracking-wider text-[var(--text-muted)]">
        <span className="font-semibold text-[var(--accent)]">Waiting for your OK</span>
        <span>{item.project}</span>
        {item.sprint_number !== null && <span>Sprint {item.sprint_number}</span>}
        {item.risk && <span>{item.risk} risk</span>}
        {waitingLabel(item.created_at, Date.now()) && (
          <span suppressHydrationWarning>{waitingLabel(item.created_at, Date.now())}</span>
        )}
      </div>
      <p className="mt-2 break-words text-base text-[var(--text-primary)]">{item.summary}</p>
      <PlanItems items={item.plan_items} />
      <div className="mt-3 flex flex-wrap items-center gap-3">
        <button
          type="button"
          disabled={busy}
          onClick={() => act.mutate({ id: item.decision_id, action: "approve" })}
          className="rounded-md bg-[var(--accent)] px-4 py-2 text-sm font-medium text-white disabled:opacity-50"
        >
          Approve
        </button>
        {!rejecting && (
          <button
            type="button"
            disabled={busy}
            onClick={() => setRejecting(true)}
            className="rounded-md border border-[var(--line)] px-4 py-2 text-sm text-[var(--text-primary)] disabled:opacity-50"
          >
            Reject
          </button>
        )}
        <Link href={approvalHref(item)} className="text-sm text-[var(--accent)] hover:underline">
          Read the full plan →
        </Link>
      </div>
      {rejecting && (
        <form
          className="mt-3 flex flex-wrap gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            act.mutate({ id: item.decision_id, action: "reject", reason: reason.trim() || "operator rejected" });
          }}
        >
          <input
            autoFocus
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            maxLength={4000}
            placeholder="Why? (optional)"
            aria-label="Reason for rejecting"
            className="min-w-0 flex-1 rounded-md border border-[var(--line)] bg-[var(--bg-elevated)] px-3 py-2 text-sm"
          />
          <button
            type="submit"
            disabled={busy}
            className="rounded-md border border-[var(--state-danger)]/60 px-4 py-2 text-sm text-[var(--state-danger)] disabled:opacity-50"
          >
            Confirm reject
          </button>
          <button type="button" onClick={() => setRejecting(false)} className="text-sm text-[var(--text-muted)]">
            Cancel
          </button>
        </form>
      )}
      {act.isError && (
        <p role="alert" className="mt-2 text-sm text-[var(--state-danger)]">
          {act.error.message}
        </p>
      )}
    </article>
  );
}

/** Plan items with the planner's own origin stamp; never inferred here. */
function PlanItems({ items }: { items: ApprovalPlanItem[] }) {
  if (items.length === 0) {
    return (
      <p className="mt-2 text-xs text-[var(--text-muted)]">
        This proposal has no itemised plan; open the full plan to read it.
      </p>
    );
  }
  const anyTagged = items.some((i) => i.origin !== null);
  return (
    <>
      <ul className="mt-2 flex flex-col gap-1">
        {items.slice(0, 6).map((item, i) => (
          <li key={i} className="flex items-baseline gap-2 text-sm text-[var(--text-muted)]">
            <span className="min-w-0 truncate">{item.title}</span>
            {item.origin === "instruction" && (
              <span className="shrink-0 rounded bg-[var(--accent)]/15 px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wider text-[var(--accent)]">
                your instruction
              </span>
            )}
            {item.origin === "crew" && (
              <span className="shrink-0 rounded bg-[var(--bg-elevated)] px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wider text-[var(--text-muted)]">
                crew found
              </span>
            )}
          </li>
        ))}
        {items.length > 6 && (
          <li className="text-xs text-[var(--text-muted)]">+{items.length - 6} more items in the full plan</li>
        )}
      </ul>
      <p className="mt-2 text-xs text-[var(--text-muted)]">
        {anyTagged
          ? "“your instruction” carries out your guidance; “crew found” came from the crew's own findings. The planner stamps these when it writes the plan."
          : "This plan doesn't record where its items came from, so none are tagged."}
      </p>
    </>
  );
}
