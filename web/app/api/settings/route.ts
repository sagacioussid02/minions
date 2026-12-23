import { NextRequest, NextResponse } from "next/server";
import { sql } from "@/lib/db";
import { resolveProject } from "@/lib/project-page";
import { currentSprint, goalsWindow, loadSettings, saveSettings, StaleSettingsError } from "@/lib/settings";
import { applyChange, goalsOutsideWindow, parseSettingsRequest } from "@/lib/settings-input";
import { getCurrentTenant } from "@/lib/tenant";
import { postHellos } from "@/lib/team-hello-post";

export const dynamic = "force-dynamic";

/**
 * Change one project setting (project-settings D5). The signed-in workspace
 * owner only, for a project in their own workspace. Validated against the
 * settings schema; compare-and-set on the version the page was showing, so a
 * stale page is refused with "changed by someone else, reload".
 */
export async function POST(req: NextRequest) {
  try {
    const tenant = await getCurrentTenant();
    const input = parseSettingsRequest(await req.json().catch(() => null));
    if (!input) return NextResponse.json({ error: "invalid" }, { status: 400 });
    const project = await resolveProject(tenant.tenant_id, input.project);
    if (!project) return NextResponse.json({ error: "not found" }, { status: 404 });

    const db = sql();
    if (input.change.kind === "intent") {
      // ten-sprint-plan D1: goals only for the next 4 sprints, none already planned.
      const window = goalsWindow(await currentSprint(db, tenant.tenant_id, project.name));
      const outside = goalsOutsideWindow(input.change, window);
      if (outside.length > 0) {
        return NextResponse.json(
          {
            error: "invalid",
            message: `Goals can be set for sprints ${window[0]} to ${window.at(-1)}; not for sprint ${outside.join(", ")}.`,
          },
          { status: 400 },
        );
      }
    }
    const loaded = await loadSettings(db, tenant.tenant_id, project.name, { founder: tenant.founder });
    if (loaded.version !== input.version) {
      return NextResponse.json(
        { error: "stale", message: `The settings for ${project.name} were changed by someone else. Reload and try again.` },
        { status: 409 },
      );
    }
    const next = applyChange(loaded.settings, input.change, Date.now());
    const version = await saveSettings(
      db, tenant.tenant_id, project.name, next, loaded.version, loaded.settings, tenant.clerk_user_id,
    );
    // team-presets D6: members who joined say hello on the project.
    if (input.change.kind === "team" && next.team) {
      await postHellos(db, tenant.tenant_id, project.name, loaded.settings.team, next.team);
    }
    return NextResponse.json({ ok: true, version });
  } catch (err) {
    if (err instanceof StaleSettingsError) {
      return NextResponse.json({ error: "stale", message: err.message }, { status: 409 });
    }
    console.error("[/api/settings POST]", err);
    return NextResponse.json({ error: "internal" }, { status: 500 });
  }
}
