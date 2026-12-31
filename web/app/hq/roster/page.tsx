import { listActiveAgents } from "@/lib/queries";
import { RosterGrid } from "@/components/roster/RosterGrid";

export const dynamic = "force-dynamic";

export default async function RosterPage() {
  const agents = await listActiveAgents();
  return (
    <div className="relative flex min-h-screen flex-col">
      <main className="relative flex-1 px-4 py-4">
        <h1 className="mb-1 font-mono text-lg tracking-tight">
          crew roster
        </h1>
        <p className="mb-4 text-xs text-[var(--text-muted)]">
          Every named agent across the org. Click anyone to see what they
          are working on right now and what&apos;s queued up next.
        </p>
        <RosterGrid initial={agents} />
      </main>
    </div>
  );
}
