"use client";

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import WORDS from "@/lib/generated/project-settings-wording.json";
import { hasDate } from "@/lib/settings-input";
import type { IntentForm } from "@/lib/intent";

type Loaded = { project: string; version: number; window: number[]; form: IntentForm };

const field =
  "w-full rounded-md border border-[var(--line)] bg-[var(--bg-surface)] px-2 py-1.5 text-sm text-[var(--text-primary)]";
const label = "mb-1 block text-xs uppercase tracking-wider text-[var(--text-muted)]";

/**
 * The owner's vision, targets and goals for the next 4 sprints
 * (ten-sprint-plan task 2). Opens from the project's link on HQ (loads on
 * open) and from the project page (loaded already). Saves through
 * /api/settings/intent, compare-and-set on the version shown.
 */
export function IntentOverlay({
  project,
  initial,
  trigger = "Goals",
}: {
  project: string;
  initial?: Loaded;
  trigger?: string;
}) {
  const router = useRouter();
  const [open, setOpen] = useState(false);
  const [data, setData] = useState<Loaded | null>(initial ?? null);
  const [form, setForm] = useState<IntentForm | null>(initial?.form ?? null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open]);

  async function show() {
    setOpen(true);
    setError(null);
    if (data) {
      setForm(data.form);
      return;
    }
    try {
      const res = await fetch(`/api/settings/intent?project=${encodeURIComponent(project)}`);
      if (!res.ok) throw new Error(String(res.status));
      const loaded = (await res.json()) as Loaded;
      setData(loaded);
      setForm(loaded.form);
    } catch {
      setError("Could not load the goals. Try again.");
    }
  }

  const dated = form
    ? [form.vision, ...form.targets.split("\n"), ...form.goals].some((t) => t.trim() && hasDate(t))
    : false;

  async function save() {
    if (!data || !form) return;
    setBusy(true);
    setError(null);
    try {
      const res = await fetch("/api/settings/intent", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ project: data.project, version: data.version, form }),
      });
      const body = (await res.json().catch(() => ({}))) as { message?: string; version?: number };
      if (res.ok) {
        setData({ ...data, version: body.version ?? data.version + 1, form });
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
        onClick={show}
        className="text-xs font-medium text-[var(--text-muted)] hover:text-[var(--accent)] hover:underline"
      >
        {trigger}
      </button>
      {open && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label={`Goals for ${data?.project ?? project}`}
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4"
          onClick={(e) => e.target === e.currentTarget && setOpen(false)}
        >
          <div className="max-h-[90vh] w-full max-w-lg overflow-y-auto rounded-xl border border-[var(--line)] bg-[var(--bg-elevated)] p-5 shadow-xl">
            <h2 className="text-sm font-semibold text-[var(--text-primary)]">
              Goals for {data?.project ?? project}
            </h2>
            <p className="mt-1 text-xs text-[var(--text-muted)]">
              All optional. {WORDS.intent.empty} {WORDS.intent.no_dates}
            </p>
            {!form ? (
              <p className="mt-4 text-sm text-[var(--text-muted)]">{error ?? "Loading…"}</p>
            ) : (
              <div className="mt-4 flex flex-col gap-3">
                <div>
                  <label className={label} htmlFor="intent-vision">{WORDS.intent.vision}</label>
                  <textarea
                    id="intent-vision"
                    className={field}
                    rows={3}
                    maxLength={600}
                    value={form.vision}
                    onChange={(e) => setForm({ ...form, vision: e.target.value })}
                  />
                </div>
                <div>
                  <label className={label} htmlFor="intent-targets">
                    {WORDS.intent.targets} (one per line, up to 5)
                  </label>
                  <textarea
                    id="intent-targets"
                    className={field}
                    rows={3}
                    value={form.targets}
                    onChange={(e) => setForm({ ...form, targets: e.target.value })}
                  />
                </div>
                <fieldset>
                  <legend className={label}>{WORDS.intent.sprint_goals}</legend>
                  <div className="flex flex-col gap-2">
                    {data!.window.map((n, i) => (
                      <label key={n} className="flex items-center gap-2 text-sm text-[var(--text-primary)]">
                        <span className="w-16 shrink-0 text-xs text-[var(--text-muted)]">Sprint {n}</span>
                        <input
                          className={field}
                          maxLength={200}
                          value={form.goals[i] ?? ""}
                          onChange={(e) =>
                            setForm({ ...form, goals: form.goals.map((g, j) => (j === i ? e.target.value : g)) })
                          }
                        />
                      </label>
                    ))}
                  </div>
                </fieldset>
                {dated && <p className="text-xs text-[var(--state-danger)]">{WORDS.intent.no_dates}</p>}
                {error && <p className="text-sm text-[var(--state-danger)]">{error}</p>}
                <div className="flex justify-end gap-3">
                  <button
                    type="button"
                    onClick={() => setOpen(false)}
                    className="rounded-md border border-[var(--line)] px-4 py-1.5 text-sm text-[var(--text-primary)]"
                  >
                    Cancel
                  </button>
                  <button
                    type="button"
                    onClick={save}
                    disabled={busy || dated}
                    className="rounded-md bg-[var(--accent)] px-4 py-1.5 text-sm font-semibold text-white disabled:opacity-50"
                  >
                    {busy ? "Saving…" : "Save"}
                  </button>
                </div>
              </div>
            )}
          </div>
        </div>
      )}
    </>
  );
}
