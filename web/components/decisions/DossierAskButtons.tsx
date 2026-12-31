"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";

const btn =
  "rounded-md px-4 py-1.5 text-sm font-semibold transition hover:opacity-90 disabled:opacity-50";

/** Approve or decline a dossier pull request (dossier-at-onboarding task 6). */
export function DossierAskButtons({ id }: { id: string }) {
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function answer(action: "approve" | "decline") {
    setBusy(true);
    setError(null);
    try {
      const res = await fetch(`/api/decisions/${id}/dossier`, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ action }),
      });
      if (res.ok) {
        router.refresh();
        return;
      }
      setError(res.status === 409 ? "Someone already answered this." : "Could not save. Try again.");
    } catch {
      setError("Could not reach the server. Check your connection and try again.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex flex-col gap-2">
      <div className="flex gap-3">
        <button
          type="button"
          disabled={busy}
          onClick={() => answer("approve")}
          className={`${btn} bg-[var(--accent)] text-white`}
        >
          Approve and merge
        </button>
        <button
          type="button"
          disabled={busy}
          onClick={() => answer("decline")}
          className={`${btn} border border-[var(--line)] text-[var(--text-primary)]`}
        >
          Decline
        </button>
      </div>
      {error && <p className="text-sm text-[var(--red)]">{error}</p>}
    </div>
  );
}
