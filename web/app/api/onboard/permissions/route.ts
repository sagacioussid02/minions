import { NextRequest, NextResponse } from "next/server";
import { sql } from "@/lib/db";
import { nextStep, saveOnboardingStep, saveProjectAnswers } from "@/lib/onboarding";
import { loadSettings, saveSettings, StaleSettingsError } from "@/lib/settings";
import { applyOnboardingChoice, parseOnboardingPermissions } from "@/lib/settings-input";
import { getCurrentTenant } from "@/lib/tenant";
import { listProjects } from "@/lib/tenant-projects";

export const dynamic = "force-dynamic";

/**
 * Permissions step submit (onboarding-v2 D3, brief R10): who merges and
 * whether sprint plans need the owner, per project. Validated against the
 * same choices as the Settings section and applied with the same rules (a
 * crew merge choice is the consent), saved into project settings at once
 * with compare-and-set. Only the tenant's own projects are touched.
 */
export async function POST(req: NextRequest) {
  try {
    const tenant = await getCurrentTenant();
    const input = parseOnboardingPermissions(await req.json().catch(() => null));
    if (!input) return NextResponse.json({ error: "invalid" }, { status: 400 });

    const owned = new Map((await listProjects(tenant.tenant_id)).map((p) => [p.project, p.name]));
    const db = sql();
    for (const c of input.choices) {
      const name = owned.get(c.project);
      if (!name) continue; // not this tenant's project
      const loaded = await loadSettings(db, tenant.tenant_id, name, { founder: tenant.founder });
      const next = applyOnboardingChoice(loaded.settings, c, Date.now());
      await saveSettings(
        db, tenant.tenant_id, name, next, loaded.version, loaded.settings, tenant.clerk_user_id,
      );
      await saveProjectAnswers(tenant.tenant_id, c.project, "permissions", {
        merge: c.merge,
        sprint_plans: c.sprint_plans,
      });
    }
    // Adding a project after onboarding leaves onboarding's progress alone.
    if (input.flow !== "add_project") {
      await saveOnboardingStep(tenant.tenant_id, nextStep("permissions"), {});
    }
    return NextResponse.json({ ok: true });
  } catch (err) {
    if (err instanceof StaleSettingsError) {
      return NextResponse.json({ error: "stale", message: err.message }, { status: 409 });
    }
    console.error("[/api/onboard/permissions POST]", err);
    return NextResponse.json({ error: "internal" }, { status: 500 });
  }
}
