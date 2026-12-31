/**
 * Shared zod schemas for the operator console API.
 *
 * Every route handler validates its response against one of these. Client
 * components import the inferred TS types — server and browser see the
 * exact same shape.
 */

import { z } from "zod";

// ---------- Agents ----------

export const AgentStateSchema = z.object({
  id: z.string(), // e.g. "engineer@AaaG#2"
  display_name: z.string().nullable(),
  role: z.string(),
  role_tier: z.enum(["executive", "engineering", "audit", "specialist"]),
  project: z.string().nullable(), // null for shared executives
  tier: z.string(), // model tier — opus/sonnet/haiku
  seats: z.number().int().positive(), // Number of seats for this role on this floor.
  last_event_at: z.string().datetime().nullable(),
  last_event: z.string().nullable(),
  last_error: z.string().nullable(),
  last_output: z.string().nullable(),
  last_decision_id: z.string().nullable(),
  in_flight: z.boolean(),
  errored: z.boolean(),
  cost_today_usd: z.number(),
  // Live presence (openspec/changes/live-presence-and-capacity): the single
  // precedence-ranked answer to "what is this agent doing right now" —
  // running > blocked > reviewing > assigned > available. Mirrors
  // src/minions/presence.py's Presence.status/detail on the Python side.
  status: z.enum(["running", "blocked", "reviewing", "assigned", "available"]),
  detail: z.string().nullable(),
  recent_events: z.array(
    z.object({
      ts: z.string().datetime(),
      event: z.string(),
      sentence: z.string(),
      // #335: the finding / next step / error, and how many rows the line
      // stands for (check-ins fold together). Optional for older snapshots.
      detail: z.string().nullable().optional(),
      count: z.number().int().positive().optional(),
      decision_label: z.string().nullable().optional(),
      decision_id: z.string().nullable(),
      decision_summary: z.string().nullable(),
      pr_url: z.string().nullable(),
    })
  ),
  // Active crew assignment, populated when this agent appears in a
  // `crew_started` event (last 10 min) with no matching `crew_finished` /
  // `crew_failed`. Lets the Floor say "Engineer is working on
  // 'Fix CI failure'" instead of just "in_flight = true".
  live_run: z
    .object({
      run_id: z.string(),
      crew: z.string(),
      project: z.string().nullable(),
      decision_id: z.string().nullable(),
      decision_summary: z.string().nullable(),
      started_at: z.string().datetime(),
    })
    .nullable(),
});
export type AgentState = z.infer<typeof AgentStateSchema>;

// ---------- Agent profile (persistent identity) ----------

export const AgentStatsSchema = z.object({
  prs_opened: z.number(),
  prs_merged: z.number(),
  reviews_received: z.number(),
  blockers_hit: z.number(),
  last_active_at: z.string().nullable(),
});
export type AgentStats = z.infer<typeof AgentStatsSchema>;

export const AgentProfileSchema = z.object({
  agent_id: z.string(),
  role: z.string(),
  display_name: z.string().nullable(),
  persona: z.string(),
  joined_sprint: z.number().nullable(),
  specialties: z.array(z.string()),
  stats: AgentStatsSchema,
  updated_at: z.string(),
});
export type AgentProfile = z.infer<typeof AgentProfileSchema>;

// ---------- Work items ----------

export const WorkItemStageSchema = z.enum([
  "idea",
  "proposed",
  "awaiting_you",
  "approved",
  "coding",
  "ci",
  "review",
  "merged",
]);
export type WorkItemStage = z.infer<typeof WorkItemStageSchema>;

export const WorkItemSchema = z.object({
  decision_id: z.string(),
  project: z.string(),
  summary: z.string(),
  risk: z.enum(["low", "medium", "high"]),
  stage: WorkItemStageSchema,
  pr_url: z.string().nullable(),
  pr_number: z.number().nullable(),
  ci_conclusion: z.string().nullable(),
  stage_since: z.string().datetime(),
  stalled: z.boolean(),
});
export type WorkItem = z.infer<typeof WorkItemSchema>;

