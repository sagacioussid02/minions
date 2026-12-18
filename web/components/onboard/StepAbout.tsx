"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { useOnboardFlow } from "./OnboardFlow";
import { OnboardShell } from "./OnboardShell";
import type { TenantProjectSummary } from "@/lib/tenant-projects";
import type { OnboardingStep } from "@/lib/onboarding";

type Answers = {
  project: string;
  purpose: string;
  primaryUsers: string;
  topFeatures: string;
  nonGoals: string;
};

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
      ...(saved.find((s) => s.project === p.project) ?? {}),
    })),
  );
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  function update(i: number, patch: Partial<Answers>) {
    setAnswers((a) => a.map((x, j) => (j === i ? { ...x, ...patch } : x)));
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
        router.push(flow.after("about"));
        router.refresh();
        return;
      }
      setError("Could not save — try again.");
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
            </div>
          </div>
        ))}
      </div>
      {error && <p className="mb-3 text-sm text-[var(--state-danger)]">{error}</p>}
      <div className="flex justify-end">
        <button
          type="button"
          onClick={finish}
          disabled={busy}
          className="rounded-md bg-[var(--accent)] px-5 py-2 text-sm font-semibold text-white shadow-sm transition hover:opacity-90 disabled:opacity-50"
        >
          {busy ? "Finishing…" : "Finish"}
        </button>
      </div>
    </OnboardShell>
  );
}
