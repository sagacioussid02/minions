import { NextRequest, NextResponse } from "next/server";
import { getCurrentTenant } from "@/lib/tenant";
import { saveOnboardingStep, saveProjectAnswers } from "@/lib/onboarding";
import { sql } from "@/lib/db";
import { dispatchTenantWorkflow } from "@/lib/actions-dispatch";
import { dispatchViaActions, dossierAnalysisKey, enqueueJob, wakeWorker } from "@/lib/jobs";

/** The owner's own answers, kept as a draft beside the crew's analysis. */
const QA_CREW_VERSION = "onboarding-qa/v1";

type DossierAnswers = {
  project: string;
  purpose: string;
  primaryUsers: string;
  topFeatures: string;
  nonGoals: string;
};

function composeMarkdown(a: DossierAnswers): string {
  return [
    "# Project dossier (onboarding Q&A)",
    "",
    "## Purpose",
    a.purpose || "(not provided)",
    "",
    "## Primary users",
    a.primaryUsers || "(not provided)",
    "",
    "## Top features this month",
    a.topFeatures || "(not provided)",
    "",
    "## Non-goals",
    a.nonGoals || "(not provided)",
  ].join("\n");
}

function answered(a: DossierAnswers): boolean {
  return [a.purpose, a.primaryUsers, a.topFeatures, a.nonGoals].some((v) => (v ?? "").trim() !== "");
}

/**
 * Completion (onboarding-v2 D5). The About answers are optional: what the
 * owner wrote is kept as a Q&A draft (as before) and in the onboarding
 * payload. Then onboarding is marked complete and every project gets one
 * dossier analysis, due now. The analysis queues the first planning and
 * scrum when it ends (dossier-at-onboarding D6), so onboarding queues no
 * planning itself. A project the crew has already analysed gets none.
 * A failed insert is reported; the scheduler's backstop picks it up.
 */
export async function POST(req: NextRequest) {
  const tenant = await getCurrentTenant();
  const body = (await req.json().catch(() => null)) as {
    answers?: DossierAnswers[];
    flow?: string;
  } | null;
  const answers = body?.answers ?? [];
  // Adding a project (onboarding-v2 task 5) runs this for its one project and
  // leaves onboarding's progress alone.
  const adding = body?.flow === "add_project";
  const source = adding ? "add_project" : "onboarding";

  const db = sql();

  // Authoritative slug -> display-name map for this tenant, from the DB —
  // never trust the client's project id. dossier_drafts.project must be the
  // manifest's display *name* (what build_profile()/dossier_store.latest_merged
  // look up by), not the URL slug the client sends; they can differ.
  const owned = (await db`
    SELECT project, manifest_json->>'name' AS name
    FROM tenant_projects WHERE tenant_id = ${tenant.tenant_id}
  `) as { project: string; name: string | null }[];
  if (owned.length === 0) {
    return NextResponse.json({ error: "no projects" }, { status: 400 });
  }
  const nameBySlug = new Map(owned.map((r) => [r.project, r.name ?? r.project]));

  for (const a of answers) {
    const name = nameBySlug.get(a.project);
    if (!name) continue; // not this tenant's project — skip silently
    await saveProjectAnswers(tenant.tenant_id, a.project, "about", { ...a });
    if (!answered(a)) continue;

    const markdown = composeMarkdown(a);
    const payload = {
      id: crypto.randomUUID(),
      project: name,
      commit_sha: "onboarding",
      generated_at: new Date().toISOString(),
      status: "drafted",
      markdown,
      sections_present: [],
      crew_version: QA_CREW_VERSION,
    };
    await db`
      INSERT INTO dossier_drafts (id, project, commit_sha, status, generated_at, payload, tenant_id)
      VALUES (${payload.id}, ${name}, ${payload.commit_sha}, ${payload.status},
              ${payload.generated_at}, ${JSON.stringify(payload)}::jsonb, ${tenant.tenant_id})
    `;
  }

  if (!adding) await saveOnboardingStep(tenant.tenant_id, "complete", {});

  // Projects the crew has already analysed (any crew draft, not the Q&A).
  const analysed = new Set(
    (
      (await db`
        SELECT DISTINCT project FROM dossier_drafts
        WHERE tenant_id = ${tenant.tenant_id}
          AND COALESCE(payload->>'crew_version', '') <> ${QA_CREW_VERSION}
      `) as { project: string }[]
    ).map((r) => r.project),
  );

  let queued = 0;
  let failed = 0;
  const asked = new Set(answers.map((a) => a.project));
  for (const { project } of owned) {
    if (adding && !asked.has(project)) continue;
    if (analysed.has(nameBySlug.get(project) ?? project)) continue;
    try {
      await enqueueJob(db, {
        tenantId: tenant.tenant_id,
        kind: "dossier_analysis",
        project,
        dedupeKey: dossierAnalysisKey(tenant.tenant_id, project, { onboarding: true }),
        payload: { source },
      });
      queued++;
    } catch (err) {
      failed++;
      console.error(`[onboard] could not queue the analysis for ${project}`, err);
    }
  }

  if (dispatchViaActions()) {
    // Cutover fallback: the pre-queue bootstrap run.
    await dispatchTenantWorkflow("tenant_bootstrap.yml", { tenant_id: tenant.tenant_id });
  } else if (queued > 0) {
    await wakeWorker();
  }

  if (failed > 0) {
    return NextResponse.json({
      ok: true,
      jobs: { queued, failed },
      warning:
        "Onboarding is complete, but the crew's first look at your code could not be fully queued. It will be retried automatically.",
    });
  }
  return NextResponse.json({ ok: true, jobs: { queued, failed } });
}