// ---------- Activity events ----------

export const ActivityEventSchema = z.object({
  id: z.number(),
  ts: z.string().datetime(),
  event: z.string(),
  project: z.string().nullable(),
  role: z.string().nullable(),
  decision_id: z.string().nullable(),
  decision_summary: z.string().nullable(),
  crew: z.string().nullable(),
  run_id: z.string().nullable(),
  error: z.string().nullable(),
  payload: z.record(z.string(), z.unknown()).nullable(),
  // RCA-2 R4: for job_dead/job_retrying rows, when a later job of the same
  // kind and project first succeeded (the #415 recovery rule) — the row is
  // history, not a current failure. Absent on producers that don't compute
  // it (lib/queries.ts listRecentEvents does).
  recovered_at: z.string().datetime().nullable().optional(),
});
export type ActivityEvent = z.infer<typeof ActivityEventSchema>;

// ---------- Cost ----------

export const CostSummarySchema = z.object({
  today_usd: z.number(),
  week_to_date_usd: z.number(),
  lifetime_usd: z.number(),
  // #790: no project recorded; separate from the no-run dimension.
  unattributed_usd: z.number(),
  no_run_usd: z.number(),
  project_no_run_usd: z.number(),
  other_project_usd: z.number(),
  // PR 5 task 5: null = no manifest budget set (honest absence; the
  // env/hardcoded weekly-cap fallbacks are gone).
  week_cap_usd: z.number().nullable(),
  fraction_of_week_cap: z.number().nullable(),
  sandbox_limits: z.array(z.object({
    project: z.string(),
    // null: more than one project row shares this name, so the aggregate
    // is not compared with one project's limit (#772 follow-up, Dot #784).
    limit_usd: z.number().nullable(),
    shared_projects: z.number().int().positive().optional(),
    recorded_spend_usd: z.number(),
  }).refine(
    // Dot #784 r2: a shared name never carries a numeric limit, and a
    // missing limit always says why (a known count above 1).
    (l) => (l.shared_projects !== undefined && l.shared_projects > 1)
      ? l.limit_usd === null
      : l.limit_usd !== null,
    { message: "sandbox line: a shared name has no limit; a single project has one" },
  )),
  // #772: what the ledger proves for this scope at this cutoff. Only
  // "recorded" may render a dollar figure; the rest render their state.
  ledger: z.object({
    status: z.enum(["recorded", "no_activity", "unverified", "missing"]),
    effective_rows: z.number().int().nonnegative(),
    raw_rows: z.number().int().nonnegative(),
    run_count: z.number().int().nonnegative(),
    work_evidence: z.number().int().nonnegative(),
    paid_evidence: z.number().int().nonnegative(),
    source_at: z.string().datetime(),
  }),
  // #772: who served this answer. Present on live reads (/api/cost and
  // Home's server render); Replay renders without it.
  provenance: z.object({
    deployment_id: z.string(),
    env: z.string(),
    commit: z.string(),
    db_label: z.string(),
    tenant_fp: z.string().regex(/^[0-9a-f]{12}$/),
    request_id: z.string(),
    source_at: z.string().datetime(),
    ledger_rows: z.number().int().nonnegative(),
  }).optional(),
}).superRefine((v, ctx) => {
  // #772: provenance describes this answer or it is refused. Its source
  // time and row count must be the ledger's own.
  const p = v.provenance;
  if (!p) return;
  if (Date.parse(p.source_at) !== Date.parse(v.ledger.source_at)) {
    ctx.addIssue({ code: "custom", path: ["provenance", "source_at"], message: "provenance does not match the ledger read" });
  }
  if (p.ledger_rows !== v.ledger.effective_rows) {
    ctx.addIssue({ code: "custom", path: ["provenance", "ledger_rows"], message: "provenance does not match the ledger read" });
  }
});
export type CostSummary = z.infer<typeof CostSummarySchema>;

