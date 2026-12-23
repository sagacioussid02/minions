import Link from "next/link";
import { notFound } from "next/navigation";
import {
  getAgentProfile,
  listAgentWork,
  listActiveAgents,
  listSeatReviews,
  listTasksForProject,
} from "@/lib/queries";
import { RosterDetail } from "@/components/roster/RosterDetail";
import { ReviewLearningPanel } from "@/components/roster/ReviewLearningPanel";
import { seatLearning } from "@/lib/review-learning";

export const dynamic = "force-dynamic";

export default async function RosterDetailPage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id: rawId } = await params;
  const id = decodeURIComponent(rawId);
  const agents = await listActiveAgents();
  const agent = agents.find((a) => a.id === id);
  if (!agent) {
    notFound();
  }

  // Tasks where this agent is the owner. We pull the project's full task
  // list (cheap) and filter client-side rather than building a per-owner
  // query — owner-indexed retrieval can come later if the volume grows.
  const tasks = agent.project
    ? (await listTasksForProject(agent.project)).filter(
        (t) => t.owner_agent_id === id
      )
    : [];

  const profile = await getAgentProfile(id);
  const work = await listAgentWork(id);
  // engineer-learning D3: only engineers write PRs that crew reviews.
  const learning =
    agent.role === "engineer"
      ? await listSeatReviews(id).then(seatLearning, () => null)
      : undefined;

  return (
    <div className="relative flex min-h-screen flex-col">
      <nav aria-label="Breadcrumb" className="flex items-center gap-2 border-b border-[var(--line)] px-6 py-2 text-xs">
        <div className="flex items-center gap-3">
          <Link
            href="/hq/roster"
            className="text-xs text-[var(--text-muted)] hover:text-[var(--text-primary)]"
          >
            roster
          </Link>
          <span className="text-xs text-[var(--text-muted)]">
            /{agent.display_name ?? agent.role}
          </span>
        </div>
      </nav>
      <main className="relative flex-1 px-6 py-6">
        <RosterDetail agent={agent} tasks={tasks} profile={profile} work={work} />
        {learning !== undefined && <ReviewLearningPanel seats={learning} />}
      </main>
    </div>
  );
}
