"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import WORDS from "@/lib/generated/project-settings-wording.json";
import type { OnboardingStep } from "@/lib/onboarding";
import { MERGE_CHOICES, SPRINT_PLAN_CHOICES } from "@/lib/settings-input";
import type { TenantProjectSummary } from "@/lib/tenant-projects";
import { useOnboardFlow } from "./OnboardFlow";
import { OnboardShell } from "./OnboardShell";

const btnPrimary =
  "rounded-md bg-[var(--accent)] px-5 py-2 text-sm font-semibold text-white shadow-sm transition hover:opacity-90 disabled:opacity-50";
const labelCls = "mb-1 block text-xs uppercase tracking-wider text-[var(--text-muted)]";

type Merge = (typeof MERGE_CHOICES)[number];
type Plans = (typeof SPRINT_PLAN_CHOICES)[number];
export type PermissionAnswers = { merge: Merge; sprint_plans: Plans };

/**
 * What the crew may do without the owner, per project (onboarding-v2 D3,
 * brief R10). The same choices and words as the Settings section; "Never
 * merge without me" is pre-selected.
 */
export function StepPermissions({
  projects,
  saved = {},
  furthest = "permissions",
}: {
  projects: TenantProjectSummary[];
  saved?: Record<string, Partial<PermissionAnswers>>;
  furthest?: OnboardingStep;
}) {
  const router = useRouter();
  const flow = useOnboardFlow();
  const [choices, setChoices] = useState<Record<string, PermissionAnswers>>(() =>
    Object.fromEntries(
      projects.map((p) => [
        p.project,
        { merge: "owner_only", sprint_plans: "owner_approves", ...(saved[p.project] ?? {}) },
      ]),
    ),
  );
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  function set(project: string, patch: Partial<PermissionAnswers>) {
    setChoices((c) => ({ ...c, [project]: { ...c[project], ...patch } }));
  }

  async function cont() {
    setBusy(true);
    setError(null);
    try {
      const res = await fetch("/api/onboard/permissions", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({
          flow: flow.kind,
          choices: projects.map((p) => ({ project: p.project, ...choices[p.project] })),
        }),
      });
      if (res.ok) {
        router.push(flow.after("permissions"));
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
    <OnboardShell step="permissions" furthest={furthest} title="What the crew may do without you">
      <p className="mb-4 text-sm leading-relaxed text-[var(--text-muted)]">
        You can change these any time in each project&apos;s Settings. {WORDS.merge_high_risk}
      </p>
      <div className="mb-6 space-y-5">
        {projects.map((p) => (
          <fieldset key={p.project} disabled={busy} className="rounded-lg border border-[var(--line)] p-4">
            <legend className="px-1 font-mono text-xs text-[var(--accent)]">{p.name}</legend>
            <span className={labelCls}>Merges</span>
            <div className="mb-3 flex flex-col gap-1">
              {MERGE_CHOICES.map((m) => (
                <label key={m} className="flex items-start gap-2 text-sm text-[var(--text-primary)]">
                  <input
                    type="radio"
                    name={`merge-${p.project}`}
                    checked={choices[p.project]?.merge === m}
                    onChange={() => set(p.project, { merge: m })}
                    className="mt-1"
                  />
                  {WORDS.merge[m]}
                </label>
              ))}
              {choices[p.project]?.merge !== "owner_only" && (
                <p className="text-xs text-[var(--text-muted)]">
                  Choosing this gives the crew your consent for {WORDS.consent_days} days. You can pause or
                  renew it in Settings.
                </p>
              )}
            </div>
            <span className={labelCls}>Sprint plans</span>
            <div className="flex flex-col gap-1">
              {SPRINT_PLAN_CHOICES.map((s) => (
                <label key={s} className="flex items-start gap-2 text-sm text-[var(--text-primary)]">
                  <input
                    type="radio"
                    name={`plans-${p.project}`}
                    checked={choices[p.project]?.sprint_plans === s}
                    onChange={() => set(p.project, { sprint_plans: s })}
                    className="mt-1"
                  />
                  {WORDS.sprint_plans[s]}
                </label>
              ))}
            </div>
          </fieldset>
        ))}
      </div>
      {error && <p className="mb-3 text-sm text-[var(--red)]">{error}</p>}
      <button type="button" className={btnPrimary} disabled={busy} onClick={cont}>
        {busy ? "Saving…" : "Continue"}
      </button>
    </OnboardShell>
  );
}
