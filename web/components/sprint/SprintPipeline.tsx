"use client";

import type { SprintCard } from "@/lib/schemas";
import { decisionStatusLine } from "@/lib/sprint-status";
import {
  PIPELINE_STAGES,
  groupPipeline,
  type PipelineStage,
} from "@/lib/sprint-pipeline";

/**
 * The pipeline view of the Sprint page (#347 Phase 4, from the Lively Home
 * mock): the same cards the board shows, placed by the stage each sprint's
 * own record has reached. Counts are always visible, empty stages say so,
 * and a sprint whose engineer run stopped without opening a PR sits in the
 * Blocked strip below the grid — with its reason on the card — instead of
 * wearing a stage it never reached. Placement is lib/sprint-pipeline.ts;
 * this component only renders it.
 */

const STAGE_COLOR: Record<PipelineStage, string> = {
  proposed: "var(--violet)",
  approved: "var(--teal)",
  building: "#f59e0b",
  pr_opened: "var(--accent)",
  in_review: "var(--amber)",
  merged: "var(--green)",
};

function StageCard({ card }: { card: SprintCard }) {
  return (
    <li className="rounded-xl border border-[var(--line)] bg-[var(--bg-surface)] p-3 shadow-[var(--shadow)]">
      <div className="chrome-sans flex items-baseline justify-between gap-2 text-[10px] font-medium uppercase tracking-wider text-[var(--text-muted)]">
        <span className="min-w-0 truncate">{card.project}</span>
        {card.sprint_number !== null && <span>Sprint {card.sprint_number}</span>}
      </div>
      <p className="mt-1 text-sm leading-snug text-[var(--text-primary)]">{card.summary}</p>
      <p className="mt-1 text-xs text-[var(--text-muted)]">{decisionStatusLine(card)}</p>
      {card.pr_url && (
        <a
          href={card.pr_url}
          target="_blank"
          rel="noreferrer"
          className="chrome-sans mt-1 inline-block text-xs font-medium text-[var(--accent)] hover:text-[var(--accent-strong)] hover:underline"
        >
          {card.pr_number ? `PR #${card.pr_number}` : "Pull request"} ↗
        </a>
      )}
    </li>
  );
}

export function SprintPipeline({ cards }: { cards: SprintCard[] }) {
  const { stages, blocked, unplaced } = groupPipeline(cards);
  return (
    <section
      aria-label="Sprint pipeline"
      className="rounded-2xl border border-[var(--line)] bg-[var(--bg-surface)] p-5 shadow-[var(--shadow)]"
    >
      <p className="eyebrow">Sprint pipeline</p>
      <h2 className="mt-1 text-xl font-semibold tracking-tight text-[var(--text-primary)]">
        Pipeline — where every item actually is
      </h2>

      <div className="mt-4 grid grid-cols-1 gap-3 md:grid-cols-2 lg:grid-cols-3">
        {PIPELINE_STAGES.map(({ stage, label, empty }) => {
          const color = STAGE_COLOR[stage];
          const items = stages[stage];
          return (
            <div
              key={stage}
              data-pipeline-stage={stage}
              className="rounded-xl bg-[var(--bg2)] p-3"
              style={{ borderTop: `3px solid ${color}` }}
            >
              <div className="chrome-sans flex items-center gap-2">
                <span
                  className="inline-block h-2 w-2 shrink-0 rounded-full"
                  style={{ backgroundColor: color }}
                  aria-hidden
                />
                <span className="text-xs font-semibold uppercase tracking-wider text-[var(--text-primary)]">
                  {label}
                </span>
                <span
                  data-stage-count={stage}
                  className="ml-auto rounded-full bg-[var(--bg-surface)] px-2 py-0.5 font-mono text-xs text-[var(--text-muted)]"
                >
                  {items.length}
                </span>
              </div>
              {items.length === 0 ? (
                <p className="mt-3 rounded-lg border border-dashed border-[var(--line-strong)] px-3 py-2 text-xs leading-relaxed text-[var(--text-muted)]">
                  {empty}
                </p>
              ) : (
                <ul className="mt-3 flex flex-col gap-2">
                  {items.map((card) => (
                    <StageCard key={card.decision_id} card={card} />
                  ))}
                </ul>
              )}
            </div>
          );
        })}
      </div>

      {blocked.length > 0 && (
        <div
          data-pipeline-blocked
          className="mt-3 rounded-xl bg-[var(--red-bg)] p-3"
          style={{ borderTop: "3px solid var(--red)" }}
        >
          <div className="chrome-sans flex items-center gap-2">
            <span
              className="inline-block h-2 w-2 shrink-0 rounded-full"
              style={{ backgroundColor: "var(--red)" }}
              aria-hidden
            />
            <span className="text-xs font-semibold uppercase tracking-wider text-[var(--red)]">
              Blocked
            </span>
            <span className="ml-auto rounded-full bg-[var(--bg-surface)] px-2 py-0.5 font-mono text-xs text-[var(--red)]">
              {blocked.length}
            </span>
          </div>
          <ul className="mt-3 flex flex-col gap-2">
            {blocked.map(({ card, reason }) => (
              <li
                key={card.decision_id}
                className="rounded-xl border border-[var(--red)]/30 bg-[var(--bg-surface)] p-3 shadow-[var(--shadow)]"
              >
                <div className="chrome-sans flex items-baseline justify-between gap-2 text-[10px] font-medium uppercase tracking-wider text-[var(--text-muted)]">
                  <span className="min-w-0 truncate">{card.project}</span>
                  {card.sprint_number !== null && <span>Sprint {card.sprint_number}</span>}
                </div>
                <p className="mt-1 text-sm leading-snug text-[var(--text-primary)]">{card.summary}</p>
                <p className="mt-1 text-xs font-medium text-[var(--red)]">{reason}</p>
              </li>
            ))}
          </ul>
        </div>
      )}

      {unplaced.length > 0 && (
        <p data-pipeline-unplaced className="mt-3 text-xs text-[var(--text-muted)]">
          {unplaced.length} sprint{unplaced.length === 1 ? "" : "s"} not in the pipeline —
          rejected, expired, or closed without merging. They are still on the Swimlane and
          Board views.
        </p>
      )}
    </section>
  );
}
