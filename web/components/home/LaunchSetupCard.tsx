"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import {
  MAX_BRIEF,
  SIGNAL_LABEL,
  STAGE_LABEL,
  needsAttention,
  setupNeeds,
  type SetupRow,
} from "@/lib/launch-setup";

async function save(body: Record<string, unknown>): Promise<boolean> {
  const r = await fetch("/api/launch-setup", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
  });
  return r.ok;
}

function Project({ row }: { row: SetupRow }) {
  const router = useRouter();
  const needs = setupNeeds(row);
  const [goal, setGoal] = useState(row.brief.goal);
  const [poc, setPoc] = useState(row.brief.poc_means);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  async function run(body: Record<string, unknown>) {
    setBusy(true);
    setErr(null);
    const ok = await save({ project: row.project, ...body });
    setBusy(false);
    if (ok) router.refresh();
    else setErr("Could not save. Try again.");
  }

  const btn =
    "rounded-md border border-[var(--line)] px-3 py-1.5 text-xs font-medium text-[var(--text-primary)] hover:bg-[var(--bg-hover)] disabled:opacity-50";
  const field =
    "w-full rounded-md border border-[var(--line)] bg-[var(--bg-surface)] px-2 py-1.5 text-sm text-[var(--text-primary)]";

  return (
    <div className="rounded-lg border border-[var(--line)] p-3">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <div className="font-medium text-[var(--text-primary)]">{row.name}</div>
        <div className="text-xs text-[var(--text-muted)]">
          {needs.pending
            ? "The crew has not looked at this repo yet. It does that before the first plan."
            : `${STAGE_LABEL[row.stage ?? "unknown"]}${row.stage_source === "owner" ? " (you chose this)" : ""}`}
        </div>
      </div>

      {row.evidence.length > 0 && (
        <details className="mt-2 text-xs text-[var(--text-muted)]">
          <summary className="cursor-pointer">What the crew found</summary>
          <ul className="mt-1 space-y-0.5">
            {row.evidence.map((e) => (
              <li key={e.signal}>
                {e.met ? "Yes" : "No"}: {SIGNAL_LABEL[e.signal] ?? e.signal}
                {e.detail ? ` (${e.detail})` : ""}
              </li>
            ))}
          </ul>
        </details>
      )}

      {needs.chooseStage && (
        <div className="mt-3">
          <p className="mb-2 text-sm text-[var(--text-primary)]">
            The signs are mixed. Which is closer? Your answer is final.
          </p>
          <div className="flex gap-2">
            <button type="button" disabled={busy} className={btn} onClick={() => run({ stage: "fresh" })}>
              A fresh start
            </button>
            <button type="button" disabled={busy} className={btn} onClick={() => run({ stage: "poc_ready" })}>
              Ready for a POC push
            </button>
          </div>
        </div>
      )}

      {!needs.chooseStage && !needs.pending && row.stage !== null && row.stage_source === "classified" && (
        <div className="mt-3 flex items-center gap-2 text-xs text-[var(--text-muted)]">
          Not right?
          <button
            type="button"
            disabled={busy}
            className={btn}
            onClick={() => run({ stage: row.stage === "fresh" ? "poc_ready" : "fresh" })}
          >
            Mark it as {row.stage === "fresh" ? "ready for a POC push" : "a fresh start"}
          </button>
          {row.sprints_approved > 0 && <span>Applies from the next sprint, not the current one.</span>}
        </div>
      )}

      {row.stage === "fresh" && (
        <div className="mt-3 space-y-2">
          <p className="text-sm text-[var(--text-primary)]">
            {needs.needsBrief
              ? "There is little code to go on, so the crew needs your words before it plans."
              : "Your launch brief. Plan items cite these lines."}
          </p>
          <label className="block text-xs text-[var(--text-muted)]">
            What should this project do?
            <textarea
              className={field}
              rows={2}
              maxLength={MAX_BRIEF}
              value={goal}
              onChange={(e) => setGoal(e.target.value)}
            />
          </label>
          <label className="block text-xs text-[var(--text-muted)]">
            What would you show someone to call it a POC?
            <textarea
              className={field}
              rows={2}
              maxLength={MAX_BRIEF}
              value={poc}
              onChange={(e) => setPoc(e.target.value)}
            />
          </label>
          <button
            type="button"
            disabled={busy || (!goal.trim() && !poc.trim())}
            className={btn}
            onClick={() => run({ goal, poc_means: poc })}
          >
            Save brief
          </button>
        </div>
      )}
      {err && <p className="mt-2 text-xs text-[var(--state-danger)]">{err}</p>}
    </div>
  );
}

/**
 * "Set up your launch" (openspec always-busy-crew): shows what the crew
 * concluded about each new project and asks only for what it cannot know.
 */
export function LaunchSetupCard({ rows }: { rows: SetupRow[] }) {
  const shown = rows.filter(needsAttention);
  if (shown.length === 0) return null;
  return (
    <section aria-label="Launch setup" className="rounded-xl border border-[var(--line)] bg-[var(--bg-surface)] p-4">
      <h2 className="text-base font-semibold tracking-tight text-[var(--text-primary)]">Set up your launch</h2>
      <p className="mt-0.5 mb-3 text-xs text-[var(--text-muted)]">
        The crew checks each new repo once, before its first plan, and shows what it found.
      </p>
      <div className="space-y-3">
        {shown.map((r) => (
          <Project key={r.project} row={r} />
        ))}
      </div>
    </section>
  );
}
