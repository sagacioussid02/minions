import { isRecordedCrewApproved, listOpenPrs, openPrApprovalLine, openPrSummary, type OpenPr } from "@/lib/queries";

export const dynamic = "force-dynamic";

// The "Open PRs" counter in the sidebar, listed: what each PR is, how long it
// has been open, and what stands between it and a merge.
export default async function OpenPrsPage() {
  const prs = await listOpenPrs();
  const now = Date.now();
  // #169: the heading counts what the sidebar counts — PRs on the
  // project's own repo. PR 5 task 1 adds the existence half: rows no
  // sync has confirmed against GitHub don't count either. Unverified
  // references are still listed, marked.
  const { confirmedOpen: verified, unconfirmed: unverified } = openPrSummary(prs);

  return (
    <main className="min-h-screen p-4">
      <div className="mx-auto max-w-5xl space-y-4">
        <section>
          <h1 className="mb-1 text-lg font-semibold text-[var(--text-primary)]">
            Open PRs ({verified})
          </h1>
          <p className="text-sm text-[var(--text-muted)]">
            Pull requests last confirmed open on GitHub; stale observations are marked.
            {unverified > 0 &&
              ` ${unverified} more ${unverified === 1 ? "reference is" : "references are"} not confirmed open and not counted.`}
          </p>
          <p className="text-sm text-[var(--text-muted)]">
            {openPrApprovalLine(prs)}. Recheck GitHub before merging.
          </p>
        </section>
        {prs.length === 0 ? (
          <p className="text-sm text-[var(--text-secondary)]">No open PRs.</p>
        ) : (
          <ul className="space-y-3">
            {prs.map((pr) => (
              <PrRow key={pr.prUrl} pr={pr} now={now} />
            ))}
          </ul>
        )}
      </div>
    </main>
  );
}

function age(iso: string | null, now: number): string {
  if (!iso) return "unknown";
  const days = Math.floor((now - new Date(iso).getTime()) / 86_400_000);
  if (days < 1) return "today";
  return days === 1 ? "1 day" : `${days} days`;
}

function PrRow({ pr, now }: { pr: OpenPr; now: number }) {
  const stale = pr.openedAt !== null && now - new Date(pr.openedAt).getTime() > 14 * 86_400_000;
  const unverified = pr.unverifiedReason !== null;
  return (
    <li
      data-pr-verified={unverified ? "false" : "true"}
      className="rounded-xl border border-[var(--line)] bg-[var(--bg-elevated)] p-4 text-sm"
    >
      <div className="flex flex-wrap items-baseline gap-x-3">
        {unverified ? (
          // #169: never present an unverified reference as a real, clickable PR.
          <span className="font-medium text-[var(--text-muted)] line-through decoration-[var(--line)]">
            {pr.project} #{pr.prNumber ?? "?"}
          </span>
        ) : (
          <a
            href={pr.prUrl}
            target="_blank"
            rel="noopener noreferrer"
            className="font-medium text-[var(--text-primary)] underline-offset-2 hover:underline"
          >
            {pr.project} #{pr.prNumber ?? "?"}
          </a>
        )}
        {unverified && (
          <span className="rounded bg-[var(--state-warn)]/15 px-1.5 py-0.5 text-[10px] font-medium uppercase tracking-wider text-[var(--state-warn)]">
            Unverified
          </span>
        )}
        {pr.kind === "dossier" && (
          <span className="rounded bg-[var(--surface-1)] px-1.5 py-0.5 text-[10px] font-medium uppercase tracking-wider text-[var(--text-secondary)]">
            Dossier
          </span>
        )}
        {pr.kind === "dossier" && pr.approvalState === "waiting" && (
          <span className="rounded bg-[var(--state-warn)]/15 px-1.5 py-0.5 text-[10px] font-medium uppercase tracking-wider text-[var(--state-warn)]">
            Waiting for your approval
          </span>
        )}
        <span className={stale ? "text-amber-500" : "text-[var(--text-muted)]"}>
          {pr.syncConfirmed ? "open " + age(pr.openedAt, now) : "open state unconfirmed"}
        </span>
      </div>
      {pr.title ? (
        <div className="mt-1 text-[var(--text-secondary)]">{pr.title}</div>
      ) : (
        <div className="mt-1 italic text-[var(--text-muted)]">Not synced yet</div>
      )}
      <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-[var(--text-muted)]">
        {pr.reviewStatus && <span>review: {pr.reviewStatus === "crew_approved" ? isRecordedCrewApproved(pr) ? "crew-approved (recorded)" : "crew-approved (reference not counted)" : pr.reviewStatus}</span>}
        {pr.kind === "implementation" && pr.reviewStatus === "crew_approved" && (
          <span>{pr.freshReviewEvidence ? "Matching reviewed head and recent recorded green checks" : "Current readiness unconfirmed"}</span>
        )}
        {pr.ci && <span>CI: {pr.ci}</span>}
        {pr.branch && <span className="font-mono">{pr.branch}</span>}
        {/* PR 5 task 1: GitHub's own review/check state, distinct from
            the crew's local review workflow above. "No review yet" is
            only truthful once a sync has actually read GitHub. */}
        {pr.syncConfirmed && pr.kind !== "dossier" &&
          (pr.githubReview ? (
            <span>GitHub review: {pr.githubReview.replace("_", " ")}</span>
          ) : (
            <span>No review yet</span>
          ))}
        {pr.githubChecks && <span>GitHub checks: {pr.githubChecks}</span>}
        {pr.lastSyncedAt && <span>last synced: {age(pr.lastSyncedAt, now)}</span>}
      </div>
      {!pr.syncConfirmed && (
        <div className="mt-2 text-xs text-[var(--state-warn)]">
          Not confirmed by sync — no sync has verified this PR exists on GitHub, so it
          isn&apos;t counted as an open PR.
        </div>
      )}
      {pr.syncConfirmed && pr.syncStale && (
        <div className="mt-2 text-xs text-[var(--state-warn)]">
          Sync is stale — this state is older than the freshness bound and may no longer
          match GitHub.
        </div>
      )}
      {pr.syncError && (
        <div className="mt-2 text-xs text-[var(--state-warn)]">Sync: {pr.syncError}</div>
      )}
      {unverified && (
        <div className="mt-2 text-xs text-[var(--state-warn)]">
          This reference {pr.unverifiedReason}. It isn&apos;t counted as an open PR.{" "}
          <span className="break-all font-mono text-[var(--text-muted)]">{pr.prUrl}</span>
        </div>
      )}
      {pr.kind === "dossier" && pr.approvalState === "waiting" && pr.decisionId && (
        <div className="mt-2 text-xs">
          <a
            href={`/hq/decisions/${pr.decisionId}`}
            className="text-[var(--text-secondary)] underline-offset-2 hover:underline"
          >
            Review the dossier decision
          </a>{" "}
          — approving merges this PR as it stands; declining closes it.
        </div>
      )}
      {pr.kind === "dossier" && pr.approvalState === "approved" && (
        <div className="mt-2 text-xs text-[var(--text-muted)]">
          You approved this dossier; the crew merges it on its next pass.
        </div>
      )}
      {pr.kind === "dossier" && pr.approvalState === "declined" && (
        <div className="mt-2 text-xs text-[var(--text-muted)]">
          You declined this dossier; the crew will close the pull request.
        </div>
      )}
      {pr.blockedReason && (
        <div className="mt-2 text-xs text-amber-500">Not merging: {pr.blockedReason}</div>
      )}
    </li>
  );
}
