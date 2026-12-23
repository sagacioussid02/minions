"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import { DEFAULT_TIME_BOX_HOURS, OUTCOME_MAX, TIME_BOXES_HOURS } from "@/lib/war-room";

const BOX_LABEL: Record<number, string> = { 24: "24 hours", 48: "48 hours", 72: "72 hours", 168: "1 week" };

/**
 * Declare a war room (#178): one outcome, one project, one time box. Shown on
 * the Crew page while no war room is live.
 */
export function DeclareWarRoomForm({ projects }: { projects: string[] }) {
  const router = useRouter();
  const [open, setOpen] = useState(false);
  const [project, setProject] = useState(projects[0] ?? "");
  const [outcome, setOutcome] = useState("");
  const [hours, setHours] = useState<number>(DEFAULT_TIME_BOX_HOURS);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  if (projects.length === 0) return null;

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const r = await fetch("/api/war-room", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ project, outcome, hours }),
      });
      if (!r.ok) {
        const data = (await r.json().catch(() => ({}))) as { error?: string };
        setError(data.error ?? `Could not declare it (${r.status})`);
        return;
      }
      setOpen(false);
      setOutcome("");
      router.refresh();
    } catch {
      setError("Could not reach the server");
    } finally {
      setBusy(false);
    }
  }

  return (
    <section aria-label="War room" className="rounded-lg border border-[var(--line)] p-4">
      <div className="flex items-center justify-between gap-3">
        <div>
          <h2 className="text-sm font-semibold text-[var(--text-primary)]">War room</h2>
          <p className="text-xs text-[var(--text-muted)]">
            Point the whole crew at one outcome on one project for a fixed time.
          </p>
        </div>
        {!open && (
          <button
            type="button"
            onClick={() => setOpen(true)}
            className="rounded-md border border-[var(--line)] px-2.5 py-1 text-xs font-medium text-[var(--text-primary)] hover:bg-[var(--bg-surface)]"
          >
            Declare a war room
          </button>
        )}
      </div>
      {open && (
        <form onSubmit={submit} className="mt-3 flex flex-col gap-3">
          <label className="flex flex-col gap-1 text-xs text-[var(--text-muted)]">
            Outcome
            <input
              required
              maxLength={OUTCOME_MAX}
              value={outcome}
              onChange={(e) => setOutcome(e.target.value)}
              placeholder="Checkout works on mobile Safari"
              className="rounded-md border border-[var(--line)] bg-transparent px-2 py-1.5 text-sm text-[var(--text-primary)]"
            />
          </label>
          <div className="flex flex-wrap gap-3">
            <label className="flex flex-col gap-1 text-xs text-[var(--text-muted)]">
              Project
              <select
                value={project}
                onChange={(e) => setProject(e.target.value)}
                className="rounded-md border border-[var(--line)] bg-transparent px-2 py-1.5 text-sm text-[var(--text-primary)]"
              >
                {projects.map((p) => (
                  <option key={p} value={p}>
                    {p}
                  </option>
                ))}
              </select>
            </label>
            <label className="flex flex-col gap-1 text-xs text-[var(--text-muted)]">
              Time box
              <select
                value={hours}
                onChange={(e) => setHours(Number(e.target.value))}
                className="rounded-md border border-[var(--line)] bg-transparent px-2 py-1.5 text-sm text-[var(--text-primary)]"
              >
                {TIME_BOXES_HOURS.map((h) => (
                  <option key={h} value={h}>
                    {BOX_LABEL[h] ?? `${h} hours`}
                  </option>
                ))}
              </select>
            </label>
          </div>
          {error && <p className="text-xs text-[var(--danger,#ef4444)]">{error}</p>}
          <div className="flex gap-2">
            <button
              type="submit"
              disabled={busy || !outcome.trim()}
              className="rounded-md bg-[var(--accent)] px-3 py-1.5 text-xs font-medium text-white disabled:opacity-50"
            >
              {busy ? "Declaring…" : "Declare"}
            </button>
            <button
              type="button"
              onClick={() => setOpen(false)}
              className="rounded-md px-3 py-1.5 text-xs text-[var(--text-muted)]"
            >
              Cancel
            </button>
          </div>
        </form>
      )}
    </section>
  );
}
