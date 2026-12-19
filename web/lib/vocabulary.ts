/**
 * How HQ names internal states in prose (#243, #244). Internal enums such as
 * "crew_finished" never appear as UI text: they go through here.
 */

const EVENT_PHRASES: Record<string, string> = {
  crew_started: "started work",
  crew_finished: "finished a run",
  crew_failed: "run failed",
  crew_checkin: "checked in",
  scrum_created: "posted scrum notes",
  sprint_planned: "planned a sprint",
  sprint_skipped: "skipped a sprint: nothing grounded",
  ritual_missed: "missed a scheduled ritual",
  monthly_demo_ready: "prepared a demo",
  pm_answered: "answered as PM",
  spokesperson_answered: "answered in the Leadership Room",
  agent_spoke: "spoke in a meeting",
  guardrail_blocked: "was stopped by a safety rule",
  job_succeeded: "job done",
  job_retrying: "job failed, retrying",
  job_dead: "job failed",
  llm_fallback: "running on a fallback model",
  llm_fallback_unconfigured: "has no fallback AI provider",
  notification_failed: "owner notification failed",
  proposal_withdrawn: "withdrew a proposal that no longer held",
  proposal_aged: "nudged you about a waiting proposal",
  launch_sprint_closed: "closed a launch sprint",
  launch_budget_warning: "reached 70% of the launch budget",
  launch_budget_hold: "changed the launch spend hold",
  launch_budget_raised: "changed the launch budget",
  operator_cap_reached: "reached the operator daily cap",
  autonomy_consent_changed: "changed the autonomy setting",
  notifier_test: "sent a test notification",
  crew_hello: "said hello",
};

/** A short human phrase for an activity event name. */
export function eventPhrase(event: string | null | undefined): string {
  if (!event) return "idle";
  return EVENT_PHRASES[event] ?? event.replace(/_/g, " ");
}
