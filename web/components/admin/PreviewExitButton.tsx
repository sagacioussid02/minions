"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";

/** Exit for the "View as tenant" banner: clears the preview cookie via the
 *  control route, then returns to the operator's own HQ. */
export function PreviewExitButton() {
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  return (
    <button
      type="button"
      disabled={busy}
      onClick={async () => {
        setBusy(true);
        try {
          await fetch("/api/admin/preview", { method: "DELETE" });
        } finally {
          router.push("/hq");
          router.refresh();
        }
      }}
      className="shrink-0 rounded-md border border-[var(--state-warn)]/60 px-2.5 py-1 text-xs font-semibold text-[var(--text-primary)] transition hover:bg-[var(--state-warn)]/15 disabled:opacity-50"
    >
      {busy ? "Exiting…" : "Exit preview"}
    </button>
  );
}
