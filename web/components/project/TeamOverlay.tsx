"use client";

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import type { TeamSettings } from "@/lib/settings";
import { DEFAULT_PRESET, teamFromPreset } from "@/lib/team";
import { TeamChooser } from "./TeamChooser";

/**
 * Change the project's team (team-presets D7). Saves through /api/settings,
 * compare-and-set on the version the page showed.
 */
export function TeamOverlay({
  project,
  version,
  team,
  trigger,
}: {
  project: string;
  version: number;
  team: TeamSettings | null;
  trigger: string;
}) {
  const router = useRouter();
  const [open, setOpen] = useState(false);
  const [value, setValue] = useState<TeamSettings>(team ?? teamFromPreset(DEFAULT_PRESET));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open]);

  async function save() {
    setBusy(true);
    setError(null);
    try {
      const res = await fetch("/api/settings", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ project, version, change: { kind: "team", ...value } }),
      });
      const body = (await res.json().catch(() => ({}))) as { message?: string };
      if (res.ok) {
        setOpen(false);
        router.refresh();
        return;
      }
      setError(body.message ?? "Could not save. Try again.");
    } catch {
      setError("Could not reach the server. Check your connection and try again.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <button
        type="button"
        onClick={() => {
          setValue(team ?? teamFromPreset(DEFAULT_PRESET));
          setError(null);
          setOpen(true);
        }}
        className="text-xs font-medium text-[var(--text-muted)] hover:text-[var(--accent)] hover:underline"
      >
        {trigger}
      </button>
      {open && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label={`Team for ${project}`}
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4"
          onClick={(e) => e.target === e.currentTarget && setOpen(false)}
        >
          <div className="max-h-[90vh] w-full max-w-lg overflow-y-auto rounded-xl border border-[var(--line)] bg-[var(--bg-elevated)] p-5 shadow-xl">
            <h2 className="text-sm font-semibold text-[var(--text-primary)]">Team for {project}</h2>
            <p className="mt-1 text-xs text-[var(--text-muted)]">
              Members who leave keep their history and are listed as former crew.
            </p>
            <div className="mt-4">
              <TeamChooser value={value} onChange={setValue} idPrefix="team-overlay" />
            </div>
            {error && <p className="mt-3 text-sm text-[var(--danger,#f87171)]">{error}</p>}
            <div className="mt-4 flex justify-end gap-2">
              <button
                type="button"
                onClick={() => setOpen(false)}
                className="rounded-md px-3 py-1.5 text-sm text-[var(--text-muted)] hover:text-[var(--text-primary)]"
              >
                Cancel
              </button>
              <button
                type="button"
                disabled={busy}
                onClick={save}
                className="rounded-md bg-[var(--accent)] px-3 py-1.5 text-sm font-medium text-white disabled:opacity-50"
              >
                {busy ? "Saving…" : "Save team"}
              </button>
            </div>
          </div>
        </div>
      )}
    </>
  );
}
