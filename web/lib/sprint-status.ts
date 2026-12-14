/**
 * The sprint card's one state line (#293).
 *
 * A card's state comes from exactly two sources: the Decision's own status
 * (pending / approved / executed / rejected / timed_out) and, once executed,
 * its PR's synced state. Nothing cached alongside either is consulted, so
 * the line cannot disagree with the Decision the owner actually resolved —
 * the failure this fixes is a card reading "NEEDS OPERATOR" / "Approval
 * required" for a sprint whose Decision was executed and whose PR merged.
 *
 * The same module owns the render-time cleanup of the proposal body: the
 * planner writes an "approval required" closing section into the proposal
 * markdown before anyone has decided. While the Decision is pending that
 * section is accurate and stays; once the Decision is resolved it is stale
 * text contradicting the state line, so it is dropped at render time. The
 * stored body is never mutated.
 */
import type { SprintCard } from "./schemas";

type StatusCard = Pick<
  SprintCard,
  "decision_status" | "resolved_at" | "pr_state" | "pr_number"
> &
  Partial<Pick<SprintCard, "resolved_reason">>;

function shortDate(iso: string | null): string | null {
  if (!iso) return null;
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return null;
  return d.toLocaleDateString("en-US", { month: "short", day: "numeric" });
}

/** "Approved by you on Dec 9 · PR #7 merged" — the card's real state. */
export function decisionStatusLine(card: StatusCard): string {
  const when = shortDate(card.resolved_at);
  const approved = when ? `Approved by you on ${when}` : "Approved by you";
  const pr = card.pr_number ? `PR #${card.pr_number}` : "The PR";
  switch (card.decision_status) {
    case "pending":
      return "Waiting for your approval";
    case "approved":
      return approved;
    case "executed":
      if (card.pr_state === "merged") return `${approved} · ${pr} merged`;
      if (card.pr_state === "closed") return `${approved} · ${pr} closed without merging`;
      if (card.pr_state === "open") return `${approved} · ${pr} opened`;
      return `${approved} · executed`;
    case "rejected": {
      // #260: the reason the owner gave is part of the record.
      const line = when ? `Rejected by you on ${when}` : "Rejected by you";
      const reason = card.resolved_reason?.trim();
      return reason ? `${line} · “${reason}”` : line;
    }
    case "timed_out":
      return "Timed out waiting for approval";
    default:
      return approved;
  }
}

const APPROVAL_PLEA =
  /requires?\s+(operator\s+)?approval|approval\s+is\s+required|approval\s+required|confirm\s+approval\s+to\s+proceed|please\s+confirm\s+approval/i;

/**
 * Drop the proposal body's "approval required" section once the Decision is
 * no longer pending. Paragraph-granular: a block that pleads for approval is
 * removed whole; every other block is kept verbatim. Returns null when the
 * body was nothing but the plea, so the caller can hide the empty block.
 */
export function stripApprovalSection(
  text: string | null,
  decisionStatus: string,
): string | null {
  if (!text) return text;
  if (decisionStatus === "pending") return text;
  const paragraphs = text.split(/\n\s*\n/);
  const kept = paragraphs.filter((p) => !APPROVAL_PLEA.test(p));
  if (kept.length === paragraphs.length) return text;
  const out = kept.join("\n\n").trim();
  return out === "" ? null : out;
}