// ---------- Questions ----------

export const QuestionSchema = z.object({
  id: z.string(),
  project: z.string(),
  asker_role: z.string(),
  asker_agent_id: z.string(),
  // project-direction C: the asker's roster name, why they ask, and what the
  // crew assumes without an answer. Optional: old rows and other readers lack them.
  asker_display_name: z.string().nullable().optional(),
  target_role: z.string(),
  question: z.string(),
  context: z.string().nullable(),
  why: z.string().nullable().optional(),
  default_answer: z.string().nullable().optional(),
  // project-direction B3: a direction meeting's question; its default becomes
  // an assumption at the deadline instead of a PO decision.
  direction_id: z.string().nullable().optional(),
  related_decision_id: z.string().nullable(),
  related_pr_url: z.string().nullable(),
  // PR 5 task 4: the reference (repo + number) stored on the question,
  // and the CURRENT live view resolved at read from the owning records
  // — never a fact copied into the question's payload. When the
  // reference can't be resolved, related_reference_unavailable says so
  // explicitly instead of the display falling back to a stale copy.
  related_pr_repo: z.string().nullable().optional(),
  related_pr_number: z.number().nullable().optional(),
  related_pr_state: z.string().nullable().optional(),
  related_pr_title: z.string().nullable().optional(),
  related_decision_status: z.string().nullable().optional(),
  related_reference_unavailable: z.boolean().optional(),
  status: z.enum(["open", "answered", "escalated", "cancelled", "asked", "dropped", "decided"]),
  // #789: merge_pr is a merge request waiting on the owner, counted apart from
  // questions. Optional: other readers and old fixtures lack it.
  kind: z.string().nullable().optional(),
  /** A waiting row's place in the one priority; continue after it (#804). */
  cursor: z.string().optional(),
  created_at: z.string().datetime(),
  escalated_at: z.string().datetime().nullable(),
  // question-deadlines D1: the clock, set once the PO asks the owner.
  decide_at: z.string().datetime().nullable().optional(),
  risk: z.enum(["low", "medium", "high"]).nullable().optional(),
  authority: z.enum(["po", "cto", "owner"]).nullable().optional(),
  dropped_reason: z.string().nullable().optional(),
  // D5, D5b: the crew's decision (answering overrides it) and the CTO's note.
  decision: z.string().nullable().optional(),
  decided_by: z.string().nullable().optional(),
  recommendation: z.string().nullable().optional(),
  // D7: how many reminders went out, and the judged meeting's record.
  nudges_sent: z.number().optional(),
  meeting_run_id: z.string().nullable().optional(),
});
export type Question = z.infer<typeof QuestionSchema>;

// ---------- Hero event (newest meaningful) ----------

/**
 * The single most attention-worthy recent event. Powers the page hero strip.
 * Falls back to ``null`` when there are no meaningful events at all.
 */
export const HeroEventSchema = z
  .object({
    ts: z.string().datetime(),
    event: z.string(),
    project: z.string().nullable(),
    role: z.string().nullable(),
    role_tier: z.enum(["executive", "engineering", "audit", "specialist"]),
    sentence: z.string(),
    deep_link_href: z.string().nullable(),
    deep_link_label: z.string().nullable(),
    avatar_seed: z.string(),
    // Set for an incident, for the founder only (lib/incident-brief.ts).
    incident: z
      .object({
        title: z.string(),
        state: z.string(),
        tone: z.enum(["danger", "warn", "ok"]),
        needsYou: z.boolean(),
        when: z.string(),
        affected: z.string(),
        owner: z.string(),
        next: z.string(),
        action: z.object({ label: z.string(), href: z.string() }).nullable(),
        raw: z.string(),
      })
      .optional(),
  })
  .nullable();
export type HeroEvent = z.infer<typeof HeroEventSchema>;

// ---------- Sprint Board ----------

