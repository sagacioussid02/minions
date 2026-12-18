/**
 * What the Settings section may send, and how a change becomes new settings
 * (project-settings D5). Every value is checked against the same choices as
 * src/minions/settings/model.py; scripts/settings-section-test.cjs fails if
 * these drift from lib/generated/project-settings.schema.json.
 */

import { z } from "zod";
import { applyConsent, type ProjectSettings } from "./settings";

export const MERGE_CHOICES = ["owner_only", "crew_low", "crew_low_medium"] as const;
export const SPRINT_PLAN_CHOICES = ["owner_approves", "within_policy"] as const;
export const RISKS = ["low", "medium", "high"] as const;

const issueClass = z.string().trim().min(1).max(40).regex(/^[a-z][a-z0-9_]*$/);

export const SettingsChange = z.discriminatedUnion("kind", [
  z.object({ kind: z.literal("merge"), merge: z.enum(MERGE_CHOICES) }),
  z.object({ kind: z.literal("sprint_plans"), sprint_plans: z.enum(SPRINT_PLAN_CHOICES) }),
  z.object({ kind: z.literal("consent"), action: z.enum(["renew", "pause", "resume"]) }),
  z.object({
    kind: z.literal("issues"),
    auto_approve: z.array(z.object({ cls: issueClass, max_risk: z.enum(RISKS) }).strict()).max(20),
    never_auto_approve: z.array(z.object({ cls: issueClass }).strict()).max(20),
  }),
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
  }
}
