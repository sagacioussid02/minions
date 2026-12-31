import Link from "next/link";
import { notFound } from "next/navigation";
import { getMeeting } from "@/lib/queries";
import { LiveMeeting } from "@/components/meetings/LiveMeeting";

export const dynamic = "force-dynamic";

export default async function MeetingPage({
  params,
}: {
  params: Promise<{ run_id: string }>;
}) {
  const { run_id } = await params;
  const meeting = await getMeeting(run_id);
  if (!meeting) {
    notFound();
  }

  return (
    <div className="relative flex min-h-screen flex-col">
      <nav aria-label="Breadcrumb" className="flex items-center gap-2 border-b border-[var(--line)] px-6 py-2 text-xs">
        <div className="flex items-center gap-3">
          <Link
            href="/hq/meetings"
            className="text-xs text-[var(--text-muted)] hover:text-[var(--text-primary)]"
          >
            meetings
          </Link>
          <span className="text-xs text-[var(--text-muted)]">/</span>
          <span className="font-mono text-xs text-[var(--text-primary)]">
            {run_id.slice(0, 8)}
          </span>
        </div>
      </nav>
      <main className="flex-1 overflow-y-auto p-6">
        <LiveMeeting initial={meeting} threeDHref={`/hq/meetings/${run_id}/3d`} />
      </main>
    </div>
  );
}
