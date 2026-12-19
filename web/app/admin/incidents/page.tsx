import { redirect } from "next/navigation";
import { getCurrentTenant } from "@/lib/tenant";
import { sql } from "@/lib/db";
import {
  ago,
  readOpsHealth,
  sweepFreshness,
  watchdogFreshness,
  type Freshness,
  type IncidentSummary,
} from "@/lib/ops-health";

export const dynamic = "force-dynamic";
export const metadata = { title: "Incidents" };

const SEVERITY_TONE: Record<IncidentSummary["severity"], string> = {
  critical: "text-red-500",
  high: "text-orange-500",
  medium: "text-[var(--text-secondary)]",
};

function Dot({ f }: { f: Freshness }) {
  return (
    <span className={f.tone === "ok" ? "text-emerald-500" : "font-medium text-red-500"}>
      {f.tone === "ok" ? "●" : "▲"} {f.label}
    </span>
  );
}

export default async function IncidentsAdminPage() {
  const tenant = await getCurrentTenant();
  if (!tenant.founder) redirect("/hq");

  const now = new Date();
  const health = await readOpsHealth(sql(), now);
  const sweep = sweepFreshness(health.sweep, now);
  const watchdog = watchdogFreshness(health.watchdog, now);
  const open = health.incidents.filter((i) => i.status !== "resolved");
  const closed = health.incidents.filter((i) => i.status === "resolved");

  return (
    <div className="min-h-screen bg-[var(--bg-canvas)] p-6">
      <div className="mx-auto max-w-4xl space-y-6">
        <h1 className="text-2xl font-semibold tracking-tight text-[var(--text-primary)]">Incidents</h1>

        <section className="rounded-xl border border-[var(--line)] bg-[var(--bg-elevated)] p-5 text-sm">
          <h2 className="mb-3 font-medium text-[var(--text-primary)]">Who watches the watcher</h2>
          <dl className="grid grid-cols-[10rem_1fr] gap-y-2 text-[var(--text-secondary)]">
            <dt>Incident sweep</dt>
            <dd>
              <Dot f={sweep} />
              {health.sweep?.lastError && sweep.tone === "bad" && (
                <div className="mt-1 font-mono text-xs break-all">{health.sweep.lastError}</div>
              )}
            </dd>
            <dt>Hourly watchdog</dt>
            <dd>
              <Dot f={watchdog} />
              {health.watchdog?.outageStartedAt && (
                <div className="mt-1 text-red-500">
                  Outage open since {ago(health.watchdog.outageStartedAt, now)}:{" "}
                  {health.watchdog.outageReason}
                </div>
              )}
            </dd>
            <dt>Due, unclaimed jobs</dt>
            <dd>
              {health.overdue.count === 0 ? (
                <span className="text-emerald-500">● none waiting over 30 min</span>
              ) : (
                <span className="font-medium text-red-500">
                  ▲ {health.overdue.count} waiting, oldest due{" "}
                  {health.overdue.oldest ? ago(health.overdue.oldest, now) : "?"}
                </span>
              )}
            </dd>
          </dl>
        </section>

        <IncidentList title={`Open (${open.length})`} items={open} now={now} empty="Nothing open." />
        <IncidentList
          title="Resolved in the last 14 days"
          items={closed}
          now={now}
          empty="Nothing resolved recently."
        />
      </div>
    </div>
  );
}

function IncidentList({
  title,
  items,
  now,
  empty,
}: {
  title: string;
  items: IncidentSummary[];
  now: Date;
  empty: string;
}) {
  return (
    <section className="rounded-xl border border-[var(--line)] bg-[var(--bg-elevated)] p-5 text-sm">
      <h2 className="mb-3 font-medium text-[var(--text-primary)]">{title}</h2>
      {items.length === 0 ? (
        <p className="text-[var(--text-secondary)]">{empty}</p>
      ) : (
        <ul className="space-y-3">
          {items.map((i) => (
            <li
              key={i.id}
              id={`incident-${i.id}`}
              className="scroll-mt-6 border-t border-[var(--line)] pt-3 first:border-0 first:pt-0 target:rounded target:bg-[var(--accent)]/10"
            >
              <div className="flex flex-wrap items-baseline gap-x-3">
                <span className={`font-medium uppercase ${SEVERITY_TONE[i.severity]}`}>{i.severity}</span>
                {i.regression && <span className="text-red-500">regression</span>}
                <span className="text-[var(--text-secondary)]">
                  {i.status === "resolved" ? (i.resolution ?? "resolved") : i.status}
                </span>
              </div>
              <div className="mt-1 font-mono text-xs break-all text-[var(--text-primary)]">{i.summary}</div>
              {i.sample && (
                <div className="mt-1 font-mono text-xs break-all text-[var(--text-secondary)]">
                  <span className="text-[var(--text-muted)]">Latest error{i.projects ? ` (${i.projects})` : ""}: </span>
                  {i.sample}
                </div>
              )}
              <IncidentDiagnosis i={i} />
              <div className="mt-1 text-[var(--text-secondary)]">
                {i.occurrences} failure{i.occurrences === 1 ? "" : "s"} across {i.tenants} workspace
                {i.tenants === 1 ? "" : "s"} · first {ago(i.firstSeen, now)} · last {ago(i.lastSeen, now)}
              </div>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

const DIAGNOSIS_LABEL: Record<string, string> = {
  running: "Diagnosing now",
  done: "Diagnosed",
  needs_human: "Needs you",
  failed: "Diagnosis failed",
};

function IncidentDiagnosis({ i }: { i: IncidentSummary }) {
  const d = i.diagnosis;
  if (!d) return <div className="mt-1 text-xs text-[var(--text-muted)]">Not diagnosed yet.</div>;
  return (
    <div className="mt-2 rounded border border-[var(--line)] p-2 text-xs text-[var(--text-secondary)]">
      <span className="font-medium text-[var(--text-primary)]">{DIAGNOSIS_LABEL[d.state] ?? d.state}</span>
      {d.cause && <div className="mt-1">Cause: {d.cause}</div>}
      {d.fix && <div className="mt-1">Proposed fix: {d.fix}</div>}
      {d.state === "failed" && d.error && <div className="mt-1 font-mono break-all">{d.error}</div>}
      {i.fixState && (
        <div className="mt-1">
          Fix: {i.fixState}
          {i.fixPr ? ` (PR #${i.fixPr})` : ""}
        </div>
      )}
    </div>
  );
}
