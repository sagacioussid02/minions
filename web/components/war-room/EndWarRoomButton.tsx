"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";

/** Ends the live war room after a confirm, then refreshes the page. */
export function EndWarRoomButton() {
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function end() {
    if (!window.confirm("End the war room? The crew goes back to its normal sprint.")) return;
    setBusy(true);
    setError(null);
    try {
      const r = await fetch("/api/war-room/end", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ reason: "ended by owner" }),
      });
      if (!r.ok) {
        const data = (await r.json().catch(() => ({}))) as { error?: string };
        setError(data.error ?? `Could not end it (${r.status})`);
        return;
      }
      router.refresh();
    } catch {
      setError("Could not reach the server");
    } finally {
      setBusy(false);
    }
  }

  return (
    <span className="flex items-center gap-2">
      {error && <span className="text-xs text-[var(--danger,#ef4444)]">{error}</span>}
      <button
        type="button"
        onClick={end}
        disabled={busy}
        className="rounded-md border border-[var(--line)] px-2.5 py-1 text-xs font-medium text-[var(--text-primary)] hover:bg-[var(--bg-surface)] disabled:opacity-50"
      >
        {busy ? "Ending…" : "End war room"}
      </button>
    </span>
  );
}
