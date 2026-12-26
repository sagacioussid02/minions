import { buildInfo, buildStampLabel } from "@/lib/build-info";

/**
 * The console footer (One Source of Truth PR 1): every /hq page carries
 * the build that served it — commit, build time, environment — so when
 * two loads disagree, the first question ("same build?") answers itself.
 * It also names the serving Vercel deployment and the host label of the
 * database that served the load (host only, never credentials), so
 * "which deployment and which database?" answers itself too.
 * Server-rendered from build-time env; no client JS, nothing to drift.
 * The DB host label is computed here on the server by `buildInfo()` and
 * reaches the page only as the final plain string in the label.
 */
export function BuildStamp() {
  const info = buildInfo();
  return (
    <footer className="border-t border-[var(--line)] px-5 py-3">
      <p
        className="text-[11px] text-[var(--text-muted)]"
        title={`commit ${info.commit}${info.builtAt ? ` · built ${info.builtAt}` : ""} · ${info.env} · deployment ${info.deploymentId} · db ${info.dbHost}`}
      >
        minions HQ · {buildStampLabel(info)}
      </p>
    </footer>
  );
}
