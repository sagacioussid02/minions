import Link from "next/link";
import type { AwayDigest as Digest } from "@/lib/lively-home";

/**
 * "While you were away" (#347 Phase 1): what changed since the owner's last
 * visit, in one glance — PRs merged, things found, failures, what needs the
 * owner, site health, spend. Every number comes from digestSince() over the
 * same queries the detail pages use; each tile links to that page.
 *
 * The watermark is client-side (localStorage, per browser — there is no
 * server-side visit record), so the heading says exactly that. With no
 * watermark yet, the digest covers the last 24 hours and says so.
 */
export function AwayDigest({
  digest,
  firstVisit,
}: {
  digest: Digest;
  /** True when this browser had no stored watermark (24h fallback used). */
  firstVisit: boolean;
}) {
  const { health, spend } = digest;
  const spendPct = Math.min(100, Math.round(spend.fraction * 100));
  return (
    <section
      aria-label="While you were away"
      className="rounded-xl border border-[var(--line)] bg-[var(--bg-surface)] p-4"
    >
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <h2 className="text-base font-semibold tracking-tight text-[var(--text-primary)]">
          While you were away
        </h2>
        <span className="text-xs text-[var(--text-muted)]">
          {firstVisit
            ? "the last 24 hours — after this visit, this covers the time since you were last here on this device"
            : "since your last visit on this device"}
        </span>
        <span className="ml-auto text-xs tabular-nums text-[var(--text-muted)]">
          Spend this week{" "}
          <span className="font-medium text-[var(--text-primary)]">
            ${spend.weekUsd.toFixed(2)} of ${spend.capUsd.toFixed(0)}
          </span>
        </span>
      </div>
      <div
        className="mt-2 h-1.5 overflow-hidden rounded-full bg-[var(--line)]"
        role="img"
        aria-label={`Spend ${spendPct}% of the weekly cap`}
      >
        <div
          className="h-full rounded-full"
          style={{
            width: `${Math.max(spendPct, spend.weekUsd > 0 ? 2 : 0)}%`,
            backgroundColor:
              spend.fraction >= 0.9
                ? "var(--state-danger)"
                : spend.fraction >= 0.7
                  ? "var(--state-warn)"
                  : "var(--state-success)",
          }}
        />
      </div>
      <div className="mt-3 grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-5">
        <DigestTile
          href="/hq/prs"
          label="PRs merged"
          value={digest.prsMerged}
          empty="No PRs merged"
        />
        <DigestTile
          href="/hq#activity"
          label="Things found"
          value={digest.findings}
          empty="Nothing new found"
        />
        <DigestTile
          href="/hq/crew#jobs"
          label="Failures"
          value={digest.failures}
          empty="No failures"
          danger={digest.failures > 0}
        />
        <DigestTile
          href="/hq/decisions"
          label="Needs you"
          value={digest.needsYou}
          empty="Nothing needs you"
          urgent={digest.needsYou > 0}
        />
        <div className="flex min-w-0 flex-col gap-1 rounded-xl border border-[var(--line)] bg-[var(--bg-elevated)] p-3">
          <div className="text-[10px] font-medium uppercase tracking-wider text-[var(--text-muted)]">
            Site health
          </div>
          {health.total === 0 ? (
            <span className="text-sm text-[var(--text-muted)]">
              No site monitored yet.{" "}
              <Link href="/hq/sentry" className="text-[var(--accent)] hover:underline">
                How Sentry starts
              </Link>
            </span>
          ) : (
            <>
              <div className="text-sm text-[var(--text-primary)]">
                <span className="text-xl font-semibold tabular-nums">{health.verified}</span>
                <span className="text-[var(--text-muted)]"> of </span>
                <span className="text-xl font-semibold tabular-nums">{health.total}</span>
                <span className="text-[var(--text-muted)]"> checks verified</span>
              </div>
              <div className="text-xs text-[var(--text-muted)]">
                {health.failing > 0 && (
                  <span className="text-[var(--state-danger)]">{health.failing} failing · </span>
                )}
                {health.unverified > 0 && <span>{health.unverified} unverified · </span>}
                <Link href="/hq/sentry" className="text-[var(--accent)] hover:underline">
                  Sentry
                </Link>
              </div>
            </>
          )}
        </div>
      </div>
    </section>
  );
}

function DigestTile({
  href,
  label,
  value,
  empty,
  urgent = false,
  danger = false,
}: {
  href: string;
  label: string;
  value: number;
  empty: string;
  urgent?: boolean;
  danger?: boolean;
}) {
  const border = danger
    ? "border-[var(--state-danger)]/60"
    : urgent
      ? "border-[var(--accent)]/70"
      : "border-[var(--line)]";
  return (
    <Link
      href={href}
      className={`flex min-w-0 flex-col gap-1 rounded-xl border ${border} bg-[var(--bg-elevated)] p-3 transition-colors hover:border-[var(--accent)]`}
    >
      <div className="text-[10px] font-medium uppercase tracking-wider text-[var(--text-muted)]">
        {label}
      </div>
      {value > 0 ? (
        <div
          className={`text-xl font-semibold tabular-nums ${
            danger ? "text-[var(--state-danger)]" : "text-[var(--text-primary)]"
          }`}
        >
          {value}
        </div>
      ) : (
        <div className="text-sm text-[var(--text-muted)]">{empty}</div>
      )}
    </Link>
  );
}
