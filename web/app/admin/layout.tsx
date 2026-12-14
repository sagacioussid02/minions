import { redirect } from "next/navigation";
import { ConsoleShell } from "@/components/shell/ConsoleShell";
import { getCurrentTenant } from "@/lib/tenant";

/**
 * The platform operator's pages (#287): founder-only, under the same console
 * header as /hq so "Operator" is a nav section, not a dead end. Every page
 * here also checks the founder itself; this is the shared gate.
 */
export default async function AdminLayout({ children }: { children: React.ReactNode }) {
  const tenant = await getCurrentTenant();
  if (!tenant.founder) redirect("/hq");
  return (
    <>
      <ConsoleShell isFounder />
      {children}
    </>
  );
}
