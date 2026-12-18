import { NextRequest, NextResponse } from "next/server";
import { sql } from "@/lib/db";
import { nextStep, saveOnboardingStep, saveProjectAnswers } from "@/lib/onboarding";
import { loadSettings, saveSettings, StaleSettingsError, type StorageMode } from "@/lib/settings";
import { getCurrentTenant } from "@/lib/tenant";
import { listProjects } from "@/lib/tenant-projects";

export const dynamic = "force-dynamic";

const MODES = new Set<StorageMode>(["minions_default"]);

/**
 * Storage step submit (onboarding-v2 D3/D4): where each project's data is
 * kept. Saved into the project's settings at once (compare-and-set, as on
 * the Settings section) so a half-finished onboarding already shows it,
 * kept on the onboarding payload for a return visit, then the next step.
 * Only the tenant's own projects are touched; unknown modes are refused.
 */
export async function POST(req: NextRequest) {
  try {
    const tenant = await getCurrentTenant();
    const body = (await req.json().catch(() => null)) as {
      choices?: Array<{ project?: string; mode?: string }>;
      flow?: string;
    } | null;
    const choices = body?.choices ?? [];
    if (choices.length === 0) return NextResponse.json({ error: "no projects" }, { status: 400 });
    if (choices.some((c) => !MODES.has(c.mode as StorageMode))) {
      return NextResponse.json({ error: "unknown storage" }, { status: 400 });
    }

    const owned = new Map((await listProjects(tenant.tenant_id)).map((p) => [p.project, p.name]));
    const db = sql();
    for (const c of choices) {
      const name = owned.get(String(c.project));
      if (!name) continue; // not this tenant's project
      const mode = c.mode as StorageMode;
      const loaded = await loadSettings(db, tenant.tenant_id, name, { founder: tenant.founder });
      const next = { ...loaded.settings, storage: { mode } };
      await saveSettings(
        db, tenant.tenant_id, name, next, loaded.version, loaded.settings, tenant.clerk_user_id,
      );
      await saveProjectAnswers(tenant.tenant_id, String(c.project), "storage", { mode });
    }
    // Adding a project after onboarding leaves onboarding's progress alone.
    if (body?.flow !== "add_project") {
      await saveOnboardingStep(tenant.tenant_id, nextStep("storage"), {});
    }
    return NextResponse.json({ ok: true });
  } catch (err) {
    if (err instanceof StaleSettingsError) {
      return NextResponse.json({ error: "stale", message: err.message }, { status: 409 });
    }
    console.error("[/api/onboard/storage POST]", err);
    return NextResponse.json({ error: "internal" }, { status: 500 });
  }
}
