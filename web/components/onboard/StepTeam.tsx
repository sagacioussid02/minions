"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import type { OnboardingStep } from "@/lib/onboarding";
import type { TeamSettings } from "@/lib/settings";
import type { TenantProjectSummary } from "@/lib/tenant-projects";
import { DEFAULT_PRESET, teamFromPreset } from "@/lib/team";
import { TeamChooser } from "@/components/project/TeamChooser";
import { useOnboardFlow } from "./OnboardFlow";
import { OnboardShell } from "./OnboardShell";

const btnPrimary =
  "rounded-md bg-[var(--accent)] px-5 py-2 text-sm font-semibold text-white shadow-sm transition hover:opacity-90 disabled:opacity-50";

/**
 * Who works on each project (team-presets task 6, onboarding-v2 D1). Lean is
 * preselected; the owner can pick Full and adjust seats. Saved into each
 * project's settings at once, and the crew says hello.
 */
export function StepTeam({
  projects,
  saved = {},
  furthest = "team",
}: {
  projects: TenantProjectSummary[];
  saved?: Record<string, TeamSettings>;
  furthest?: OnboardingStep;
}) {
  const router = useRouter();
  const flow = useOnboardFlow();
  const [teams, setTeams] = useState<Record<string, TeamSettings>>(() =>
    Object.fromEntries(projects.map((p) => [p.project, saved[p.project] ?? teamFromPreset(DEFAULT_PRESET)])),
  );
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function cont() {
    setBusy(true);
    setError(null);
    try {
      const res = await fetch("/api/onboard/team", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({
          flow: flow.kind,
          choices: projects.map((p) => ({ project: p.project, team: teams[p.project] })),
        }),
      });
      if (res.ok) {
        router.push(flow.after("team"));
        router.refresh();
        return;
      }
      const body = (await res.json().catch(() => ({}))) as { message?: string };
      setError(body.message ?? "Could not save. Try again.");
    } catch {
      setError("Could not reach the server. Check your connection and try again.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <OnboardShell step="team" furthest={furthest} title="Who works on your project">
      <p className="mb-4 text-sm leading-relaxed text-[var(--text-muted)]">
        Pick a team for each project. You can change it later from the project page; members who
        leave keep their history.
      </p>
      <div className="mb-6 flex flex-col gap-5">
        {projects.map((p) => (
          <fieldset key={p.project} disabled={busy} className="flex flex-col gap-2">
            {projects.length > 1 && (
              <legend className="mb-1 text-sm font-medium text-[var(--text-primary)]">{p.name}</legend>
            )}
            <TeamChooser
              value={teams[p.project]}
              onChange={(next) => setTeams({ ...teams, [p.project]: next })}
              idPrefix={`team-${p.project}`}
            />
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
