import {
  decisionLine,
  leadLine,
  ownerTouchesLine,
  type SprintLeadView,
} from "@/lib/sprint-lead";

/**
 * The current sprint's crew-lead record, displayed from the latest
 * `sprint_lead` record the Python sweep wrote (crew-lead-loop D1),
 * beside the floor line. Display only: commitment, decisions, owner
 * touches and the close assessment are the record's, never recomputed.
 */
export function LeadLine({ lead }: { lead: SprintLeadView }) {
  return (
    <div className="mt-2 flex flex-col gap-1 border-t border-[var(--line)] pt-2 text-[11px]">
      <span className="font-medium text-[var(--text-primary)]">Crew lead — product owner</span>
      <span className="text-[var(--text-muted)]">{leadLine(lead)}</span>
      <span className="text-[var(--text-muted)]">{ownerTouchesLine(lead)}</span>
      {lead.decisions.length > 0 && (
        <ul className="flex flex-col gap-0.5 text-[var(--text-muted)]">
          {lead.decisions.map((d, i) => (
            <li key={`${d.kind}-${i}`}>Decision: {decisionLine(d)}</li>
          ))}
        </ul>
      )}
      {lead.sprint_review && (
        <span className="text-[var(--text-muted)]">
          Sprint review: {lead.sprint_review === "answered" ? "answered by the owner" : "still open"}
        </span>
      )}
      {lead.close_assessment && (
        <span className="text-[var(--text-muted)]">Close: {lead.close_assessment}</span>
      )}
    </div>
  );
}