export const SprintColumnSchema = z.enum([
  "backlog",
  "awaiting_you",
  "approved",
  "in_progress",
  "review",
  "done",
]);
export type SprintColumn = z.infer<typeof SprintColumnSchema>;

export const SprintWindowSchema = z.enum([
  "this_week",
  "last_week",
  "last_30d",
  "last_90d",
  "all",
]);
export type SprintWindow = z.infer<typeof SprintWindowSchema>;

export const SprintReviewStatusSchema = z.enum([
  "not_started",
  "ci_running",
  "changes_requested",
  "fix_queued",
  "crew_reviewing",
  "crew_approved",
  "needs_operator",
  "merged",
  "superseded",
  "closed",
  // #260: a proposal the owner rejected, or one that expired unanswered.
  // Closed states: listed under "Show unshipped", never on the default board.
  "rejected",
  "timed_out",
]);
export type SprintReviewStatus = z.infer<typeof SprintReviewStatusSchema>;

export const SprintReviewerSchema = z.object({
  role: z.string(),
  label: z.string(),
  // "not_run": the PR reached a terminal state before this reviewer acted, so
  // there is no result to show (never "approved" by default).
  status: z.enum(["waiting", "reviewing", "approved", "changes_requested", "blocked", "not_run"]),
  detail: z.string(),
});
export type SprintReviewer = z.infer<typeof SprintReviewerSchema>;

// PlanItem is recursive via `subtasks` — zod's `z.lazy` handles the cycle.
// Mirrors `src/minions/models/sprint_plan.py` (Phase B of openspec/
// enriched-sprint-planning).
export type PlanItem = {
  title: string;
  rationale: string;
  acceptance_criteria: string;
  estimated_effort: "xs" | "s" | "m" | "l" | "xl";
  suggested_owner_role: string | null;
  subtasks: PlanItem[];
  // War Room mode (#178): the item's relation to the declared outcome.
  war_room_priority: "p0" | "p1" | "p2" | null;
  // Provenance (#347 Phase 2): the planner's stamp — "instruction" when
  // the item directly carries out the owner's standing guidance, "crew"
  // when the crew proposed it. null = the plan predates the stamp; the UI
  // shows no tag rather than guessing.
  origin: "instruction" | "crew" | null;
  // Project direction (project-direction B5): the milestone the item serves;
  // null = off-roadmap, or a plan made before any direction existed.
  milestone: string | null;
};
export const PlanItemSchema: z.ZodType<PlanItem> = z.lazy(() =>
  z.object({
    title: z.string(),
    rationale: z.string().optional().default(""),
    acceptance_criteria: z.string().optional().default(""),
    estimated_effort: z.enum(["xs", "s", "m", "l", "xl"]).optional().default("m"),
    suggested_owner_role: z.string().nullable().optional().transform((v) => v ?? null),
    subtasks: z.array(PlanItemSchema).optional().default([]),
    war_room_priority: z
      .enum(["p0", "p1", "p2"])
      .nullable()
      .optional()
      .catch(null)
      .transform((v) => v ?? null),
    origin: z
      .enum(["instruction", "crew"])
      .nullable()
      .optional()
      .catch(null)
      .transform((v) => v ?? null),
    milestone: z
      .string()
      .nullable()
      .optional()
      .catch(null)
      .transform((v) => (v && v.trim() ? v.trim() : null)),
  }),
);

export const StructuredSprintPlanSchema = z.object({
  goal: z.string(),
  features: z.array(PlanItemSchema).optional().default([]),
  bugs: z.array(PlanItemSchema).optional().default([]),
  tech_debt: z.array(PlanItemSchema).optional().default([]),
  ops: z.array(PlanItemSchema).optional().default([]),
  docs: z.array(PlanItemSchema).optional().default([]),
  risks: z.array(z.string()).optional().default([]),
  // Meeting minutes from the multi-voice debate (Phase A). Empty list
  // for legacy / fallback paths.
  discussion: z.array(z.string()).optional().default([]),
  // The direction version the plan was made against; null = none existed,
  // so "off-roadmap" means nothing for this plan.
  direction_version: z.number().nullable().optional().catch(null).transform((v) => v ?? null),
  // ten-sprint-plan D6: where the goal came from (null: the crew wrote it),
  // and the direction milestone the sprint serves ("" when none).
  goal_source: z
    .enum(["owner", "confirmed", "unconfirmed"])
    .nullable()
    .optional()
    .catch(null)
    .transform((v) => v ?? null),
  milestone: z.string().optional().catch("").transform((v) => v ?? ""),
});
export type StructuredSprintPlan = z.infer<typeof StructuredSprintPlanSchema>;

