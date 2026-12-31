"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { DEFAULT_LAUNCH_BUDGET_USD, MAX_LAUNCH_BUDGET_USD } from "@/lib/launch-setup";
import {
  heldWaves,
  launchLine,
  launchPosition,
  ledgerLine,
  orderReviewQueue,
  queueNote,
  splitLedger,
  type LaunchProgressRow,
  type LedgerRow,
  type QueueItem,
} from "@/lib/launch-home";
import { timeAgo } from "@/lib/lively-home";

const btn =
  "rounded-md border border-[var(--line)] px-3 py-1.5 text-xs font-medium text-[var(--text-primary)] hover:bg-[var(--bg-hover)] disabled:opacity-50";
const card = "rounded-xl border border-[var(--line)] bg-[var(--bg-surface)] p-4";
const title = "text-base font-semibold tracking-tight text-[var(--text-primary)]";

async function post(body: Record<string, unknown>): Promise<boolean> {
  const r = await fetch("/api/launch-setup", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
  });
  return r.ok;
}

function Progress({ row }: { row: LaunchProgressRow }) {
  const router = useRouter();
  const pos = launchPosition(row);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [usd, setUsd] = useState("");

  async function run(body: Record<string, unknown>) {
    setBusy(true);
    setErr(null);
    const ok = await post({ project: row.project, ...body });
    setBusy(false);
    if (ok) router.refresh();
    else setErr("Could not save. Try again.");
  }

  const amount = Number(usd);
  const validAmount = usd.trim() !== "" && Number.isFinite(amount) && amount > 0 && amount <= MAX_LAUNCH_BUDGET_USD;
  return (
    <div className="rounded-lg border border-[var(--line)] p-3">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <div className="font-medium text-[var(--text-primary)]">{row.name}</div>
        {pos.state === "planning" || pos.state === "running" ? (
          <div className="flex gap-1" aria-label={`Sprint ${pos.sprint} of ${pos.of}`}>
            {Array.from({ length: pos.of }, (_, i) => (
              <span
                key={i}
                className={`h-1.5 w-8 rounded-full ${
                  i < row.sprints_approved
                    ? "bg-[var(--accent)]"
                    : i === row.sprints_approved
                      ? "bg-[var(--accent)]/40"
                      : "bg-[var(--line)]"
                }`}
              />
            ))}
          </div>
        ) : null}
      </div>
      <p className="mt-1 text-sm text-[var(--text-primary)]">{launchLine(row)}</p>
      <p className="mt-1 text-xs text-[var(--text-muted)]">
        {row.budget_usd !== null
          ? `Launch budget $${row.budget_usd.toFixed(2)}.`
          : `Launch budget: you have not set one, so the default of $${DEFAULT_LAUNCH_BUDGET_USD.toFixed(2)} applies.`}
      </p>
      {row.held && (
        <p className="mt-2 rounded-md border border-[var(--state-danger)]/40 px-2 py-1.5 text-sm text-[var(--text-primary)]">
          Launch spend is on hold. {row.hold_question ?? "Raise the launch budget, or let it wait."}
        </p>
      )}

      <div className="mt-2 flex flex-wrap items-center gap-2">
        <label className="flex items-center gap-1 text-xs text-[var(--text-muted)]">
          New launch budget (USD)
          <input
            type="number"
            min={1}
            max={MAX_LAUNCH_BUDGET_USD}
            step="1"
            value={usd}
            onChange={(e) => setUsd(e.target.value)}
            className="w-20 rounded-md border border-[var(--line)] bg-transparent px-2 py-1 text-xs text-[var(--text-primary)]"
          />
        </label>
        <button
          type="button"
          disabled={busy || !validAmount}
          className={btn}
          onClick={() => run({ launch_budget_usd: amount })}
        >
          Raise or change budget
        </button>
        {pos.state !== "off" && pos.state !== "over" && (
          <button type="button" disabled={busy} className={btn} onClick={() => run({ launch_mode: "off" })}>
            Turn launch mode off
          </button>
        )}
        {pos.state === "off" && (
          <button type="button" disabled={busy} className={btn} onClick={() => run({ launch_mode: "auto" })}>
            Turn launch mode back on
          </button>
        )}
        {pos.state === "over" && !row.extended && (
          <button type="button" disabled={busy} className={btn} onClick={() => run({ extend: true })}>
            Run one more launch sprint
          </button>
        )}
      </div>
      <p className="mt-1 text-xs text-[var(--text-muted)]">A budget change is recorded and applies from the next sprint.</p>
      {err && <p className="mt-2 text-xs text-[var(--state-danger)]">{err}</p>}
    </div>
  );
}

/** "Launch sprint N of 3" per launch project, with the owner's launch controls. */
export function LaunchProgressCard({ rows }: { rows: LaunchProgressRow[] }) {
  if (rows.length === 0) return null;
  return (
    <section aria-label="Launch progress" className={card}>
      <h2 className={title}>Your launch</h2>
      <p className="mt-0.5 mb-3 text-xs text-[var(--text-muted)]">
        A new project&apos;s first {rows[0] ? launchPosition(rows[0]).of : 3} sprints. Only you can change its budget.
      </p>
      <div className="space-y-3">
        {rows.map((r) => (
          <Progress key={r.project} row={r} />
        ))}
      </div>
    </section>
  );
}

