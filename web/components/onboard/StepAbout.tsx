"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { useOnboardFlow } from "./OnboardFlow";
import { OnboardShell } from "./OnboardShell";
import type { TenantProjectSummary } from "@/lib/tenant-projects";
import type { OnboardingStep } from "@/lib/onboarding";
import WORDS from "@/lib/generated/project-settings-wording.json";
import { hasDate } from "@/lib/settings-input";
import { goalsWindow } from "@/lib/settings";

type Answers = {
  project: string;
  purpose: string;
  primaryUsers: string;
  topFeatures: string;
  nonGoals: string;
  // ten-sprint-plan task 2: the same fields as the goals overlay.
  vision: string;
  targets: string;
  goals: string[];
};

// A new project's first sprints (0 to 3); the server maps them to the project's next 4.
const SPRINTS = goalsWindow(null);

const input =
  "w-full rounded-md border border-[var(--line)] bg-[var(--bg-surface)] px-2 py-1.5 text-sm text-[var(--text-primary)]";
const labelCls = "mb-1 block text-xs uppercase tracking-wider text-[var(--text-muted)]";

export type AboutAnswers = Answers;

export function StepAbout({
  projects,
  isSandbox,
  saved = [],
  furthest = "about",
}: {
  projects: TenantProjectSummary[];
  isSandbox: boolean;
  // onboarding-v2 D2: answers saved on an earlier visit, filled back in.
  saved?: Partial<Answers>[];
  furthest?: OnboardingStep;
}) {
  const router = useRouter();
  const flow = useOnboardFlow();
  const [answers, setAnswers] = useState<Answers[]>(
    projects.map((p) => ({
      project: p.project,
      purpose: p.description ?? "",
      primaryUsers: "",
      topFeatures: "",
      nonGoals: "",
      vision: "",
      targets: "",
      goals: ["", "", "", ""],
      ...(saved.find((s) => s.project === p.project) ?? {}),
    })),
  );
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [completionWarning, setCompletionWarning] = useState<string | null>(null);
  function update(i: number, patch: Partial<Answers>) {
    setAnswers((a) => a.map((x, j) => (j === i ? { ...x, ...patch } : x)));
  }

  const dated = answers.some((a) =>
    [a.vision, ...a.targets.split("\n"), ...a.goals].some((t) => (t ?? "").trim() && hasDate(t)),
  );

  function goToProject() {
    router.push(flow.after("about"));
    router.refresh();
  }
  async function finish() {
    setBusy(true);
    setError(null);
    try {
      const res = await fetch("/api/onboard/complete", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ answers, flow: flow.kind }),
      });
      if (res.ok) {
        const body = (await res.json().catch(() => ({}))) as {
          setup_status_not_saved?: string[];
          goals_not_saved?: string[];
          warning?: string;
        };
        if (body.setup_status_not_saved?.length) {
          const details = [`Setup status could not be saved for: ${body.setup_status_not_saved.join(", ")}.`];
          if (body.goals_not_saved?.length) details.push(`Goals were not saved for: ${body.goals_not_saved.join(", ")}. Copy your goals before continuing, then save them in the project’s Your goals editor.`);
          if (body.warning) details.push(body.warning);
          setCompletionWarning(details.join(" "));
        } else {
          goToProject();
        }
        return;
      }
      const body = (await res.json().catch(() => ({}))) as { message?: string };
      setError(body.message ?? "Could not save — try again.");
    } catch {
      setError("Could not reach the server — check your connection and try again.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <OnboardShell step="about" furthest={furthest} title="Tell the agents about each project">
      <p className="mb-2 text-sm leading-relaxed text-[var(--text-muted)]">
        Optional: a few questions per project, in your own words. When you
        finish, the crew reads each repo and writes up what it finds, then plans
        your first sprint.
      </p>
      {isSandbox && (
        <p className="mb-6 text-xs text-[var(--text-muted)]">
          You&apos;re on the free sandbox — one project, a small one-time
          budget, real planning and a real draft PR. Want more projects or a
          bigger budget? Watch the repo for the hosted version.
        </p>
      )}
      <div className="mb-6 space-y-5">
        {answers.map((a, i) => (
          <div key={a.project} className="rounded-lg border border-[var(--line)] p-4">
            <div className="mb-3 font-mono text-xs text-[var(--accent)]">
              {projects[i]?.name ?? a.project}
            </div>
            <div className="space-y-3">
              <div>
                <label className={labelCls}>Purpose — what is this project for?</label>
                <input
                  className={input}
                  value={a.purpose}
                  onChange={(e) => update(i, { purpose: e.target.value })}
                />
              </div>
              <div>
                <label className={labelCls}>Primary users</label>
                <input
                  className={input}
                  value={a.primaryUsers}
                  placeholder="Who uses this day to day"
                  onChange={(e) => update(i, { primaryUsers: e.target.value })}
                />
              </div>
              <div>
                <label className={labelCls}>Top features for this month</label>
                <input
                  className={input}
                  value={a.topFeatures}
                  placeholder="Comma-separated"
                  onChange={(e) => update(i, { topFeatures: e.target.value })}
                />
              </div>
              <div>
                <label className={labelCls}>Non-goals (what to explicitly avoid)</label>
                <input
                  className={input}
                  value={a.nonGoals}
                  onChange={(e) => update(i, { nonGoals: e.target.value })}
                />
              </div>
              <div>
                <label className={labelCls}>{WORDS.intent.vision}</label>
                <textarea
                  className={input}
                  rows={2}
                  maxLength={600}
                  value={a.vision}
                  onChange={(e) => update(i, { vision: e.target.value })}
                />
              </div>
              <div>
                <label className={labelCls}>{WORDS.intent.targets} (one per line, up to 5)</label>
                <textarea
                  className={input}
                  rows={2}
                  value={a.targets}
                  onChange={(e) => update(i, { targets: e.target.value })}
                />
              </div>
              <fieldset>
                <legend className={labelCls}>{WORDS.intent.sprint_goals}</legend>
                <div className="space-y-2">
                  {SPRINTS.map((n, k) => (
                    <label key={n} className="flex items-center gap-2">
                      <span className="w-16 shrink-0 text-xs text-[var(--text-muted)]">Sprint {n}</span>
                      <input
                        className={input}
                        maxLength={200}
                        value={a.goals[k] ?? ""}
                        onChange={(e) =>
                          update(i, { goals: SPRINTS.map((_, j) => (j === k ? e.target.value : a.goals[j] ?? "")) })
                        }
                      />
                    </label>
                  ))}
                </div>
                <p className="mt-1 text-xs text-[var(--text-muted)]">
                  {WORDS.intent.empty} {WORDS.intent.no_dates}
                </p>
              </fieldset>
            </div>
          </div>
        ))}
      </div>
      {dated && <p className="mb-3 text-sm text-[var(--state-danger)]">{WORDS.intent.no_dates}</p>}
      {error && <p className="mb-3 text-sm text-[var(--state-danger)]">{error}</p>}
      {completionWarning && <p role="status" className="mb-3 text-sm">{completionWarning}</p>}
      <div className="flex justify-end">
        <button
          type="button"
          onClick={completionWarning ? goToProject : finish}
          disabled={busy || (dated && !completionWarning)}
          className="rounded-md bg-[var(--accent)] px-5 py-2 text-sm font-semibold text-white shadow-sm transition hover:opacity-90 disabled:opacity-50"
        >
          {busy ? "Finishing…" : completionWarning ? "Continue to HQ" : "Finish"}
        </button>
      </div>
    </OnboardShell>
  );
}
