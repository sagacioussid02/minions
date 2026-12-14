import { CrewBoard } from "@/components/crew/CrewBoard";
import { QuestionsInbox } from "@/components/crew/QuestionsInbox";
import { loadCrewDashboard } from "@/lib/crew-dashboard";
import { JobsPanel } from "@/components/crew/JobsPanel";
import { describeScheduleFor, CRON_SCHEDULES } from "@/lib/cron-schedule";
import { sql } from "@/lib/db";
import { describeRitualStates, recentJobs, tenantRitualStates } from "@/lib/job-queries";
import { getCurrentTenant } from "@/lib/tenant";
import { DeclareWarRoomForm } from "@/components/war-room/DeclareWarRoomForm";
import { getLiveWarRoom, warRoomEnabled, warRoomProjects } from "@/lib/war-room";

export const dynamic = "force-dynamic";

export default async function CrewPage() {
  const [data, tenant] = await Promise.all([loadCrewDashboard(), getCurrentTenant()]);
  // Tenants read their next rituals and job history from the job queue
  // (epic #212). The founder's rituals still run from the org repo's crons,
  // so the founder keeps the drift-tested schedule JSON (#201).
  // #287: one Crew design for everyone — the crew's activity, what's next,
  // and its job history. The founder's "Questions for you" inbox lives on
  // the Operator page (/admin); a tenant owner still answers their crew
  // here until tenants get their own decisions surface.
  const db = sql();
  let meetings: { label: string; when: string }[];
  let jobs;
  if (tenant.founder) {
    meetings = [
      { label: "Sprint planning", when: describeScheduleFor(CRON_SCHEDULES.weekly, true) },
      { label: "Scrum", when: describeScheduleFor(CRON_SCHEDULES.scrum, true) },
    ];
    jobs = await recentJobs(db, tenant.tenant_id);
  } else {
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
  // #178: offer to declare a war room while none is live (flagged).
  let warRoomTargets: string[] | null = null;
  if (warRoomEnabled()) {
    try {
      const live = await getLiveWarRoom(db, tenant.tenant_id);
      if (!live) warRoomTargets = await warRoomProjects(db, tenant.tenant_id, tenant.founder);
    } catch (err) {
      console.error("war room: could not load the declare form", err);
    }
  }
  return (
    <div className="relative flex min-h-screen flex-col">
      <main className="relative mx-auto w-full max-w-5xl flex-1 px-6 py-6">
        <div className="flex flex-col gap-6">
          {!tenant.founder && <QuestionsInbox />}
          {warRoomTargets && <DeclareWarRoomForm projects={warRoomTargets} />}
          <CrewBoard data={data} meetings={meetings} />
          <JobsPanel jobs={jobs} />
        </div>
      </main>
    </div>
  );
}
