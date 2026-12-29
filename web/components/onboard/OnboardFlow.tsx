"use client";

import { createContext, useContext } from "react";
import { ENABLED_STEPS, type WizardStep } from "@/lib/onboarding";

/**
 * Which flow the onboarding steps are part of (onboarding-v2 task 5).
 * Onboarding walks every step for every project; adding a project after
 * onboarding walks the per-project steps for that one project, with the
 * same components and the same routes, and leaves onboarding's progress alone.
 */
export type FlowKind = "onboarding" | "add_project";

export const ADD_PROJECT_STEPS: readonly WizardStep[] = ["storage", "team", "permissions", "about"];

export type OnboardFlow = {
  kind: FlowKind;
  steps: readonly WizardStep[];
  /** Where a step's page is. */
  href: (step: WizardStep) => string;
  /** Where to go after a step is saved. */
  after: (step: WizardStep) => string;
};

export function onboardingFlow(): OnboardFlow {
  return {
    kind: "onboarding",
    steps: ENABLED_STEPS,
    href: (s) => `/onboard?view=${s}`,
    after: (s) => (s === "about" ? "/hq?welcome=1" : "/onboard"),
  };
}

export function addProjectFlow(project: string): OnboardFlow {
  const q = encodeURIComponent(project);
  const href = (s: WizardStep) => `/hq/projects/add/setup?project=${q}&step=${s}`;
  return {
    kind: "add_project",
    steps: ADD_PROJECT_STEPS,
    href,
    after: (s) => {
      const i = ADD_PROJECT_STEPS.indexOf(s);
      const next = ADD_PROJECT_STEPS[i + 1];
      return next ? href(next) : `/hq/projects/${q}?added=1`;
    },
  };
}

const Ctx = createContext<OnboardFlow | null>(null);

export function useOnboardFlow(): OnboardFlow {
  return useContext(Ctx) ?? onboardingFlow();
}

/** Server pages pass the project; the flow's functions are built here. */
export function AddProjectFlowProvider({
  project,
  children,
}: {
  project: string;
  children: React.ReactNode;
}) {
  return <Ctx.Provider value={addProjectFlow(project)}>{children}</Ctx.Provider>;
}
