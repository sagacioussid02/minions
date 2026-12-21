import { NextRequest, NextResponse } from "next/server";
import { clearOnboardingGoalWarning, onboardingGoalWarningRevision } from "@/lib/onboarding";
import { sql } from "@/lib/db";
import { formFromIntent, saveIntent, type IntentForm } from "@/lib/intent";
import { resolveProject } from "@/lib/project-page";
import { currentSprint, goalsWindow, loadSettings } from "@/lib/settings";
import { getCurrentTenant } from "@/lib/tenant";

export const dynamic = "force-dynamic";

/** The intent overlay's data (ten-sprint-plan task 2): the form, its version and the 4 sprint numbers. */
export async function GET(req: NextRequest) {
  try {
    const tenant = await getCurrentTenant();
    const project = await resolveProject(tenant.tenant_id, req.nextUrl.searchParams.get("project") ?? "");
    if (!project) return NextResponse.json({ error: "not found" }, { status: 404 });
    const db = sql();
    const [loaded, current] = await Promise.all([
      loadSettings(db, tenant.tenant_id, project.name, { founder: tenant.founder }),
      currentSprint(db, tenant.tenant_id, project.name),
    ]);
    const window = goalsWindow(current);
    return NextResponse.json({
      project: project.name,
      version: loaded.version,
      window,
      form: formFromIntent(loaded.settings.intent, window),
    });
  } catch (err) {
    console.error("[/api/settings/intent GET]", err);
    return NextResponse.json({ error: "internal" }, { status: 500 });
  }
}

/** Save the overlay's form: the owner only, compare-and-set on the version shown. */
export async function POST(req: NextRequest) {
  try {
    const tenant = await getCurrentTenant();
    const body = (await req.json().catch(() => null)) as
      | { project?: unknown; version?: unknown; form?: Partial<IntentForm> }
      | null;
    const form = body?.form;
    if (
      typeof body?.project !== "string" ||
      !Number.isInteger(body.version) ||
      !form ||
      typeof form.vision !== "string" ||
      typeof form.targets !== "string" ||
      !Array.isArray(form.goals) ||
      form.goals.length > 4 ||
      !form.goals.every((g) => typeof g === "string")
    ) {
      return NextResponse.json({ error: "invalid" }, { status: 400 });
    }
    const project = await resolveProject(tenant.tenant_id, body.project);
    if (!project) return NextResponse.json({ error: "not found" }, { status: 404 });
    const revision = await onboardingGoalWarningRevision(tenant.tenant_id, project.slug)
      .catch((err) => {
        console.error("[intent] could not read onboarding warning", err);
        return null;
      });
    const saved = await saveIntent(sql(), tenant.tenant_id, project.name, form as IntentForm, {
      by: tenant.clerk_user_id,
      founder: tenant.founder,
      expectedVersion: body.version as number,
    });
    if (!saved.ok) return NextResponse.json({ error: "invalid", message: saved.message }, { status: saved.status });
    // Goal writes are already committed. Clearing a stale display warning
    // must not turn a successful save into an apparent failure.
    if (revision) await clearOnboardingGoalWarning(tenant.tenant_id, project.slug, revision)
      .catch((err) => console.error("[intent] could not clear onboarding warning", err));
    return NextResponse.json({ ok: true, version: saved.version });
  } catch (err) {
    console.error("[/api/settings/intent POST]", err);
    return NextResponse.json({ error: "internal" }, { status: 500 });
  }
}
