import { redirect } from "next/navigation";
import { getCurrentTenant } from "@/lib/tenant";
import { isOnboardingComplete } from "@/lib/onboarding";
import { ConsoleShell } from "@/components/shell/ConsoleShell";
import { WarRoomSlot } from "@/components/war-room/WarRoomSlot";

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
  return (
    <>
      <ConsoleShell isFounder={tenant.founder} />
      <WarRoomSlot tenantId={tenant.tenant_id} />
      {children}
    </>
  );
}
