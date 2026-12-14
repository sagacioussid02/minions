import Link from "next/link";
import { clip } from "@/components/home/NeedsYouStrip";
import { approvalHref, type ApprovalItem } from "@/lib/decisions-inbox";
import type { ProjectGuidance } from "@/lib/lively-home";

/**
 * "Your instructions" (#347 Phase 1): the owner's own words, next to what
 * the crew is currently asking to do — so drift is visible before approval.
 *
 * Honest scope: plan items carry no provenance in the data (nothing records
 * whether an item came from this guidance or from the crew's own findings),
 * so this card does NOT tag items as instruction-driven or crew-found. It
 * shows the two side by side and says so. Tagging needs a planner-side
 * field; tracked on #347.
 */
export function InstructionsCard({
  projects,
  pending,
}: {
  /** Projects with guidance actually written (instructedProjects()). */
  projects: ProjectGuidance[];
  /** The pending approvals, from listPendingApprovals — the plan awaiting OK. */
  pending: ApprovalItem[];
}) {
  if (projects.length === 0 && pending.length === 0) return null;
  return (
    <section
      aria-label="Your instructions"
      className="rounded-xl border border-[var(--line)] bg-[var(--bg-surface)] p-4"
    >
      <div className="flex flex-wrap items-baseline gap-x-3">
        <h2 className="text-base font-semibold tracking-tight text-[var(--text-primary)]">
          Your instructions
        </h2>
        <span className="text-xs text-[var(--text-muted)]">
          Guidance applies to future plans until you change it — edit it in
          &ldquo;Direct your crew&rdquo;, in the sidebar.
        </span>
      </div>
      {projects.length === 0 ? (
        <p className="mt-2 text-sm text-[var(--text-muted)]">
          You haven&apos;t given your crew standing instructions yet. Add them in
          &ldquo;Direct your crew&rdquo; and future plans will be shaped by them.
        </p>
      ) : (
        <ul className="mt-3 flex flex-col gap-3">
          {projects.map((p) => (
            <li key={p.project}>
              <div className="text-xs font-medium uppercase tracking-wider text-[var(--text-muted)]">
                {p.name}
              </div>
              <blockquote className="mt-1 whitespace-pre-wrap border-l-2 border-[var(--accent)] pl-3 text-sm text-[var(--text-primary)]">
                {p.guidance.trim()}
              </blockquote>
            </li>
          ))}
        </ul>
      )}
      {pending.length > 0 && (
        <div className="mt-4 border-t border-[var(--line)] pt-3">
          <div className="text-xs font-medium uppercase tracking-wider text-[var(--text-muted)]">
            Waiting for your OK now
          </div>
          <ul className="mt-2 flex flex-col gap-1.5">
            {pending.slice(0, 5).map((a) => (
              <li key={a.decision_id} className="text-sm">
                <Link href={approvalHref(a)} className="text-[var(--text-primary)] hover:text-[var(--accent)]">
                  {clip(a.summary, 140)}
                </Link>{" "}
                <span className="text-xs text-[var(--text-muted)]">{a.project}</span>
              </li>
            ))}
          </ul>
          {pending.length > 5 && (
            <div className="mt-1 text-xs text-[var(--text-muted)]">
              <Link href="/hq/decisions" className="hover:text-[var(--accent)]">
                +{pending.length - 5} more on Decisions
              </Link>
            </div>
          )}
          <p className="mt-2 text-xs text-[var(--text-muted)]">
            Items aren&apos;t tagged by origin yet — nothing records whether a
            proposal came from your instructions or the crew&apos;s own
            findings, so this card shows the two side by side instead of
            guessing.
          </p>
        </div>
      )}
    </section>
  );
}
