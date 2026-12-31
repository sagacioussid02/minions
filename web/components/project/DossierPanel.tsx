import Link from "next/link";
import { dossierSections, dossierState, linePieces, type ProjectDossier } from "@/lib/dossier";

function Line({ text, repo, sha }: { text: string; repo: string | null; sha: string }) {
  return (
    <>
      {linePieces(text, repo, sha).map((p, i) =>
        p.kind === "text" ? (
          <span key={i}>{p.text}</span>
        ) : p.kind === "code" ? (
          <code key={i} className="rounded bg-[var(--bg-elevated)] px-1 font-mono text-[12px]">
            {p.text}
          </code>
        ) : p.kind === "inferred" ? (
          <span key={i} className="text-xs italic text-[var(--text-muted)]">
            (inferred)
          </span>
        ) : p.href ? (
          <a key={i} href={p.href} className="font-mono text-[11px] text-[var(--accent)] hover:underline">
            {p.label}
          </a>
        ) : (
          <span key={i} className="font-mono text-[11px] text-[var(--text-muted)]">
            {p.label}
          </span>
        ),
      )}
    </>
  );
}

/**
 * The project's dossier (dossier-at-onboarding task 6): the one the crew
 * works from, by section with its citations, the state of its pull request
 * and the owner's answer, and the analysis run that wrote it.
 */
export function DossierPanel({ data }: { data: ProjectDossier }) {
  const { dossier, repo, ask } = data;
  const sections = dossier ? dossierSections(dossier.markdown) : [];
  return (
    <section
      aria-label="Dossier"
      data-dossier-status={dossier?.status ?? "none"}
      className="rounded-xl border border-[var(--line)] bg-[var(--bg-surface)]/60 p-4"
    >
      <h2 className="text-xs uppercase tracking-wider text-[var(--text-muted)]">Dossier</h2>
      <p className="mt-1 text-sm text-[var(--text-primary)]">
        {dossierState(dossier, ask, data.analysisStatus)}
      </p>
      <p className="mt-1 flex flex-wrap gap-3 text-xs">
        {dossier?.pr_url && (
          <a href={dossier.pr_url} className="text-[var(--accent)] hover:underline">
            Pull request{dossier.pr_number ? ` #${dossier.pr_number}` : ""}
          </a>
        )}
        {ask && (
          <Link href={`/hq/decisions/${ask.id}`} className="text-[var(--accent)] hover:underline">
            {ask.status === "pending" ? "Answer the crew" : "The decision"}
          </Link>
        )}
        {data.analysisRunId && (
          <Link href={`/hq/runs/${data.analysisRunId}`} className="text-[var(--accent)] hover:underline">
            The analysis run
          </Link>
        )}
      </p>
      {dossier && (
        <p className="mt-1 font-mono text-[10px] text-[var(--text-muted)]">
          {dossier.crew_version} · at {dossier.commit_sha.slice(0, 12)}
        </p>
      )}
      {sections.length > 0 && (
        <div className="mt-3 flex flex-col gap-1">
          {sections.map((s) => (
            <details key={s.title} className="rounded-md border border-[var(--line)] px-3 py-2">
              <summary className="cursor-pointer text-sm font-medium text-[var(--text-primary)]">
                {s.title}
              </summary>
              <div className="mt-2 flex flex-col gap-1 text-sm leading-relaxed text-[var(--text-primary)]">
                {s.body
                  .split("\n")
                  .filter((l) => l.trim() !== "")
                  .map((l, i) => {
                    const bullet = /^\s*[-*]\s+/.test(l);
                    const text = l.replace(/^\s*[-*]\s+/, "").replace(/^#+\s*/, "");
                    return (
                      <p key={i} className={bullet ? "pl-3 before:mr-1 before:content-['•']" : ""}>
                        <Line text={text} repo={repo} sha={dossier!.commit_sha} />
                      </p>
                    );
                  })}
              </div>
            </details>
          ))}
        </div>
      )}
    </section>
  );
}
