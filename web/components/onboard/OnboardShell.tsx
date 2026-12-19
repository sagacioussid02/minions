"use client";

import Link from "next/link";
import { useOnboardFlow } from "./OnboardFlow";
import { STEP_RANK, type OnboardingStep, type WizardStep } from "@/lib/onboarding";

export const STEP_LABEL: Record<WizardStep, string> = {
  repos: "Repositories",
  projects: "Projects",
  storage: "Storage",
  team: "Team",
  permissions: "Permissions",
  about: "About",
};

/**
 * Shared card + step bar for the onboarding steps (onboarding-v2 D1). Steps
 * already reached are links: opening one shows its saved answers and never
 * moves the owner's progress back.
 */
export function OnboardShell({
  step,
  furthest = step,
  title,
  children,
}: {
  step: WizardStep;
  furthest?: OnboardingStep;
  title: string;
  children: React.ReactNode;
}) {
  const flow = useOnboardFlow();
  const steps = flow.steps;
  const index = Math.max(0, steps.indexOf(step));
  // Adding a project: every earlier step of this short flow is reachable.
  const reachedAll = flow.kind === "add_project";
  return (
    <div className="flex min-h-screen items-center justify-center bg-[var(--bg-canvas)] p-6">
      <div className="w-full max-w-xl rounded-xl border border-[var(--line)] bg-[var(--bg-elevated)] p-8">
        <nav aria-label="Onboarding steps" className="mb-6 flex items-start gap-2">
          {steps.map((s, i) => {
            const reached = reachedAll ? i <= index : STEP_RANK[s] <= STEP_RANK[furthest];
            const bar = (
              <>
                <div
                  className={`h-1.5 rounded-full ${i <= index ? "bg-[var(--accent)]" : "bg-[var(--line)]"}`}
                />
                <div
                  className={`mt-1 text-[10px] uppercase tracking-wider ${
                    s === step ? "text-[var(--text-primary)]" : "text-[var(--text-muted)]"
                  }`}
                >
                  {STEP_LABEL[s]}
                </div>
              </>
            );
            return reached && s !== step ? (
              <Link key={s} href={flow.href(s)} className="flex-1 hover:opacity-80">
                {bar}
              </Link>
            ) : (
              <div key={s} className="flex-1" aria-current={s === step ? "step" : undefined}>
                {bar}
              </div>
            );
          })}
        </nav>
        <div className="mb-1 font-mono text-xs uppercase tracking-wider text-[var(--text-muted)]">
          {flow.kind === "add_project" ? "New project · " : ""}Step {index + 1} of {steps.length}
        </div>
        <h1 className="mb-4 text-2xl font-semibold tracking-tight text-[var(--text-primary)]">
          {title}
        </h1>
        {children}
      </div>
    </div>
  );
}
