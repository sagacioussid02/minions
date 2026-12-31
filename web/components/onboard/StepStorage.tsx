"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import WORDS from "@/lib/generated/project-settings-wording.json";
import type { OnboardingStep } from "@/lib/onboarding";
import type { StorageMode } from "@/lib/settings";
import type { TenantProjectSummary } from "@/lib/tenant-projects";
import { useOnboardFlow } from "./OnboardFlow";
import { OnboardShell } from "./OnboardShell";

const btnPrimary =
  "rounded-md bg-[var(--accent)] px-5 py-2 text-sm font-semibold text-white shadow-sm transition hover:opacity-90 disabled:opacity-50";

/**
 * Where the crew keeps what it writes about each project (onboarding-v2 D4).
 * One choice exists today and is pre-selected; the owner's own S3 location
 * is listed as not available yet, with no date.
 */
export function StepStorage({
  projects,
  saved = {},
  furthest = "storage",
}: {
  projects: TenantProjectSummary[];
  saved?: Record<string, StorageMode>;
  furthest?: OnboardingStep;
}) {
  const router = useRouter();
  const flow = useOnboardFlow();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function cont() {
    setBusy(true);
    setError(null);
    try {
      const res = await fetch("/api/onboard/storage", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({
          flow: flow.kind,
          choices: projects.map((p) => ({ project: p.project, mode: saved[p.project] ?? "minions_default" })),
        }),
      });
      if (res.ok) {
        router.push(flow.after("storage"));
        router.refresh();
        return;
      }
      setError("Could not save. Try again.");
    } catch {
      setError("Could not reach the server. Check your connection and try again.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <OnboardShell step="storage" furthest={furthest} title="Where your project data is kept">
      <p className="mb-4 text-sm leading-relaxed text-[var(--text-muted)]">
        The crew writes about each project: its dossier, plans, run records and memory. Choose where
        that is kept. You can see this choice later in each project&apos;s Settings.
      </p>
      <fieldset className="mb-6 flex flex-col gap-2" disabled={busy}>
        <label className="flex items-start gap-2 rounded-lg border border-[var(--accent)]/60 p-3 text-sm text-[var(--text-primary)]">
          <input type="radio" name="storage" checked readOnly className="mt-1" />
          <span>
            <span className="block font-medium">Minions&apos; database</span>
            <span className="text-[var(--text-muted)]">{WORDS.storage.minions_default}</span>
          </span>
        </label>
        <label className="flex items-start gap-2 rounded-lg border border-[var(--line)] p-3 text-sm text-[var(--text-muted)] opacity-60">
          <input type="radio" name="storage" disabled className="mt-1" />
          <span>{WORDS.storage_s3_unavailable}</span>
        </label>
      </fieldset>
      {projects.length > 1 && (
        <p className="mb-4 text-xs text-[var(--text-muted)]">
          Applies to {projects.map((p) => p.name).join(", ")}.
        </p>
      )}
      {error && <p className="mb-3 text-sm text-[var(--red)]">{error}</p>}
      <button type="button" className={btnPrimary} disabled={busy} onClick={cont}>
        {busy ? "Saving…" : "Continue"}
      </button>
    </OnboardShell>
  );
}