export const TaskSchema = z.object({
  id: z.string(),
  decision_id: z.string(),
  project: z.string(),
  sprint_number: z.number().nullable(),
  category: z.enum(["feature", "bug", "tech_debt", "ops", "docs"]),
  title: z.string(),
  description: z.string(),
  acceptance_criteria: z.string(),
  owner_role: z.string(),
  // owner_agent_id / owner_display_name may be null when the Task is
  // `unassigned` (Phase D — every eligible candidate at WIP cap; the
  // backlog sweep assigns later).
  owner_agent_id: z.string().nullable(),
  owner_display_name: z.string().nullable(),
  estimated_effort: z.enum(["xs", "s", "m", "l", "xl"]),
  status: z.enum([
    "unassigned",
    "queued",
    "in_progress",
    "review",
    "done",
    "blocked",
    "cancelled",
  ]),
  pr_url: z.string().nullable(),
  pr_number: z.number().nullable(),
  created_at: z.string().datetime(),
  updated_at: z.string().datetime(),
  completed_at: z.string().datetime().nullable(),
  // Catch-all populated by refinement (e.g. parent_plan_item for subtasks).
  payload: z.record(z.string(), z.unknown()).optional().default({}),
});
export type Task = z.infer<typeof TaskSchema>;

export const AgentMemorySchema = z.object({
  id: z.string(),
  agent_id: z.string(),
  sprint_number: z.number().nullable(),
  decision_id: z.string().nullable(),
  task_id: z.string().nullable(),
  pr_url: z.string().nullable(),
  event: z.string(),
  summary: z.string(),
  details: z.string().nullable(),
  created_at: z.string().datetime(),
  tier: z.enum(["hot", "cold"]),
});
export type AgentMemory = z.infer<typeof AgentMemorySchema>;

