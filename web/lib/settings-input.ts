/**
 * What the Settings section may send, and how a change becomes new settings
 * (project-settings D5). Every value is checked against the same choices as
 * src/minions/settings/model.py; scripts/settings-section-test.cjs fails if
 * these drift from lib/generated/project-settings.schema.json.
 */

import { z } from "zod";
import {
  applyConsent,
  PLANNING_CADENCE_MAX_HOURS,
  PLANNING_CADENCE_MIN_HOURS,
  type ProjectSettings,
} from "./settings";

export const MERGE_CHOICES = ["owner_only", "crew_low", "crew_low_medium"] as const;
export const SPRINT_PLAN_CHOICES = ["owner_approves", "within_policy"] as const;
export const RISKS = ["low", "medium", "high"] as const;

const issueClass = z.string().trim().min(1).max(40).regex(/^[a-z][a-z0-9_]*$/);

/**
 * A date or a calendar promise: the same pattern as `_DATE` in
 * src/minions/direction/model.py (settings-section-test pins the cases).
 * Sprints are numbers; no intent field holds a date.
 */
const DATE_RE = new RegExp(
  [
    String.raw`\b\d{4}-\d{2}-\d{2}\b`,
    String.raw`\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?\s+\d{1,2}\b`,
    String.raw`\b\d{1,2}\s+(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\b`,
    String.raw`\bq[1-4]\s*'?\d{2,4}\b`,
    String.raw`\bby\s+(?:january|february|march|april|may|june|july|august|september|october|november|december|next\s+(?:week|month|quarter|year))\b`,
    String.raw`\bin\s+\d+\s+(?:days?|weeks?|months?)\b`,
  ].join("|"),
  "i",
);

export function hasDate(text: string): boolean {
  return DATE_RE.test(text);
}

const noDate = (s: z.ZodString) => s.refine((v) => !hasDate(v), { message: "Name sprints, not dates." });

export const IntentChange = z
  .object({
    kind: z.literal("intent"),
    vision: noDate(z.string().trim().max(600)),
    targets: z.array(noDate(z.string().trim().min(1).max(200))).max(5),
    sprint_goals: z
      .array(z.object({ sprint: z.number().int().min(0), text: noDate(z.string().trim().min(1).max(200)) }).strict())
      .max(4)
      .refine((gs) => new Set(gs.map((g) => g.sprint)).size === gs.length, { message: "One goal per sprint." }),
  })
  .strict();
export type IntentChange = z.infer<typeof IntentChange>;

/** Goals for sprints outside the window the owner may set (already planned, or too far ahead). */
export function goalsOutsideWindow(change: IntentChange, window: number[]): number[] {
  return change.sprint_goals.map((g) => g.sprint).filter((n) => !window.includes(n));
}

/** team-presets D1: the preset and the seats it resolved to, as the overlay sends them. */
export const TeamChange = z
  .object({
    kind: z.literal("team"),
    preset: z.enum(["lean", "full"]),
    engineers: z.number().int().min(1).max(5),
    manager: z.boolean(),
    security: z.boolean(),
    ui_healthchecker: z.boolean(),
  })
  .strict();
export type TeamChange = z.infer<typeof TeamChange>;

/** delivery-floor D9: the sprint window's length, in hours (24–720). */
export const CadenceChange = z
  .object({
    kind: z.literal("planning_cadence"),
    planning_cadence_hours: z.number().int().min(PLANNING_CADENCE_MIN_HOURS).max(PLANNING_CADENCE_MAX_HOURS),
  })
  .strict();
export type CadenceChange = z.infer<typeof CadenceChange>;

export const SettingsChange = z.discriminatedUnion("kind", [
  z.object({ kind: z.literal("merge"), merge: z.enum(MERGE_CHOICES) }),
  z.object({ kind: z.literal("sprint_plans"), sprint_plans: z.enum(SPRINT_PLAN_CHOICES) }),
  z.object({ kind: z.literal("consent"), action: z.enum(["renew", "pause", "resume"]) }),
  z.object({
    kind: z.literal("issues"),
    auto_approve: z.array(z.object({ cls: issueClass, max_risk: z.enum(RISKS) }).strict()).max(20),
    never_auto_approve: z.array(z.object({ cls: issueClass }).strict()).max(20),
  }),
  IntentChange,
  TeamChange,
  CadenceChange,
]);
export type SettingsChange = z.infer<typeof SettingsChange>;

