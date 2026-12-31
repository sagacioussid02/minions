import { NextRequest, NextResponse } from "next/server";
import crypto from "node:crypto";
import { sql } from "@/lib/db";
import { getGithubAppConfig } from "@/lib/github-app-config";
import { writerStamp } from "@/lib/writer-stamp";
import {
  applyPrStateUpdate,
  applyReviewHint,
  prStateUpdateFromEvent,
  reviewHintFromEvent,
  type PullRequestEvent,
  type PullRequestReviewEvent,
} from "@/lib/pr-webhook";
import {
  applyDeploymentUpdate,
  deploymentUpdateFromEvent,
  enqueueDeployChecks,
  type DeploymentStatusEvent,
} from "@/lib/deployment-webhook";

/**
 * GitHub App webhook (P7). Production-only sync: in local dev the App webhook
 * is disabled (localhost isn't reachable) and the install→tenant mapping is
 * done via the Setup-URL redirect instead. Here we verify the signature,
 * clean up on uninstall, and sync crew PR state when a PR is merged, closed
 * or reopened (needs the App's "Pull requests" event subscription). A
 * successful production deployment sets the project's Sentry URL (#262;
 * needs "Deployments: read" and the "Deployment status" subscription). This
 * route is in the middleware public allowlist.
 */

function verifySignature(raw: string, sig: string | null, secret: string): boolean {
  if (!sig) return false;
  const expected = "sha256=" + crypto.createHmac("sha256", secret).update(raw).digest("hex");
  const a = Buffer.from(expected);
  const b = Buffer.from(sig);
  return a.length === b.length && crypto.timingSafeEqual(a, b);
}

export async function POST(req: NextRequest) {
  const config = await getGithubAppConfig();
  const secret = config?.webhookSecret;
  if (!secret) {
    return NextResponse.json({ error: "webhook not configured" }, { status: 503 });
  }
  const raw = await req.text();
  if (!verifySignature(raw, req.headers.get("x-hub-signature-256"), secret)) {
    return NextResponse.json({ error: "bad signature" }, { status: 400 });
  }

  const event = req.headers.get("x-github-event");
  const payload = JSON.parse(raw) as PullRequestEvent;

  // installation_id is globally unique to a GitHub account install, so we can
  // clean up without knowing the tenant. Repo lists are fetched live, so
  // installation_repositories needs no persisted sync here.
  if (event === "installation" && payload.action === "deleted") {
    const id = payload.installation?.id;
    if (id) {
      // tenant-scoping: allow-global — a signed GitHub event removes its own install.
      await sql()`DELETE FROM tenant_github_installations WHERE installation_id = ${id}`;
    }
  }

  if (event === "deployment_status") {
    const update = deploymentUpdateFromEvent(payload as DeploymentStatusEvent);
    if (update) {
      const db = sql();
      const updated = await applyDeploymentUpdate(db, update);
      // A queue failure throws: GitHub redelivers, and the replay re-queues
      // the same commit's check without duplicating it.
      const checks = await enqueueDeployChecks(db, update, updated);
      return NextResponse.json({ ok: true, projects: updated.map((u) => u.project), checks });
    }
  }

  if (event === "pull_request_review") {
    // A hint only: it brings the canonical PR sync forward (review of #602).
    const hint = reviewHintFromEvent(payload as PullRequestReviewEvent);
    if (hint) {
      const tenants = await applyReviewHint(sql(), hint, writerStamp());
      return NextResponse.json({ ok: true, sync_requested: tenants.length });
    }
  }

  if (event === "pull_request") {
    const update = prStateUpdateFromEvent(payload);
    if (update) {
      const updated = await applyPrStateUpdate(sql(), update);
      return NextResponse.json({ ok: true, updated });
    }
  }
  return NextResponse.json({ ok: true });
}
