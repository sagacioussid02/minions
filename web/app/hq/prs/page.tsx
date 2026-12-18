import { listOpenPrs, type OpenPr } from "@/lib/queries";

export const dynamic = "force-dynamic";

// The "Open PRs" counter in the sidebar, listed: what each PR is, how long it
// has been open, and what stands between it and a merge.
export default async function OpenPrsPage() {
  const prs = await listOpenPrs();
  const now = Date.now();
  // #169: the heading counts what the sidebar counts — PRs on the
  // project's own repo. Unverified references are still listed, marked.
  const verified = prs.filter((pr) => pr.unverifiedReason === null).length;
  const unverified = prs.length - verified;

  return (
    <main className="min-h-screen p-6">
      <div className="mx-auto max-w-5xl space-y-4">
        <section>
          <h1 className="mb-1 text-lg font-semibold text-[var(--text-primary)]">
            Open PRs ({verified})
          </h1>
          <p className="text-sm text-[var(--text-muted)]">
            Pull requests the crew opened that haven&apos;t merged or closed yet.
            {unverified > 0 &&
              ` ${unverified} more ${unverified === 1 ? "reference doesn't" : "references don't"} point at the project's repo and ${unverified === 1 ? "is" : "are"} not counted.`}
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
        <span className={stale ? "text-amber-500" : "text-[var(--text-muted)]"}>
          open {age(pr.openedAt, now)}
        </span>
      </div>
      {pr.title && <div className="mt-1 text-[var(--text-secondary)]">{pr.title}</div>}
      <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-[var(--text-muted)]">
        {pr.reviewStatus && <span>review: {pr.reviewStatus}</span>}
        {pr.ci && <span>CI: {pr.ci}</span>}
        {pr.branch && <span className="font-mono">{pr.branch}</span>}
      </div>
      {unverified && (
        <div className="mt-2 text-xs text-[var(--state-warn)]">
          This reference {pr.unverifiedReason}. It isn&apos;t counted as an open PR.{" "}
          <span className="break-all font-mono text-[var(--text-muted)]">{pr.prUrl}</span>
        </div>
      )}
      {pr.blockedReason && (
        <div className="mt-2 text-xs text-amber-500">Not merging: {pr.blockedReason}</div>
      )}
    </li>
  );
}
