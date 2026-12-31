import Link from "next/link";
import { sql } from "@/lib/db";
import { DossierAskButtons } from "@/components/decisions/DossierAskButtons";
import { LocalTime } from "@/components/time/LocalTime";
import { planItemsOf } from "@/lib/decisions-inbox";
import { dossierPrObservationMs, dossierPrStateLabel } from "@/lib/dossier";
import { dossierObservationVerified } from "@/lib/pr-verification";
import { DOSSIER_DECISION_LINE } from "@/lib/launch-state";
import { getCurrentTenant } from "@/lib/tenant";

export const dynamic = "force-dynamic";
export const metadata = { title: "Decision" };

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

type Row = {
  id: string;
  project: string;
  status: string;
  type: string | null;
  risk: string | null;
  sprint_number: number | null;
  summary: string;
  rationale: string | null;
  resolved_reason: string | null;
  created_at: Date | string;
  structured_plan: unknown;
  pr_url: string | null;
  dossier_pr_number: string | null;
  dossier_head: string | null;
  dossier_path: string | null;
  dossier_blocked: string | null;
  /** #534: the linked draft's GitHub observation, if any sync recorded one. */
  gh_pr_state: string | null;
  pr_synced_at: string | null;
  /** The linked draft's local lifecycle, and the project's manifest repo
   * the PR URL is verified against (#534 r2). */
  draft_status: string | null;
  project_repo: string | null;
};

/**
 * One decision, read-only (#410). Activity, evidence and the Home headline all
 * link here; those links used to point at a route that did not exist.
 * Approving still happens on the Sprint board.
 */
