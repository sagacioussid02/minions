"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";

/** Enter-preview action for one tenant row on /admin/tenants: sets the
 *  preview cookie via the control route, then lands on the tenant's HQ. */
export function PreviewButton({ tenantId }: { tenantId: string }) {
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  return (
    <span className="flex items-center gap-2">
      {error && <span className="text-xs text-[var(--state-error,#e5484d)]">{error}</span>}
      <button
        type="button"
        disabled={busy}
        onClick={async () => {
          setBusy(true);
          setError(null);
          try {
            const res = await fetch("/api/admin/preview", {
              method: "POST",
              headers: { "content-type": "application/json" },
              body: JSON.stringify({ tenant_id: tenantId }),
            });
            if (!res.ok) {
              const data = (await res.json().catch(() => null)) as { error?: string } | null;
              setError(data?.error ?? "Could not start the preview.");
              setBusy(false);
              return;
            }
            router.push("/hq");
            router.refresh();
          } catch {
            setError("Could not start the preview.");
            setBusy(false);
          }
        }}
        className="shrink-0 rounded-md border border-[var(--line)] px-2.5 py-1 text-xs font-medium text-[var(--text-primary)] transition hover:border-[var(--accent)]/60 disabled:opacity-50"
      >
        {busy ? "Opening…" : "Preview"}
      </button>
    </span>
  );
}
