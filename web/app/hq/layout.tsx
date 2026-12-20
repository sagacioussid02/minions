import { redirect } from "next/navigation";
import { getCurrentTenant } from "@/lib/tenant";
import { isOnboardingComplete } from "@/lib/onboarding";
import { listProjects } from "@/lib/tenant-projects";
import { BuildStamp } from "@/components/shell/BuildStamp";
import { ConsoleShell } from "@/components/shell/ConsoleShell";
import { WarRoomSlot } from "@/components/war-room/WarRoomSlot";
import { QuestionOverlay } from "@/components/hq/QuestionOverlay";

/**
 * Onboarding gate for the whole console (P6). Any /hq/* page is only reachable
 * once the tenant has finished onboarding; otherwise we send them to the
 * wizard. The founder is seeded `complete`, so this is a no-op for them.
 *
 * It also renders the one console header (#242): every /hq page gets the
 * same navigation from ConsoleShell, so no page builds its own.
 */
export default async function HqLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  const tenant = await getCurrentTenant();
  if (!(await isOnboardingComplete(tenant.tenant_id))) {
    redirect("/onboard");
  }
  // The header names the tenant's project(s) (#347 Phase 4). Display only,
  // and best-effort: a failed read must never take the console down with it.
  const projects = await listProjects(tenant.tenant_id).catch(() => []);
  return (
    // .hq-scope carries the Lively Home typography (serif body, sans
    // chrome) for the console only — see globals.css.
    <div className="hq-scope">
      <ConsoleShell isFounder={tenant.founder} projects={projects.map((p) => p.name)} />
      <WarRoomSlot tenantId={tenant.tenant_id} />
      {children}
      <BuildStamp />
      <QuestionOverlay />
    </div>
  );
}