export default async function DecisionPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  const tenant = await getCurrentTenant();
  const db = sql();

  const rows = UUID.test(id)
    ? ((await db`
        SELECT id::text, project, status, type, risk, sprint_number,
               COALESCE(payload->>'summary', '(no summary)') AS summary,
               payload->>'rationale' AS rationale,
               payload->>'resolved_reason' AS resolved_reason,
               created_at,
               COALESCE(structured_plan, payload->'structured_plan') AS structured_plan,
               payload->>'pr_url' AS pr_url,
               payload->>'dossier_pr_number' AS dossier_pr_number,
               payload->>'dossier_head_sha' AS dossier_head,
               payload->>'dossier_target_path' AS dossier_path,
               payload->>'dossier_merge_blocked' AS dossier_blocked,
               ds.gh_pr_state, ds.pr_synced_at, ds.draft_status, ds.project_repo
        FROM decisions
        LEFT JOIN LATERAL (
          SELECT dd.payload->>'gh_pr_state' AS gh_pr_state,
                 dd.payload->>'last_synced_at' AS pr_synced_at,
                 dd.status AS draft_status,
                 tp.repo AS project_repo
          FROM dossier_drafts dd
          LEFT JOIN LATERAL (
            SELECT CASE WHEN COUNT(DISTINCT lower(NULLIF(t.manifest_json->'source'->>'repo', ''))) = 1
                        THEN MIN(NULLIF(t.manifest_json->'source'->>'repo', '')) END AS repo
            FROM tenant_projects t
            WHERE t.tenant_id = ${tenant.tenant_id}::uuid
              AND COALESCE(t.manifest_json->>'name', t.project) = decisions.project
          ) tp ON TRUE
          WHERE dd.tenant_id = ${tenant.tenant_id}::uuid
            AND dd.id::text = decisions.payload->>'dossier_draft_id'
            AND dd.project = decisions.project
            AND dd.pr_url = decisions.payload->>'pr_url'
            AND dd.pr_number::text = decisions.payload->>'dossier_pr_number'
          LIMIT 1
        ) ds ON TRUE
        WHERE tenant_id = ${tenant.tenant_id}::uuid AND id = ${id}::uuid
      `) as Row[])
    : [];
  const d = rows[0];

  if (!d) {
    return (
      <main className="mx-auto w-full max-w-3xl px-6 py-6">
        <h1 className="text-lg font-semibold text-[var(--text-primary)]">No decision found</h1>
        <p className="mt-2 text-sm text-[var(--text-muted)]">
          This workspace has no decision with that id. It may be a meeting record: those are on the{" "}
          <Link href="/hq/meetings" className="text-[var(--accent)] hover:underline">
            Meetings page
          </Link>
          . Otherwise see{" "}
          <Link href="/hq/decisions" className="text-[var(--accent)] hover:underline">
            Decisions
          </Link>{" "}
          or the{" "}
          <Link href="/hq/sprint" className="text-[var(--accent)] hover:underline">
            Sprint board
          </Link>
          .
        </p>
      </main>
    );
  }

  const tasks = (await db`
    SELECT title, status, pr_url FROM tasks
    WHERE tenant_id = ${tenant.tenant_id}::uuid AND decision_id = ${d.id}::uuid
    ORDER BY created_at
  `) as Array<{ title: string; status: string; pr_url: string | null }>;
  const run = ((await db`
    SELECT pr_url, payload->>'skip_reason' AS skip_reason
    FROM engineer_runs
    WHERE tenant_id = ${tenant.tenant_id}::uuid AND decision_id::text = ${d.id}
    LIMIT 1
  `) as Array<{ pr_url: string | null; skip_reason: string | null }>)[0];
  const items = planItemsOf(d.structured_plan);
  const created = d.created_at instanceof Date ? d.created_at.toISOString() : String(d.created_at);
  // #534 r2/r3: the linked draft's observation counts only with strict
  // provenance — a unique canonical manifest repo, and the ask URL's
  // canonical PR key on that repo with the very number the owner was
  // asked about. A missing or ambiguous repo, or a URL naming another
  // number, is unconfirmed, never evidence. The observation's stamp is
  // shown only when it is a real, past check time.
  const pinnedNumber =
    d.dossier_pr_number != null && /^\d+$/.test(d.dossier_pr_number)
      ? Number(d.dossier_pr_number)
      : null;
  const prVerified =
    d.type === "dossier_merge" && dossierObservationVerified(d.pr_url, d.project_repo, pinnedNumber);
  const ghState = prVerified ? d.gh_pr_state : null;
  const syncedAt = prVerified ? d.pr_synced_at : null;
  const checkedMs = dossierPrObservationMs(syncedAt);

  return (
    <main className="mx-auto w-full max-w-3xl px-6 py-6">
      <div className="flex flex-col gap-5">
        <div>
          <p className="text-xs text-[var(--text-muted)]">
            <Link href="/hq/decisions" className="hover:text-[var(--accent)]">
              Decisions
            </Link>{" "}
            / {d.project}
            {d.sprint_number !== null ? ` · Sprint ${d.sprint_number}` : ""}
          </p>
          <h1 className="mt-1 text-lg font-semibold text-[var(--text-primary)]">{d.summary}</h1>
          <p className="mt-1 text-xs text-[var(--text-muted)]" data-decision-status={d.status}>
            {d.status}
            {d.type ? ` · ${d.type}` : ""}
            {d.risk ? ` · ${d.risk} risk` : ""} · <LocalTime iso={created} variant="datetime" />
          </p>
          {d.resolved_reason && (
            <p className="mt-2 text-sm text-[var(--text-muted)]">{d.resolved_reason}</p>
          )}
        </div>

        {/* #534: a dossier ask's stored rationale is ask-time text, not a
            live state claim — the dossier section below carries the
            observed state instead, so the rationale is not rendered for
            dossier_merge decisions. */}
        {d.type !== "dossier_merge" && d.rationale && (
          <p className="text-sm text-[var(--text-primary)]">{d.rationale}</p>
        )}

        {d.type === "dossier_merge" ? (
          <section aria-label="Dossier pull request" className="flex flex-col gap-2 text-sm">
            <p className="text-[var(--text-primary)]">
              {d.pr_url ? (
                <a href={d.pr_url} className="text-[var(--accent)] hover:underline">
                  Read the pull request
                </a>
              ) : (
                "The pull request link is missing."
              )}
              {d.dossier_path && (
                <>
                  {" "}
                  · changes <code className="font-mono text-[12px]">{d.dossier_path}</code> only
                </>
              )}
              {d.dossier_head && (
                <>
                  {" "}
                  · head <code className="font-mono text-[12px]">{d.dossier_head.slice(0, 12)}</code>
                </>
              )}
            </p>
            <p className="text-sm text-[var(--text-primary)]">
              {dossierPrStateLabel(ghState, syncedAt, Date.now(), prVerified ? d.draft_status : null)}
              {syncedAt && checkedMs !== null && (
                <>
                  {" "}
                  Last checked <LocalTime iso={syncedAt} variant="datetime" />.
                </>
              )}
            </p>
            <p className="text-xs text-[var(--text-muted)]">
              Approving records your answer; the crew merges it on its next pass, only if the head
              above is still the head. If anyone pushes to it first, nothing merges and you are
              asked again. Declining closes it; the crew still uses the dossier.
            </p>
            {d.status === "pending" && (
              <p className="text-xs text-[var(--text-muted)]">{DOSSIER_DECISION_LINE}</p>
            )}
            {d.dossier_blocked && (
              <p className="text-sm text-[var(--text-primary)]">Not merged: {d.dossier_blocked}</p>
            )}
            {d.status === "pending" && <DossierAskButtons id={d.id} />}
          </section>
        ) : (
        <>
        <section aria-label="Plan items">
          <h2 className="text-xs uppercase tracking-wider text-[var(--text-muted)]">
            Plan ({items.length})
          </h2>
          {items.length === 0 ? (
            <p className="mt-1 text-sm text-[var(--text-muted)]">This record has no plan items.</p>
          ) : (
            <ul className="mt-1 list-disc pl-5 text-sm text-[var(--text-primary)]">
              {items.map((i, n) => (
                <li key={n}>{i.title}</li>
              ))}
            </ul>
          )}
        </section>

        <section aria-label="Tasks" data-task-count={tasks.length}>
          <h2 className="text-xs uppercase tracking-wider text-[var(--text-muted)]">
            Tasks ({tasks.length})
          </h2>
          {tasks.length === 0 ? (
            <p className="mt-1 text-sm text-[var(--text-muted)]">
              {d.status === "approved" || d.status === "executed"
                ? "No tasks have been created from this plan yet."
                : "Tasks are created after the plan is approved."}
            </p>
          ) : (
            <ul className="mt-1 divide-y divide-[var(--line)] text-sm">
              {tasks.map((t, n) => (
                <li key={n} className="flex items-center gap-2 py-1.5">
                  <span className="min-w-0 flex-1 truncate text-[var(--text-primary)]">{t.title}</span>
                  <span className="font-mono text-[10px] text-[var(--text-muted)]">{t.status}</span>
                  {t.pr_url && (
                    <a href={t.pr_url} className="text-xs text-[var(--accent)] hover:underline">
                      PR
                    </a>
                  )}
                </li>
              ))}
            </ul>
          )}
        </section>

        <section aria-label="Engineer run" data-run={run ? "yes" : "no"}>
          <h2 className="text-xs uppercase tracking-wider text-[var(--text-muted)]">Engineer run</h2>
          <p className="mt-1 text-sm text-[var(--text-primary)]">
            {!run
              ? "No engineer run yet."
              : run.pr_url
                ? "A PR was opened."
                : `Stopped without opening a PR${run.skip_reason ? `: ${run.skip_reason}` : "."}`}
            {run?.pr_url && (
              <>
                {" "}
                <a href={run.pr_url} className="text-[var(--accent)] hover:underline">
                  Open it
                </a>
              </>
            )}
          </p>
        </section>

        </>
        )}

        {d.type !== "dossier_merge" && (
        <p className="text-xs text-[var(--text-muted)]">
          Approving and reviewing happen on the{" "}
          <Link href="/hq/sprint" className="text-[var(--accent)] hover:underline">
            Sprint board
          </Link>
          .
        </p>
        )}
      </div>
    </main>
  );
}