export const SprintCardSchema = z.object({
  decision_id: z.string(),
  project: z.string(),
  // The Decision's own status and when the owner resolved it (#293): with
  // pr_state these are the card's only state sources — no cached label.
  decision_status: z.string(),
  resolved_at: z.string().datetime().nullable(),
  // The reason recorded when the Decision was rejected or timed out (#260).
  resolved_reason: z.string().nullable(),
  pr_state: z.string().nullable(),
  column: SprintColumnSchema,
  type: z.string(),
  risk: z.enum(["low", "medium", "high"]),
  sprint_number: z.number().nullable(),
  structured_plan: StructuredSprintPlanSchema.nullable(),
  tasks: z.array(TaskSchema),
  priority: z.enum(["p1", "p2", "p3"]),
  expedited: z.boolean(),
  requested_by_role: z.string().nullable(),
  summary: z.string(),
  rationale: z.string().nullable(),
  diff_or_plan: z.string().nullable(),
  proposer_role: z.string().nullable(),
  proposer_display_name: z.string().nullable(),
  avatar_seed: z.string(),
  pr_url: z.string().nullable(),
  pr_number: z.number().nullable(),
  ci_conclusion: z.string().nullable(),
  // When the PR sweep last looked at CI for this PR. Old means the status above is old.
  ci_checked_at: z.string().nullable().default(null),
  age_minutes: z.number(),
  // Set when the owner could not be notified of this pending proposal (#226):
  // the card says so, because the owner may only find it by looking.
  notification_error: z.string().nullable().default(null),
  // Why the last PR sync couldn't refresh this card's PR (#233): its state may
  // be stale, so the card says so instead of looking current.
  sync_error: z.string().nullable().default(null),
  // The latest execute job this Decision's approval queued (#227): the card
  // shows what the engineer run is waiting on, from the queue itself.
  execution_job: z
    .object({
      status: z.enum(["pending", "running", "succeeded", "dead"]),
      run_at: z.string(),
      attempts: z.number(),
      last_error: z.string().nullable(),
    })
    .nullable()
    .default(null),
  // Outcome of the tenant engineer-run dispatch made at approval time
  // (#197). Null for the founder and for approvals made before it existed.
  engineer_dispatch: z
    .object({ status: z.enum(["dispatched", "failed"]), at: z.string() })
    .nullable(),
  // When the crew submitted this proposal (ISO). Fixed for a given
  // decision, so cards with similar plans stay distinguishable (#199).
  proposed_at: z.string(),
  stalled: z.boolean(),
  has_security_review: z.boolean(),
  has_devils_advocate: z.boolean(),
  // True iff this card is eligible for the auto-merge button.
  can_auto_merge: z.boolean(),
  review_status: SprintReviewStatusSchema,
  review_status_label: z.string(),
  crew_last_action: z.string(),
  reviewers: z.array(SprintReviewerSchema),
  iteration_count: z.number().int().nonnegative(),
  // Cached classification of the most recent owner-sweep retry trigger.
  // One of "ci_failure" | "merge_conflict" | "review_changes_requested",
  // or null when no retry has fired yet.
  last_failure_kind: z.string().nullable(),
  last_followup_at: z.string().datetime().nullable(),
  qa_review_posted_at: z.string().datetime().nullable(),
  operator_comment_posted: z.boolean(),
  merge_blocked_reason: z.string().nullable(),
  human_handoff_posted_at: z.string().datetime().nullable(),
  // GitHub's own review state (first-user test B3: the owner's "Request
  // changes" review was invisible to the board) and since when the PR has
  // waited on a repair, for the stall line in card-plan.ts.
  gh_review_state: z.string().nullable().default(null),
  gh_changes_requested_at: z.string().nullable().default(null),
  gh_changes_requested_commit: z.string().nullable().default(null),
  gh_head_sha: z.string().nullable().default(null),
  gh_review_event_at: z.string().nullable().default(null),
  last_synced_at: z.string().nullable().default(null),
  crew_changes_requested_at: z.string().nullable().default(null),
  repair: z
    .object({ status: z.enum(["queued", "ran"]), at: z.string() })
    .nullable()
    .default(null),
  // Live crew indicator — populated when an `activity_log.crew_started` event
  // for this decision_id has no matching `crew_finished`/`crew_failed` within
  // the last 10 minutes. Tells the operator "this card is being worked on
  // right now" instead of letting it sit stale in the Approved column.
  live_crew: z
    .object({
      crew: z.string(),
      started_at: z.string().datetime(),
      agents: z.array(z.string()),
      run_id: z.string(),
    })
    .nullable(),
});
export type SprintCard = z.infer<typeof SprintCardSchema>;

export const SprintBoardSchema = z.object({
  projects: z.array(z.string()), // for the tab strip; sorted
  cards: z.array(SprintCardSchema),
  // Pickup schedules differ by workspace: the founder rides the org repo's
  // Mon/Wed/Fri sweeps, tenants get a dispatch plus an hourly backstop (#201).
  viewer_is_founder: z.boolean(),
});
export type SprintBoard = z.infer<typeof SprintBoardSchema>;

// ---------- Agile cadence ----------

export const AgileArtifactSchema = z.object({
  id: z.string(),
  project: z.string(),
  ritual: z.enum(["scrum", "sprint_planning", "monthly_planning", "monthly_demo"]),
  summary: z.string(),
  blockers: z.array(z.string()),
  next_actions: z.array(z.string()),
  related_pr_urls: z.array(z.string()),
  created_at: z.string().datetime(),
});
export type AgileArtifact = z.infer<typeof AgileArtifactSchema>;

