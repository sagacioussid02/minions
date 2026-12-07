import Link from "next/link";
import { HeartbeatDot } from "@/components/HeartbeatDot";
import { CrewBoard } from "@/components/crew/CrewBoard";
import { QuestionsInbox } from "@/components/crew/QuestionsInbox";
import { loadCrewDashboard } from "@/lib/crew-dashboard";
import { JobsPanel } from "@/components/crew/JobsPanel";
import { describeScheduleFor, CRON_SCHEDULES } from "@/lib/cron-schedule";
import { sql } from "@/lib/db";
import { describeRitualStates, recentJobs, tenantRitualStates } from "@/lib/job-queries";
import { getCurrentTenant } from "@/lib/tenant";

export const dynamic = "force-dynamic";

export default async function CrewPage() {
  const [data, tenant] = await Promise.all([loadCrewDashboard(), getCurrentTenant()]);
  // Tenants read their next rituals and job history from the job queue
  // (epic #212). The founder's rituals still run from the org repo's crons,
  // so the founder keeps the drift-tested schedule JSON (#201).
  let meetings: { label: string; when: string }[];
  let jobs = null;
  if (tenant.founder) {
    meetings = [
      { label: "Sprint planning", when: describeScheduleFor(CRON_SCHEDULES.weekly, true) },
      { label: "Scrum", when: describeScheduleFor(CRON_SCHEDULES.scrum, true) },
    ];
  } else {
    const db = sql();
    const [planning, scrum, recent] = await Promise.all([
      tenantRitualStates(db, tenant.tenant_id, "weekly_planning"),
      tenantRitualStates(db, tenant.tenant_id, "scrum"),
      recentJobs(db, tenant.tenant_id),
    ]);
    meetings = [
      { label: "Sprint planning", when: describeRitualStates(planning) },
      { label: "Scrum", when: describeRitualStates(scrum) },
    ];
    jobs = recent;
  }
  return (
    <div className="relative flex min-h-screen flex-col">
      <header className="relative flex items-center justify-between border-b border-[var(--line)] px-6 py-3">
        <div className="flex items-center gap-3">
          <Link href="/hq" className="font-mono text-sm tracking-tight text-[var(--accent)]">
            ⌬ minions
          </Link>
          <span className="text-xs text-[var(--text-muted)]">crew</span>
        </div>
        <div className="flex items-center gap-4">
          <HeartbeatDot />
        </div>
      </header>
      <main className="relative mx-auto w-full max-w-5xl flex-1 px-6 py-6">
        <div className="flex flex-col gap-6">
          <QuestionsInbox />
          <CrewBoard data={data} meetings={meetings} />
          {jobs && <JobsPanel jobs={jobs} />}
        </div>
      </main>
    </div>
  );
}
