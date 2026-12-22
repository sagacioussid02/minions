"use client";

import { createContext, useContext } from "react";
import { VERDICT_LABEL, auditLine, type SprintAuditView } from "@/lib/sprint-audit";

const AuditsContext = createContext<Record<string, SprintAuditView>>({});

export function SprintAuditsProvider({
  audits,
  children,
}: {
  audits: Record<string, SprintAuditView>;
  children: React.ReactNode;
}) {
  return <AuditsContext.Provider value={audits}>{children}</AuditsContext.Provider>;
}

const TONE: Record<SprintAuditView["verdict"], string> = {
  valid: "border-[var(--green)]/50 text-[var(--green)]",
  thin: "border-[var(--amber)]/50 text-[var(--amber)]",
  invalid: "border-[var(--red)]/50 text-[var(--red)]",
};

/** The audit verdict of one sprint, with its reasons on expand. Nothing when unaudited. */
export function AuditChip({ decisionId, repoUrl }: { decisionId: string; repoUrl?: string | null }) {
  const audit = useContext(AuditsContext)[decisionId];
  if (!audit) return null;
  return <AuditDetails audit={audit} repoUrl={repoUrl} />;
}

export function AuditDetails({ audit, repoUrl }: { audit: SprintAuditView; repoUrl?: string | null }) {
  return (
    <details className="mt-1 text-[11px]">
      <summary
        className={`inline-flex cursor-pointer list-none rounded-full border px-2 py-0.5 font-medium ${TONE[audit.verdict]}`}
      >
        {VERDICT_LABEL[audit.verdict]}
      </summary>
      <div className="mt-1 flex flex-col gap-1 text-[var(--text-muted)]">
        <span>{auditLine(audit)}</span>
        {audit.reasons.map((r, i) => (
          <span key={i}>
            {r.text}
            {r.prs.length > 0 && (
              <>
                {" "}
                {r.prs.map((n, j) => (
                  <span key={n}>
                    {j > 0 && ", "}
                    {repoUrl ? (
                      <a className="hover:text-[var(--accent)] hover:underline" href={`${repoUrl}/pull/${n}`}>
                        #{n}
                      </a>
                    ) : (
                      `#${n}`
                    )}
                  </span>
                ))}
              </>
            )}
          </span>
        ))}
        <span>Judged from what each merged pull request changed, not from its description.</span>
      </div>
    </details>
  );
}
