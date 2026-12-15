import Link from "next/link";
import { clip } from "@/components/home/NeedsYouStrip";
import { approvalHref, type ApprovalItem } from "@/lib/decisions-inbox";
import type { ProjectGuidance } from "@/lib/lively-home";

/**
 * "Your instructions" (#347 Phase 1; provenance tags Phase 2): the owner's
 * own words, next to what the crew is currently asking to do — so drift is
 * visible before approval.
 *
 * Since Phase 2 the planner stamps each plan item's origin
 * (PlanItem.origin): "instruction" when the item directly carries out this
 * guidance, "crew" when the crew proposed it from its own findings. The
 * card renders the stamp as a tag and never infers one: items from plans
 * written before the stamp (or unstamped by the planner) show no tag, and
 * the footnote says which world the owner is looking at.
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
  const anyTagged = pending.some((a) => a.plan_items.some((i) => i.origin !== null));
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
                {a.plan_items.length > 0 && (
                  <ul className="mb-1 mt-1 flex flex-col gap-1">
                    {a.plan_items.slice(0, 6).map((item, i) => (
                      <li key={i} className="flex items-baseline gap-2 text-[13px] text-[var(--text-muted)]">
                        <span className="min-w-0 truncate">{item.title}</span>
                        {item.origin === "instruction" && (
                          <span className="shrink-0 rounded bg-[var(--accent)]/15 px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wider text-[var(--accent)]">
                            your instruction
                          </span>
                        )}
                        {item.origin === "crew" && (
                          <span className="shrink-0 rounded bg-[var(--bg-elevated)] px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wider text-[var(--text-muted)]">
                            crew found
                          </span>
                        )}
                      </li>
                    ))}
                    {a.plan_items.length > 6 && (
                      <li className="text-xs text-[var(--text-muted)]">
                        +{a.plan_items.length - 6} more items — full plan on the Sprint board
                      </li>
                    )}
                  </ul>
                )}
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
          {anyTagged ? (
            <p className="mt-2 text-xs text-[var(--text-muted)]">
              Tags are the planner&apos;s own stamp, written when the proposal
              was made: &ldquo;your instruction&rdquo; means the item directly
              carries out your guidance above; &ldquo;crew found&rdquo; means
              the crew proposed it from its own findings. Untagged items come
              from plans written before the stamp existed.
            </p>
          ) : (
            <p className="mt-2 text-xs text-[var(--text-muted)]">
              Items aren&apos;t tagged by origin yet — these plans were written
              before the planner stamped where each item came from, so this
              card shows guidance and proposals side by side instead of
              guessing.
            </p>
          )}
        </div>
      )}
    </section>
  );
}
