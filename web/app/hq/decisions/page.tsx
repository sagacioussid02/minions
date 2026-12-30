import { LaunchBriefNotice } from "@/components/home/LaunchBriefNotice";
import { tenantRitualStates } from "@/lib/job-queries";
import Link from "next/link";
import { CrewQuestions } from "@/components/decisions/CrewQuestions";
import { sql } from "@/lib/db";
import { approvalHref, listPendingApprovals, type ApprovalItem } from "@/lib/decisions-inbox";
import { countWords, waitingQuestionCounts } from "@/lib/questions-waiting";
import { getCurrentTenant } from "@/lib/tenant";

export const dynamic = "force-dynamic";
export const metadata = { title: "Decisions" };

/**
 * What your crew is waiting on you for (#287, part D): sprint approvals,
 * escalations, and questions — the product's core loop, in one place.
 * The platform operator's own questions live on the Operator page.
 */
export default async function DecisionsPage() {
  const tenant = await getCurrentTenant();
  const db = sql();
  const [approvals, planning, waiting] = await Promise.all([
    listPendingApprovals(db, tenant.tenant_id),
    tenant.founder ? [] : tenantRitualStates(db, tenant.tenant_id, "weekly_planning").catch(() => []),
    // #789: the same waiting count Home and the overlay show.
    waitingQuestionCounts(db, tenant.tenant_id).catch(() => null),
  ]);
  const briefProjects = planning.filter((s) => s.state === "launch_brief").map((s) => s.project);

  return (
    <main className="relative mx-auto w-full max-w-5xl px-4 py-4">
      <div className="flex flex-col gap-4">
        <div>
          <h1 className="text-lg font-semibold text-[var(--text-primary)]">Decisions</h1>
          <p className="text-sm text-[var(--text-muted)]">
            What your crew is waiting on you for.
          </p>
        </div>

        <LaunchBriefNotice projects={briefProjects} />
        <Approvals items={approvals} />

        {tenant.founder ? (
          <p className="rounded-xl border border-[var(--line)] p-4 text-sm text-[var(--text-muted)]">
            {waiting && countWords(waiting) ? `${countWords(waiting)}. ` : ""}
            Your crew&apos;s escalations and questions are on the{" "}
            <Link href="/admin#questions" className="text-[var(--accent)] hover:underline">
              Operator page
            </Link>
            .
          </p>
        ) : (
          <CrewQuestions />
        )}
      </div>
    </main>
  );
}

function Approvals({ items }: { items: ApprovalItem[] }) {
  const dossiers = items.filter((item) => item.type === "dossier_merge");
  const work = items.filter((item) => item.type !== "dossier_merge");
  return (
    <section id="approvals" aria-label="Approvals" data-count={items.length} className="scroll-mt-16 space-y-4">
      {dossiers.length > 0 && (
        <ApprovalGroup
          heading="Dossier merge approvals"
          detail="This only controls whether the dossier PR merges. The crew can draft a sprint while you decide."
          items={dossiers}
          action="Review dossier"
        />
      )}
      <ApprovalGroup
        heading="Sprint and work approvals"
        detail="Proposed work needs its own approval before execution."
        items={work}
        action="Review & approve"
      />
    </section>
  );
}

function ApprovalGroup({ heading, detail, items, action }: {
  heading: string;
  detail: string;
  items: ApprovalItem[];
  action: string;
}) {
  return (
    <div className={`rounded-xl border p-4 ${items.length ? "border-[var(--state-warn)]/50" : "border-[var(--line)]"}`}>
      <h2 className="flex items-center gap-2 text-xs uppercase tracking-wider text-[var(--text-muted)]">
        {heading}
        <span className="rounded bg-[var(--bg-surface)] px-1.5 font-mono text-[10px]">{items.length}</span>
      </h2>
      <p className="mb-3 mt-1 text-xs text-[var(--text-muted)]">{detail}</p>
      {items.length === 0 ? (
        <p className="text-sm text-[var(--text-muted)]">No work waiting on your approval.</p>
      ) : (
        <ul className="divide-y divide-[var(--line)]">
          {items.map((a) => (
            <li key={a.decision_id} className="flex flex-wrap items-center gap-2 py-2 text-sm">
              <span className="rounded bg-[var(--bg-canvas)] px-1.5 py-0.5 font-mono text-[10px] text-[var(--text-muted)]">
                {a.project}
              </span>
              {a.sprint_number !== null && (
                <span className="text-xs text-[var(--text-muted)]">Sprint {a.sprint_number}</span>
              )}
              <span className="min-w-0 flex-1 truncate text-[var(--text-primary)]" title={a.summary}>
                {a.summary}
              </span>
              <Link
                href={approvalHref(a)}
                className="shrink-0 rounded border border-[var(--accent)]/50 px-2 py-0.5 text-xs text-[var(--accent)] hover:bg-[var(--accent)]/10"
              >
                {action}
              </Link>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
