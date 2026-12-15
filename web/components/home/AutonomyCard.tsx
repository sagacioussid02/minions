"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import {
  CONSENT_DAYS,
  CONSENT_LINE,
  CONSENT_SCOPE,
  consentState,
  testPending,
  type AutonomyAction,
  type AutonomyRow,
} from "@/lib/autonomy";

const btn =
  "rounded-md border border-[var(--line)] px-3 py-1.5 text-xs font-medium text-[var(--text-primary)] hover:bg-[var(--bg-hover)] disabled:opacity-50";

function day(iso: string | null): string {
  if (!iso) return "";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? "" : d.toISOString().slice(0, 10);
}

function Project({ row, nowMs }: { row: AutonomyRow; nowMs: number }) {
  const router = useRouter();
  const state = consentState(row, nowMs);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  async function run(action: AutonomyAction) {
    setBusy(true);
    setErr(null);
    const r = await fetch("/api/autonomy", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ project: row.project, action }),
    });
    setBusy(false);
    if (r.ok) router.refresh();
    else setErr("Could not save. Try again.");
  }

  const proven = row.notifier_verified_at !== null;
  const asked = testPending(row);
  return (
    <div className="rounded-lg border border-[var(--line)] p-3">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <div className="font-medium text-[var(--text-primary)]">{row.name}</div>
        <div className="text-xs text-[var(--text-muted)]">
          {state === "active" ? `Consent until ${day(row.expires_at)}` : ""}
        </div>
      </div>
      {row.frozen_at ? (
        <p className="mt-1 text-sm text-[var(--state-danger)]">
          Frozen{row.frozen_reason ? `: ${row.frozen_reason}` : ""}. The crew still reviews and reports, and
          will not merge or resolve conflicts until you lift this. A draft revert is open on GitHub when it could
          be made.
        </p>
      ) : (
        <p className="mt-1 text-sm text-[var(--text-primary)]">{CONSENT_LINE[state]}</p>
      )}

      <div className="mt-2 flex flex-wrap items-center gap-2">
        {row.frozen_at && (
          <button type="button" disabled={busy} className={btn} onClick={() => run("lift_freeze")}>
            Lift the freeze
          </button>
        )}
        {(state === "none" || state === "expired") && (
          <button type="button" disabled={busy} className={btn} onClick={() => run("grant")}>
            {state === "expired" ? "Renew" : "Let the crew merge"} ({CONSENT_SCOPE}, {CONSENT_DAYS} days)
          </button>
        )}
        {state === "active" && (
          <button type="button" disabled={busy} className={btn} onClick={() => run("pause")}>
            Pause
          </button>
        )}
        {state === "paused" && (
          <button type="button" disabled={busy} className={btn} onClick={() => run("resume")}>
            Resume
          </button>
        )}
        {state !== "none" && (
          <button type="button" disabled={busy} className={btn} onClick={() => run("withdraw")}>
            Withdraw consent
          </button>
        )}
      </div>

      <div className="mt-2 text-xs text-[var(--text-muted)]">
        {proven
          ? `Test notification delivered ${day(row.notifier_verified_at)}.`
          : asked
            ? "Test notification requested. The crew sends it on its next review pass."
            : "No test notification has been delivered. The crew will not merge on its own until one is."}
        {!asked && (
          <button type="button" disabled={busy} className={`${btn} ml-2`} onClick={() => run("test_notifier")}>
            {proven ? "Send another test" : "Send me a test"}
          </button>
        )}
      </div>
      {err && <p className="mt-2 text-xs text-[var(--state-danger)]">{err}</p>}
    </div>
  );
}

/**
 * Autonomy consent (openspec always-busy-crew, task 8). Its own control, off by
 * default, separate from approving a sprint. It shows what you have agreed to;
 * it cannot show whether the crew has been switched to act, because that is
 * the operator's setting. Until it is, the crew records what it would have done.
 */
export function AutonomyCard({ rows, nowMs }: { rows: AutonomyRow[]; nowMs: number }) {
  if (rows.length === 0) return null;
  return (
    <section aria-label="Autonomy" className="rounded-xl border border-[var(--line)] bg-[var(--bg-surface)] p-4">
      <h2 className="text-base font-semibold tracking-tight text-[var(--text-primary)]">
        Let the crew merge on its own
      </h2>
      <p className="mt-0.5 mb-3 text-xs text-[var(--text-muted)]">
        Off unless you turn it on. Approving a sprint never turns it on. You are told about every merge.
      </p>
      <div className="space-y-3">
        {rows.map((r) => (
          <Project key={r.project} row={r} nowMs={nowMs} />
        ))}
      </div>
    </section>
  );
}
