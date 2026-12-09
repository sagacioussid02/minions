import { listMeetings } from "@/lib/queries";
import { MeetingsList } from "@/components/meetings/MeetingsList";

export const dynamic = "force-dynamic";
export const metadata = {
  title: "Meetings — agents at work",
};

export default async function MeetingsPage() {
  // 7-day window. Picks up weekly planning meetings (staggered across
  // projects, so the most recent one for some projects is 3-5 days old)
  // and other sub-daily rituals. Older runs are archived (not shown).
  const meetings = await listMeetings({ windowMinutes: 7 * 24 * 60 });

  return (
    <div className="relative flex min-h-screen flex-col">
      <main className="flex-1 overflow-y-auto p-6">
        <MeetingsList meetings={meetings} />
      </main>
    </div>
  );
}
