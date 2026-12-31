import { baselineNote, baselinePoints, type Baseline } from "@/lib/baseline";
import {
  capped,
  emptyChangesLine,
  evidenceFor,
  inProgressPoints,
  numbersLine,
  summaryIsStale,
  type InProgressInput,
  type MergedPr,
  type ProjectNumbers,
  type Summary,
  type SummaryPoint,
} from "@/lib/what-changed";

/**
 * What changed on one project (project-direction A3): where it started, what
 * merged work changed, what is in progress, and the numbers. A few points,
 * each expanding to the PRs behind it. Sections that could not be read say so.
 */
export function WhatChanged({
  baseline,
  summary,
  merged,
  newestMergeAt,
  inProgress,
  numbers,
}: {
  baseline: Baseline | null;
  summary: Summary | null;
  merged: MergedPr[] | null;
  newestMergeAt: string | null;
  inProgress: InProgressInput | null;
  numbers: ProjectNumbers | null;
}) {
  const started = baseline ? baselinePoints(baseline.facts) : [];
  const note = baseline ? baselineNote(baseline) : null;
  const stale = summaryIsStale(summary, newestMergeAt);
  const functional = capped(summary?.functional);
  const nonFunctional = capped(summary?.non_functional);
  const nothingMerged = (merged?.length ?? 0) === 0;
  const progress = inProgress ? inProgressPoints(inProgress) : [];

  return (
    <section
      aria-label="What changed"
      className="flex flex-col gap-4 rounded-xl border border-[var(--line)] bg-[var(--bg-surface)]/60 p-4"
    >
      <h2 className="text-xs uppercase tracking-wider text-[var(--text-muted)]">What changed</h2>

      <Part title="When minions started">
        {started.length === 0 ? (
          <Muted>No starting snapshot was recorded for this project.</Muted>
        ) : (
          <>
            <Points items={started} />
            {note && <Muted>{note}</Muted>}
          </>
        )}
      </Part>

      {nothingMerged ? (
        <Part title="Changes">
          <Muted>{inProgress ? emptyChangesLine(inProgress) : "Nothing merged yet."}</Muted>
        </Part>
      ) : (
        <>
          {stale && (
            <p className="text-xs text-[var(--text-muted)]" data-summary-stale>
              Updating: newer merges aren&apos;t in these points yet.
            </p>
          )}
          {!summary ? (
            <Part title="Changes">
              <Muted>Work has merged; the crew hasn&apos;t written its summary yet.</Muted>
            </Part>
          ) : (
            <>
              <Part title="Functional changes">
                <EvidencePoints points={functional} merged={merged ?? []} empty="None yet." />
              </Part>
              <Part title="Non-functional changes">
                <EvidencePoints
                  points={nonFunctional}
                  merged={merged ?? []}
                  empty="None yet (tests, CI, docs, dependencies)."
                />
              </Part>
            </>
          )}
        </>
      )}

      {progress.length > 0 && (
        <Part title="In progress">
          <Points items={progress} />
        </Part>
      )}

      <p className="text-xs text-[var(--text-muted)]" data-numbers>
        {numbers ? numbersLine(numbers) : "Could not load this project's numbers."}
      </p>
    </section>
  );
}

function Part({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div>
      <h3 className="text-sm font-medium text-[var(--text-primary)]">{title}</h3>
      <div className="mt-1">{children}</div>
    </div>
  );
}

function Muted({ children }: { children: React.ReactNode }) {
  return <p className="text-sm text-[var(--text-muted)]">{children}</p>;
}

function Points({ items }: { items: string[] }) {
  return (
    <ul className="list-disc pl-5 text-sm text-[var(--text-primary)]">
      {items.map((t, n) => (
        <li key={n}>{t}</li>
      ))}
    </ul>
  );
}

function EvidencePoints({
  points,
  merged,
  empty,
}: {
  points: SummaryPoint[];
  merged: MergedPr[];
  empty: string;
}) {
  if (points.length === 0) return <Muted>{empty}</Muted>;
  return (
    <ul className="flex flex-col gap-1 text-sm">
      {points.map((p, n) => (
        <li key={n}>
          {/* Point text was written by a model or from PR titles: text only. */}
          <details className="group">
            <summary className="cursor-pointer list-none text-[var(--text-primary)] marker:hidden">
              <span aria-hidden className="mr-1 text-[var(--text-muted)] group-open:hidden">▸</span>
              <span aria-hidden className="mr-1 hidden text-[var(--text-muted)] group-open:inline">▾</span>
              {p.text}
            </summary>
            <ul className="mt-1 pl-5 text-xs text-[var(--text-muted)]">
              {evidenceFor(p, merged).map((pr) => (
                <li key={pr.number}>
                  {pr.url ? (
                    <a href={pr.url} className="text-[var(--accent)] hover:underline" rel="noreferrer" target="_blank">
                      PR #{pr.number}
                    </a>
                  ) : (
                    <span>PR #{pr.number}</span>
                  )}
                  {pr.merged_at ? ` · merged ${pr.merged_at.slice(0, 10)}` : ""}
                </li>
              ))}
            </ul>
          </details>
        </li>
      ))}
    </ul>
  );
}
