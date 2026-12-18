import Link from "next/link";
import { loadRun } from "@/lib/runs";
import {
  ago,
  eventLine,
  failureKindLine,
  isStalled,
  nowLine,
  stateLabel,
  type RunRow,
} from "@/lib/run-view";
import { getCurrentTenant } from "@/lib/tenant";

export const dynamic = "force-dynamic";
export const metadata = { title: "Run" };

/**
 * One run (run-records D6): where it sits (parent chain and children), what
 * happened (events), what went wrong (failure), attempts and cost. No ETAs.
 */
export default async function RunPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  const tenant = await getCurrentTenant();
  let detail: Awaited<ReturnType<typeof loadRun>> = null;
  let unreadable = false;
  try {
    detail = await loadRun(tenant.tenant_id, decodeURIComponent(id));
  } catch {
    unreadable = true;
  }

  if (!detail) {
    return (
      <main className="mx-auto w-full max-w-3xl px-6 py-6">
        <h1 className="text-lg font-semibold text-[var(--text-primary)]">
          {unreadable ? "This run could not be read" : "No run found"}
        </h1>
        <p className="mt-2 text-sm text-[var(--text-muted)]">
          {unreadable
            ? "The run records could not be read right now. Try again in a moment."
            : "This workspace has no run with that id."}{" "}
          <Link href="/hq" className="text-[var(--accent)] hover:underline">
            Home
          </Link>
        </p>
      </main>
    );
  }

  const { run, parents, children, events, cost_usd } = detail;
  const now = Date.now();
  const live = run.state === "queued" || run.state === "running" || run.state === "waiting";

  return (
    <main className="mx-auto w-full max-w-3xl px-6 py-6">
      <div className="flex flex-col gap-5">
        <div>
          <p className="text-xs text-[var(--text-muted)]">
            <Link href="/hq" className="hover:text-[var(--accent)]">
              Home
            </Link>
            {run.project && (
              <>
                {" / "}
                <Link
                  href={`/hq/projects/${encodeURIComponent(run.project)}`}
                  className="hover:text-[var(--accent)]"
                >
                  {run.project}
                </Link>
              </>
            )}
            {parents.map((p) => (
              <span key={p.id}>
                {" / "}
                <Link href={`/hq/runs/${p.id}`} className="hover:text-[var(--accent)]">
                  {p.title}
                </Link>
              </span>
            ))}
          </p>
          <h1 className="mt-1 text-lg font-semibold text-[var(--text-primary)]">{run.title}</h1>
          <p className="mt-1 text-sm text-[var(--text-muted)]">
            {stateLabel(run.state)}
            {run.actor && ` · ${run.actor}`}
            {run.attempts > 1 && ` · attempt ${run.attempts}`}
            {` · $${cost_usd.toFixed(2)} spent`}
          </p>
          {live && (
            <p className={`mt-1 text-sm ${isStalled(run, now) ? "text-[var(--red)]" : "text-[var(--text-primary)]"}`}>
              {nowLine(run, now).text}
            </p>
          )}
          {!live && run.finished_at && (
            <p className="mt-1 text-xs text-[var(--text-muted)]">Finished {ago(run.finished_at, now)} ago</p>
          )}
        </div>

        {run.failure && (
          <Card title="What went wrong">
            <p className="text-sm text-[var(--text-primary)]">
              At <span className="font-medium">{run.failure.step}</span>: {run.failure.summary}
            </p>
            <p className="mt-1 text-xs text-[var(--text-muted)]">{failureKindLine(run.failure.kind)}</p>
            {run.failure.evidence && (
              <pre className="mt-2 max-h-64 overflow-auto whitespace-pre-wrap rounded-md bg-[var(--bg-canvas)] p-2 text-xs text-[var(--text-muted)]">
                {run.failure.evidence}
              </pre>
            )}
          </Card>
        )}

        <Card title="What happened">
          {events.length === 0 ? (
            <p className="text-sm text-[var(--text-muted)]">Nothing recorded yet.</p>
          ) : (
            <ol className="flex flex-col gap-1">
              {events.map((e) => (
                <li key={e.id} className="text-sm text-[var(--text-primary)]">
                  <span className="mr-2 text-xs text-[var(--text-muted)]">
                    {new Date(e.at).toISOString().slice(0, 16).replace("T", " ")}
                  </span>
                  {eventLine(e)}
                </li>
              ))}
            </ol>
          )}
        </Card>

        {children.length > 0 && (
          <Card title="Inside this run">
            <RunList runs={children} now={now} />
          </Card>
        )}
      </div>
    </main>
  );
}

function Card({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="flex flex-col gap-2 rounded-xl border border-[var(--line)] bg-[var(--bg-surface)]/60 p-4">
      <h2 className="text-xs uppercase tracking-wider text-[var(--text-muted)]">{title}</h2>
      {children}
    </section>
  );
}

function RunList({ runs, now }: { runs: RunRow[]; now: number }) {
  return (
    <ul className="flex flex-col gap-1">
      {runs.map((r) => (
        <li key={r.id} className="text-sm">
          <Link href={`/hq/runs/${r.id}`} className="text-[var(--text-primary)] hover:text-[var(--accent)]">
            {r.title}
          </Link>
          <span className="text-[var(--text-muted)]">
            {" · "}
            {r.state === "queued" || r.state === "running" || r.state === "waiting"
              ? nowLine(r, now).text
              : stateLabel(r.state)}
          </span>
        </li>
      ))}
    </ul>
  );
}
