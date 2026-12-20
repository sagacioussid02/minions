import { LaunchBriefNotice } from "@/components/home/LaunchBriefNotice";
import { CrewBoard } from "@/components/crew/CrewBoard";
import { loadCrewDashboard } from "@/lib/crew-dashboard";
import { JobsPanel } from "@/components/crew/JobsPanel";
import { describeScheduleFor, CRON_SCHEDULES } from "@/lib/cron-schedule";
import { sql } from "@/lib/db";
import { describeRitualState, describeRitualStates, jobQueueCounts, recentJobs, tenantRitualStates } from "@/lib/job-queries";
import { getCurrentTenant } from "@/lib/tenant";
import { DeclareWarRoomForm } from "@/components/war-room/DeclareWarRoomForm";
import { ParkingLot } from "@/components/war-room/ParkingLot";
import { getLiveWarRoom, getParkingLot, warRoomProjects, type ParkingLot as ParkingLotData } from "@/lib/war-room";

export const dynamic = "force-dynamic";

export default async function CrewPage() {
  const [data, tenant] = await Promise.all([loadCrewDashboard(), getCurrentTenant()]);
  // Tenants read their next rituals and job history from the job queue
  // (epic #212). The founder's rituals still run from the org repo's crons,
  // so the founder keeps the drift-tested schedule JSON (#201).
  // #287: one Crew design for everyone — the crew's activity, what's next,
  // and its job history. Questions live on Decisions (/hq/decisions) for a
  // tenant owner, and on the Operator page (/admin) for the founder.
  const db = sql();
  let meetings: { label: string; when: string }[];
  let jobs;
  // RCA-2 R6: the panel's header counts describe the whole queue (one
  // aggregate read), while the list under them stays the recent window.
  let jobCounts: Record<string, number> | undefined;
  let briefProjects: string[] = [];
  let planningWait: Record<string, string> = {};
  if (tenant.founder) {
    meetings = [
      { label: "Sprint planning", when: describeScheduleFor(CRON_SCHEDULES.weekly, true) },
      { label: "Scrum", when: describeScheduleFor(CRON_SCHEDULES.scrum, true) },
    ];
    [jobs, jobCounts] = await Promise.all([
      recentJobs(db, tenant.tenant_id),
      jobQueueCounts(db, tenant.tenant_id),
    ]);
  } else {
    const [planning, scrum, recent, counts] = await Promise.all([
      tenantRitualStates(db, tenant.tenant_id, "weekly_planning"),
      tenantRitualStates(db, tenant.tenant_id, "scrum"),
      recentJobs(db, tenant.tenant_id),
      jobQueueCounts(db, tenant.tenant_id),
    ]);
    meetings = [
      { label: "Sprint planning", when: describeRitualStates(planning) },
      { label: "Scrum", when: describeRitualStates(scrum) },
    ];
    jobs = recent;
    jobCounts = counts;
    briefProjects = planning.filter((state) => state.state === "launch_brief").map((state) => state.project);
    planningWait = Object.fromEntries(
      planning.filter((state) => state.state === "analysis" || state.state === "waiting" || state.state === "launch_brief")
        .map((state) => [state.project, describeRitualState(state)]),
    );
  }
  // #178: offer to declare a war room while none is live.
  // After one ends, its parking lot lists the P2 work set aside (chunk 4).
  let warRoomTargets: string[] | null = null;
  let parkingLot: ParkingLotData | null = null;
  try {
    const live = await getLiveWarRoom(db, tenant.tenant_id);
    if (!live) {
      [warRoomTargets, parkingLot] = await Promise.all([
        warRoomProjects(db, tenant.tenant_id, tenant.founder),
        getParkingLot(db, tenant.tenant_id).catch((err) => {
          console.error("war room: could not load the parking lot", err);
          return null;
        }),
      ]);
    }
  } catch (err) {
    console.error("war room: could not load the declare form", err);
  }
  return (
    <div className="relative flex min-h-screen flex-col">
      <main className="relative mx-auto w-full max-w-5xl flex-1 px-6 py-6">
        <div className="flex flex-col gap-6">
          {warRoomTargets && warRoomTargets.length > 0 && <DeclareWarRoomForm projects={warRoomTargets} />}
          {parkingLot && <ParkingLot lot={parkingLot} />}
          <CrewBoard data={data} meetings={meetings} />
          <LaunchBriefNotice projects={briefProjects} />
          <JobsPanel jobs={jobs} planningWait={planningWait} counts={jobCounts} />
        </div>
      </main>
    </div>
  );
}
