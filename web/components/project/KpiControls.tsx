"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";

/** Set a target for one KPI, or turn it off and on. Saves through /api/kpis. */
export function KpiControls({
  project,
  kpiKey,
  target,
  active,
}: {
  project: string;
  kpiKey: string;
  target: number | null;
  active: boolean;
}) {
  const router = useRouter();
  const [text, setText] = useState(target === null ? "" : String(target));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function save(change: { target?: number | null; active?: boolean }) {
    setBusy(true);
    setError(null);
    try {
      const res = await fetch("/api/kpis", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ project, key: kpiKey, ...change }),
      });
      if (!res.ok) setError(((await res.json().catch(() => null)) as { error?: string } | null)?.error ?? "Could not save");
      else router.refresh();
    } finally {
      setBusy(false);
    }
  }

  const parsed = text.trim() === "" ? null : Number(text);
  const valid = parsed === null || Number.isFinite(parsed);
  return (
    <div className="mt-1 flex flex-wrap items-center gap-2 text-xs">
      <label className="flex items-center gap-1 text-[var(--text-muted)]">
        Target
        <input
          value={text}
          onChange={(e) => setText(e.target.value)}
          inputMode="decimal"
          aria-label={`Target for ${kpiKey}`}
          className="w-20 rounded border border-[var(--line)] bg-transparent px-1 py-0.5 text-[var(--text-primary)]"
        />
      </label>
      <button
        type="button"
        disabled={busy || !valid || parsed === target}
        onClick={() => save({ target: parsed })}
        className="rounded border border-[var(--line)] px-2 py-0.5 text-[var(--text-primary)] disabled:opacity-40"
      >
        Save
      </button>
      <button
        type="button"
        disabled={busy}
        onClick={() => save({ active: !active })}
        className="rounded border border-[var(--line)] px-2 py-0.5 text-[var(--text-muted)] disabled:opacity-40"
      >
        {active ? "Turn off" : "Turn on"}
      </button>
      {error && <span role="alert" className="text-[var(--danger,#c0392b)]">{error}</span>}
    </div>
  );
}