export const SettingsRequest = z
  .object({
    project: z.string().trim().min(1).max(200),
    version: z.number().int().min(0),
    change: SettingsChange,
  })
  .strict();
export type SettingsRequest = z.infer<typeof SettingsRequest>;

export function parseSettingsRequest(raw: unknown): SettingsRequest | null {
  const r = SettingsRequest.safeParse(raw);
  return r.success ? r.data : null;
}

/**
 * The settings after one change. Choosing a crew merge option is the consent
 * (D4): it starts a fresh 30 days unless consent is already active. Choosing
 * "I merge every pull request" withdraws it.
 */
export function applyChange(s: ProjectSettings, change: SettingsChange, nowMs: number): ProjectSettings {
  const next: ProjectSettings = JSON.parse(JSON.stringify(s));
  const p = next.permissions;
  switch (change.kind) {
    case "merge": {
      if (change.merge === "owner_only") {
        p.merge = "owner_only";
        p.consent = null;
        return next;
      }
      const active =
        p.consent !== null && !p.consent.paused && Date.parse(p.consent.expires_at) > nowMs;
      const consented = active ? next : applyConsent(next, "grant", nowMs);
      consented.permissions.merge = change.merge;
      return consented;
    }
    case "sprint_plans":
      p.sprint_plans = change.sprint_plans;
      return next;
    case "consent":
      if (change.action === "renew") return applyConsent(next, "grant", nowMs);
      return applyConsent(next, change.action, nowMs);
    case "issues":
      p.issues = {
        auto_approve: change.auto_approve.map((r) => ({ cls: r.cls, max_risk: r.max_risk })),
        never_auto_approve: change.never_auto_approve.map((r) => ({ cls: r.cls })),
      };
      return next;
    case "intent":
      next.intent = {
        vision: change.vision,
        targets: [...change.targets],
        sprint_goals: change.sprint_goals
          .map((g) => ({ sprint: g.sprint, text: g.text }))
          .sort((a, b) => a.sprint - b.sprint),
      };
      return next;
    case "planning_cadence":
      next.planning_cadence_hours = change.planning_cadence_hours;
      return next;
    case "team":
      next.team = {
        preset: change.preset,
        engineers: change.engineers,
        manager: change.manager,
        security: change.security,
        ui_healthchecker: change.ui_healthchecker,
      };
      return next;
  }
}

/** The onboarding permissions step (onboarding-v2 task 3): one choice pair per project. */
export const OnboardingPermissions = z
  .object({
    choices: z
      .array(
        z
          .object({
            project: z.string().min(1).max(200),
            merge: z.enum(MERGE_CHOICES),
            sprint_plans: z.enum(SPRINT_PLAN_CHOICES),
          })
          .strict(),
      )
      .min(1)
      .max(50),
    flow: z.enum(["onboarding", "add_project"]).optional(),
  })
  .strict();
export type OnboardingPermissions = z.infer<typeof OnboardingPermissions>;

export function parseOnboardingPermissions(raw: unknown): OnboardingPermissions | null {
  const r = OnboardingPermissions.safeParse(raw);
  return r.success ? r.data : null;
}

/**
 * The settings an onboarding choice gives: exactly what the Settings section
 * would save for the same two changes, so the two can never differ.
 */
export function applyOnboardingChoice(
  s: ProjectSettings,
  choice: { merge: (typeof MERGE_CHOICES)[number]; sprint_plans: (typeof SPRINT_PLAN_CHOICES)[number] },
  nowMs: number,
): ProjectSettings {
  const merged = applyChange(s, { kind: "merge", merge: choice.merge }, nowMs);
  return applyChange(merged, { kind: "sprint_plans", sprint_plans: choice.sprint_plans }, nowMs);
}
