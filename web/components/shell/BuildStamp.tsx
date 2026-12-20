import { buildInfo, buildStampLabel } from "@/lib/build-info";

/**
 * The console footer (One Source of Truth PR 1): every /hq page carries
 * the build that served it — commit, build time, environment — so when
 * two loads disagree, the first question ("same build?") answers itself.
 * Server-rendered from build-time env; no client JS, nothing to drift.
 */
export function BuildStamp() {
  const info = buildInfo();
  return (
    <footer className="border-t border-[var(--line)] px-5 py-3">
      <p
        className="text-[11px] text-[var(--text-muted)]"
        title={`commit ${info.commit}${info.builtAt ? ` · built ${info.builtAt}` : ""} · ${info.env}`}
      >
        minions HQ · {buildStampLabel(info)}
      </p>
    </footer>
  );
}
