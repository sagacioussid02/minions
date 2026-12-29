import { NextRequest, NextResponse } from "next/server";
import { sql } from "@/lib/db";
import { nextStep, saveOnboardingStep, saveProjectAnswers } from "@/lib/onboarding";
import { loadSettings, saveSettings, StaleSettingsError } from "@/lib/settings";
import { applyChange, TeamChange } from "@/lib/settings-input";
import { postHellos } from "@/lib/team-hello-post";
import { getCurrentTenant } from "@/lib/tenant";
import { listProjects } from "@/lib/tenant-projects";

export const dynamic = "force-dynamic";

/**
 * Team step submit (team-presets task 6). Each project's team is checked
 * against the same schema as the Team overlay, saved into its settings at
 * once (compare-and-set), and the members who joined say hello. Kept on the
 * onboarding payload for a return visit. Only the tenant's own projects.
 */
export async function POST(req: NextRequest) {
  try {
    const tenant = await getCurrentTenant();
    const body = (await req.json().catch(() => null)) as {
      choices?: Array<{ project?: string; team?: unknown }>;
      flow?: string;
    } | null;
    const choices = body?.choices ?? [];
    if (choices.length === 0) return NextResponse.json({ error: "no projects" }, { status: 400 });
    const parsed = choices.map((c) => ({
      project: String(c.project ?? ""),
      change: TeamChange.safeParse({ ...(c.team as object), kind: "team" }),
    }));
    if (parsed.some((p) => !p.change.success)) {
      return NextResponse.json({ error: "invalid", message: "That team is not one we offer." }, { status: 400 });
    }

    const owned = new Map((await listProjects(tenant.tenant_id)).map((p) => [p.project, p.name]));
    const db = sql();
    for (const p of parsed) {
      const name = owned.get(p.project);
      if (!name || !p.change.success) continue; // not this tenant's project
      const change = p.change.data;
      const loaded = await loadSettings(db, tenant.tenant_id, name, { founder: tenant.founder });
      const next = applyChange(loaded.settings, change, Date.now());
      await saveSettings(
        db, tenant.tenant_id, name, next, loaded.version, loaded.settings, tenant.clerk_user_id,
      );
      if (next.team) await postHellos(db, tenant.tenant_id, name, loaded.settings.team, next.team);
      const team = {
        preset: change.preset,
        engineers: change.engineers,
        manager: change.manager,
        security: change.security,
        ui_healthchecker: change.ui_healthchecker,
      };
      await saveProjectAnswers(tenant.tenant_id, p.project, "team", team);
    }
    // Adding a project after onboarding leaves onboarding's progress alone.
    if (body?.flow !== "add_project") {
      await saveOnboardingStep(tenant.tenant_id, nextStep("team"), {});
    }
    return NextResponse.json({ ok: true });
  } catch (err) {
    if (err instanceof StaleSettingsError) {
      return NextResponse.json({ error: "stale", message: err.message }, { status: 409 });
    }
    console.error("[/api/onboard/team POST]", err);
    return NextResponse.json({ error: "internal" }, { status: 500 });
  }
}
