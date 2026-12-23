import { listMeetings } from "@/lib/queries";
import { MeetingsList } from "@/components/meetings/MeetingsList";
import { UpcomingRituals } from "@/components/meetings/UpcomingRituals";
import { sql } from "@/lib/db";
import { getCurrentTenant } from "@/lib/tenant";
import { loadUpcomingRituals } from "@/lib/upcoming-rituals";

export const dynamic = "force-dynamic";
export const metadata = {
  title: "Meetings — agents at work",
};

export default async function MeetingsPage() {
  // 7-day window. Picks up weekly planning meetings (staggered across
  // projects, so the most recent one for some projects is 3-5 days old)
  // and other sub-daily rituals. Older runs are archived (not shown).
  const [meetings, upcoming] = await Promise.all([
    listMeetings({ windowMinutes: 7 * 24 * 60 }),
    // #287: what happens next, not only what happened.
    getCurrentTenant().then((tenant) => loadUpcomingRituals(sql(), tenant)),
  ]);

  return (
    <div className="relative flex min-h-screen flex-col">
      <main className="flex-1 space-y-5 overflow-y-auto p-4">
        <UpcomingRituals rituals={upcoming} />
        <MeetingsList meetings={meetings} />
      </main>
    </div>
  );
}
