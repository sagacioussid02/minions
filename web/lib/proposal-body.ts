/**
 * The proposal body the owner reads when approving — from ONE frozen
 * source (#399).
 *
 * A sprint Decision stores two plan artefacts: the typed `structured_plan`
 * (what execution turns into tasks, and what the condensed Home/Decisions
 * cards list) and the `diff_or_plan` markdown (what the Sprint board's
 * expanded "View proposal" used to render). The #328 freeze preserves each
 * stored field independently, so nothing guaranteed the two artefacts
 * agree — and on Sprint 24 they did not: the expanded view showed items
 * (npm scripts, an .nvmrc, an admin area) that the structured plan the
 * crew would have executed never contained.
 *
 * The rule now: when a structured plan exists, the expanded body is
 * RENDERED FROM IT, with the same markdown shape the planner's own
 * `render_markdown` produces. Both views are then functions of the same
 * frozen artefact, so their item sets cannot diverge. The stored
 * `diff_or_plan` still contributes its planning-conversation preamble
 * (a fixed template recorded at proposal time, not plan content), and
 * remains the body verbatim for legacy decisions that carry no
 * structured plan.
 */
import type { SprintCard, StructuredSprintPlan } from "./schemas";
import WORDS from "./generated/project-settings-wording.json";

type ProposalCard = Pick<SprintCard, "structured_plan" | "diff_or_plan">;

type PlanSectionKey = "features" | "bugs" | "tech_debt" | "ops" | "docs";

const SECTIONS: Array<[PlanSectionKey, string]> = [
  ["features", "Features"],
  ["bugs", "Bugs"],
  ["tech_debt", "Tech Debt"],
  ["ops", "Ops"],
  ["docs", "Docs"],
];

/**
 * Render a structured plan to markdown, mirroring
 * `StructuredSprintPlan.render_markdown` in src/minions/models/sprint_plan.py
 * line for line, so the web shows exactly the body the planner produced
 * from this plan — never a second, independently stored copy.
 */
export function renderStructuredPlanMarkdown(plan: StructuredSprintPlan): string {
  const lines: string[] = [];
  lines.push(`**Sprint goal:** ${plan.goal}`.trim());
  if (plan.goal_source) lines.push(`_${WORDS.goal_source[plan.goal_source]}_`);
  lines.push("");
  for (const [key, label] of SECTIONS) {
    const items = plan[key];
    if (!Array.isArray(items) || items.length === 0) continue;
    lines.push(`### ${label} (${items.length})`);
    for (const item of items) {
      const owner = item.suggested_owner_role ? ` → ${item.suggested_owner_role}` : "";
      const priority = item.war_room_priority ? `${item.war_room_priority.toUpperCase()} ` : "";
      lines.push(`- ${priority}**${item.title}** [${item.estimated_effort}]${owner}`);
      if (item.rationale) lines.push(`  - _why_: ${item.rationale}`);
      if (item.acceptance_criteria) lines.push(`  - _done when_: ${item.acceptance_criteria}`);
    }
    lines.push("");
  }
  if (plan.risks.length > 0) {
    lines.push("### Risks");
    for (const risk of plan.risks) lines.push(`- ${risk}`);
    lines.push("");
  }
  if (plan.discussion.length > 0) {
    lines.push("### Discussion");
    for (const turn of plan.discussion) lines.push(`- ${turn}`);
    lines.push("");
  }
  return lines.join("\n").replace(/\s+$/, "") + "\n";
}

const CONVERSATION_HEADING = "## Planning conversation";

/**
 * The planning-conversation preamble of a stored `diff_or_plan`, if it
 * carries one. The planner prepends it (`_with_planning_conversation`):
 * a fixed template plus the repo-profile signals — provenance, not plan
 * content, so it may still be shown above the rendered plan.
 */
export function proposalConversation(diffOrPlan: string | null): string | null {
  if (!diffOrPlan || !diffOrPlan.startsWith(CONVERSATION_HEADING)) return null;
  const sep = diffOrPlan.indexOf("\n---\n");
  if (sep < 0) return null;
  const head = diffOrPlan.slice(0, sep).trim();
  return head === "" ? null : head;
}

/**
 * The one body for a proposal card: the conversation preamble (if any)
 * plus a body rendered from the frozen structured plan. Decisions with
 * no structured plan keep their stored markdown verbatim — it is the
 * only artefact they have, so it is still a single source.
 */
export function proposalBodyFor(card: ProposalCard): {
  conversation: string | null;
  body: string | null;
} {
  if (card.structured_plan) {
    return {
      conversation: proposalConversation(card.diff_or_plan),
      body: renderStructuredPlanMarkdown(card.structured_plan),
    };
  }
  return { conversation: null, body: card.diff_or_plan };
}