export const PMAnswerSchema = z.object({
  id: z.string(),
  project: z.string(),
  question: z.string(),
  answer: z.string(),
  citations: z.array(z.string()),
  escalated_to: z.string().nullable(),
  created_at: z.string().datetime(),
});
export type PMAnswer = z.infer<typeof PMAnswerSchema>;

export const AgilePanelSchema = z.object({
  projects: z.array(z.string()),
  artifacts: z.array(AgileArtifactSchema),
  pm_answers: z.array(PMAnswerSchema),
});
export type AgilePanel = z.infer<typeof AgilePanelSchema>;

// ---------- Crew transcripts ----------

export const CrewTranscriptMessageSchema = z.object({
  id: z.string(),
  run_id: z.string(),
  project: z.string(),
  crew: z.string(),
  agent_role: z.string(),
  agent_display_name: z.string().nullable(),
  sequence: z.number().int().nonnegative(),
  role_in_conversation: z.enum([
    "pitch",
    "rebuttal",
    "synthesis",
    "review",
    "task_output",
    "other",
  ]),
  content: z.string(),
  created_at: z.string().datetime(),
});
export type CrewTranscriptMessage = z.infer<typeof CrewTranscriptMessageSchema>;

// ---------- Meeting room (living-org-spaces Surface A) ----------

export const MeetingStatusSchema = z.enum(["in_progress", "completed", "failed"]);
export type MeetingStatus = z.infer<typeof MeetingStatusSchema>;

export const SeatPositionSchema = z.enum([
  "north",
  "northeast",
  "east",
  "southeast",
  "south",
  "southwest",
  "west",
  "northwest",
  "center",
]);
export type SeatPosition = z.infer<typeof SeatPositionSchema>;

export const SeatSchema = z.object({
  agent_role: z.string(),
  agent_display_name: z.string().nullable(),
  seat_position: SeatPositionSchema,
  // True when this seat owns the most recent turn in the meeting (within the
  // live window). Used to render the pulsing-halo speaker indicator.
  is_speaking_now: z.boolean(),
  // Most recent thing THIS seat said. Drives the chat-bubble that floats
  // above each agent at the round-table. null when this seat hasn't taken
  // a turn yet in the meeting.
  last_turn_preview: z.string().nullable(),
  last_turn_sequence: z.number().int().nullable(),
});
export type Seat = z.infer<typeof SeatSchema>;

export const MeetingTurnSchema = z.object({
  sequence: z.number().int().nonnegative(),
  agent_role: z.string(),
  agent_display_name: z.string().nullable(),
  role_in_conversation: z.enum([
    "pitch",
    "rebuttal",
    "synthesis",
    "review",
    "task_output",
    "other",
  ]),
  content_preview: z.string(), // truncated to ~3 lines for the summary panel
  content_full: z.string(), // full text for the transcript drawer
  created_at: z.string(),
});
export type MeetingTurn = z.infer<typeof MeetingTurnSchema>;

/** One row on the /meetings list page — represents one crew run. */
export const MeetingSummarySchema = z.object({
  run_id: z.string(),
  crew: z.string(),
  ritual_label: z.string(), // operator-facing label from MEETING_RITUALS
  ritual_agenda: z.string(),
  multi_agent: z.boolean(), // true → round-table; false → solo focused-work card
  project: z.string().nullable(),
  decision_id: z.string().nullable(),
  started_at: z.string(),
  last_event_at: z.string(),
  status: MeetingStatusSchema,
  seats: z.array(SeatSchema),
  latest_turn: MeetingTurnSchema.nullable(),
  total_turns: z.number().int().nonnegative(),
});
export type MeetingSummary = z.infer<typeof MeetingSummarySchema>;