/** Open PRs in the order to review them: wave, then risk, then age. */
export function ReviewQueueCard({ items, nowMs }: { items: QueueItem[]; nowMs: number }) {
  if (items.length === 0) return null;
  const ordered = orderReviewQueue(items);
  const held = heldWaves(items);
  return (
    <section aria-label="Review queue" className={card}>
      <h2 className={title}>Review queue</h2>
      <p className="mt-0.5 mb-3 text-xs text-[var(--text-muted)]">
        Confirmed open implementation PRs only; dossier approvals are separate. Earlier waves first, then higher risk, then oldest. Low and medium risk can merge on their own once you have
        agreed to that.
      </p>
      <ol className="space-y-2">
        {ordered.map((i, idx) => {
          const note = queueNote(i, held);
          return (
            <li key={i.pr_url} className="rounded-lg border border-[var(--line)] p-3 text-sm">
              <div className="flex flex-wrap items-baseline gap-x-2">
                <span className="text-xs text-[var(--text-muted)]">{idx + 1}.</span>
                <a
                  href={i.pr_url}
                  target="_blank"
                  rel="noreferrer"
                  className="font-medium text-[var(--text-primary)] underline-offset-2 hover:underline"
                >
                  {i.pr_number !== null ? `#${i.pr_number}` : "PR"} {i.title ?? ""}
                </a>
                <span className="text-xs text-[var(--text-muted)]">
                  {i.project}
                  {i.wave !== null ? ` · wave ${i.wave}` : ""}
                  {i.risk ? ` · ${i.risk} risk` : ""}
                  {i.opened_at ? ` · opened ${timeAgo(i.opened_at, nowMs)}` : ""}
                </span>
              </div>
              {note && <p className="mt-1 text-xs text-[var(--text-primary)]">{note}</p>}
            </li>
          );
        })}
      </ol>
    </section>
  );
}

function Undo({ text }: { text: string }) {
  if (/^https?:\/\//.test(text)) {
    return (
      <a href={text} target="_blank" rel="noreferrer" className="underline underline-offset-2">
        Undo
      </a>
    );
  }
  return <span>Undo: {text}</span>;
}

function Entry({ r, nowMs }: { r: LedgerRow; nowMs: number }) {
  return (
    <li className="rounded-lg border border-[var(--line)] p-3 text-sm">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <span className="font-medium text-[var(--text-primary)]">
          {r.pr_url ? (
            <a href={r.pr_url} target="_blank" rel="noreferrer" className="underline-offset-2 hover:underline">
              {ledgerLine(r)}
            </a>
          ) : (
            ledgerLine(r)
          )}
        </span>
        <span className="text-xs text-[var(--text-muted)]">
          {r.project}
          {r.risk ? ` · ${r.risk} risk` : ""} · {timeAgo(r.at, nowMs)}
        </span>
      </div>
      {r.error && <p className="mt-1 text-xs text-[var(--state-danger)]">{r.error}</p>}
      {r.gates.length > 0 && (
        <details className="mt-1 text-xs text-[var(--text-muted)]">
          <summary className="cursor-pointer">
            Gates: {r.gates.filter((g) => g.passed).length} of {r.gates.length} passed
          </summary>
          <ul className="mt-1 space-y-0.5">
            {r.gates.map((g) => (
              <li key={g.gate}>
                {g.passed ? "Passed" : g.deferred ? "Deferred" : "Failed"} · {g.gate.replace(/_/g, " ")}
                {g.detail ? `: ${g.detail}` : ""}
              </li>
            ))}
          </ul>
        </details>
      )}
      {r.undo && !r.shadow && (
        <p className="mt-1 text-xs text-[var(--text-muted)]">
          <Undo text={r.undo} />
        </p>
      )}
    </li>
  );
}

/**
 * What the crew did without you, newest first, with the gate results and how to
 * undo it. Shadow-mode entries are listed apart and say nothing was done.
 */
export function DoneWithoutYouCard({ rows, nowMs }: { rows: LedgerRow[]; nowMs: number }) {
  const { done, attempts, shadow } = splitLedger(rows);
  if (done.length === 0 && attempts.length === 0 && shadow.length === 0) return null;
  return (
    <section aria-label="Done without you" className={card}>
      <h2 className={title}>Done without you</h2>
      {done.length === 0 ? (
        <p className="mt-1 text-sm text-[var(--text-muted)]">The crew has not merged or resolved anything on its own.</p>
      ) : (
        <ul className="mt-2 space-y-2">
          {done.map((r) => (
            <Entry key={`${r.at}-${r.pr_url}-${r.action}`} r={r} nowMs={nowMs} />
          ))}
        </ul>
      )}
      {attempts.length > 0 && (
        <details className="mt-3">
          <summary className="cursor-pointer text-xs font-medium uppercase tracking-wider text-[var(--text-muted)]">
            Tried, not done ({attempts.length})
          </summary>
          <p className="mt-1 text-xs text-[var(--text-muted)]">
            The crew tried to merge these. The PR records do not show its merge, so they are not counted as done.
          </p>
          <ul className="mt-2 space-y-2">
            {attempts.map((r) => (
              <Entry key={`${r.at}-${r.pr_url}-${r.action}`} r={r} nowMs={nowMs} />
            ))}
          </ul>
        </details>
      )}
      {shadow.length > 0 && (
        <details className="mt-3">
          <summary className="cursor-pointer text-xs font-medium uppercase tracking-wider text-[var(--text-muted)]">
            Recorded, not done ({shadow.length})
          </summary>
          <p className="mt-1 text-xs text-[var(--text-muted)]">
            The crew is checking its own judgment. These are what it would have done; it did none of them.
          </p>
          <ul className="mt-2 space-y-2">
            {shadow.map((r) => (
              <Entry key={`${r.at}-${r.pr_url}-${r.action}`} r={r} nowMs={nowMs} />
            ))}
          </ul>
        </details>
      )}
    </section>
  );
}