/** Full meeting detail returned by `/api/meetings/[run_id]`. */
export const MeetingDetailSchema = MeetingSummarySchema.extend({
  turns: z.array(MeetingTurnSchema),
});
export type MeetingDetail = z.infer<typeof MeetingDetailSchema>;

export const MeetingListSchema = z.object({
  meetings: z.array(MeetingSummarySchema),
});
export type MeetingList = z.infer<typeof MeetingListSchema>;

// ---------- Spokesperson interviews (removed) ----------
// The operator-facing Spokesperson console was retired; its schemas,
// API routes, and UI component were removed. The `spokesperson` *agent
// role* (PM answerer) still exists server-side and is unaffected.

// ---------- Headline counters ----------

export const HeadlineCountersSchema = z.object({
  open_prs: z.number(),
  pending_approvals: z.number(),
  agents_active_5min: z.number(),
  queued_fixes: z.number(),
  /** When each PR merged in the last 30 days, one entry per PR (ISO). */
  merged_at: z.array(z.string()),
});
export type HeadlineCounters = z.infer<typeof HeadlineCountersSchema>;

// ---------- Site Sentry ----------

// A check's site incident (#532): Site Sentry files crew work when a
// check fails twice in a row and resolves it when the check passes
// twice in a row. null when the check has no incident on record.
export const SiteIncidentSchema = z.object({
  state: z.enum(["open", "resolved"]),
  opened_at: z.string(),
  resolved_at: z.string().nullable(),
  decision_id: z.string().nullable(),
});
export type SiteIncident = z.infer<typeof SiteIncidentSchema>;

export const SiteHealthCheckSchema = z.object({
  check_path: z.string(),
  // Display label from the manifest declaration ("Guest auth"); null → path.
  name: z.string().nullable(),
  // verified: latest sample passed and is fresh. failing: latest sample
  // failed. unverified: declared in the manifest but no sample yet (#309)
  // — its own state, never folded into green and never shown as a failure.
  // stale: latest sample passed but is older than the freshness bound
  // (#794) — old evidence, not current health; never counted as verified.
  state: z.enum(["verified", "failing", "unverified", "stale"]),
  ok: z.boolean(),
  status_code: z.number().nullable(),
  latency_ms: z.number().nullable(),
  error: z.string().nullable(),
  last_check_at: z.string(),
  last_ok_at: z.string().nullable(),
  last_failed_at: z.string().nullable(),
  p50_ms_24h: z.number(),
  p99_ms_24h: z.number(),
  uptime_24h: z.number(),
  samples_24h: z.number(),
  incident: SiteIncidentSchema.nullable(),
});
export type SiteHealthCheck = z.infer<typeof SiteHealthCheckSchema>;

export const SiteHealthProjectSchema = z.object({
  project: z.string(),
  ok: z.boolean(),
  checks: z.array(SiteHealthCheckSchema),
  // TLS cert expiry for the project's host (from the latest probe), plus
  // days-until and severity computed server-side. null when no https probe.
  cert_expires_at: z.string().nullable(),
  cert_days_until: z.number().nullable(),
  cert_severity: z.enum(["ok", "amber", "red", "overdue"]).nullable(),
});
export type SiteHealthProject = z.infer<typeof SiteHealthProjectSchema>;

// Renewal radar: a declared license renewal or credential rotation, with
// severity computed against today. Dates only — never secret values.
export const RenewalSchema = z.object({
  project: z.string(),
  kind: z.enum(["license", "secret_rotation"]),
  name: z.string(),
  due: z.string(), // YYYY-MM-DD
  url: z.string().nullable(),
  note: z.string().nullable(),
  days_until: z.number(),
  severity: z.enum(["ok", "amber", "red", "overdue"]),
});
export type Renewal = z.infer<typeof RenewalSchema>;

export const SiteHealthSchema = z.object({
  projects: z.array(SiteHealthProjectSchema),
  renewals: z.array(RenewalSchema),
});
export type SiteHealth = z.infer<typeof SiteHealthSchema>;
