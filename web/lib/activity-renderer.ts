/**
 * Maps raw `activity_log` rows to natural-language sentences.
 *
 * The Python side emits a small known set of `event` strings — `crew_started`,
 * `crew_finished`, `decision_submitted`, `decision_resolved`, `pr_opened`,
 * `pr_merged`, `audit_finding_created`, plus the ad-hoc ones. Sprint 1 maps
 * the common cases and falls back gracefully for unknown events.
 */

import { type ActivityEvent } from "./schemas";
import { prettyRole } from "./roles";
import { incidentCause, presentError } from "./error-presentation";
import { isFailureEvent } from "./failure-events";

function actor(e: ActivityEvent): string {
  const role = e.role ? prettyRole(e.role) : null;
  if (role && e.project) return `${role} @ ${e.project}`;
  if (role) return role;
  if (e.crew && e.project) return `${prettyRole(e.crew)} @ ${e.project}`;
  if (e.crew) return prettyRole(e.crew);
  return "system";
}

/** The private detail when there is one, else the publishable summary. */
function incidentTitle(p: Record<string, unknown>): string {
  const text = [p["detail"], p["summary"]].find((v) => typeof v === "string" && v);
  return incidentCause(typeof text === "string" ? text : "").title;
}

// Guardrail kinds (src/minions/activity.py record_guardrail_block), as rules.
const GUARDRAIL_KIND: Record<string, string> = {
  protected_branch: "the protected-branch rule (no pushes to main)",
};

// Job kinds from the tenant job queue (epic #212), as the feed names them.
const JOB_LABEL: Record<string, string> = {
  weekly_planning: "Sprint planning",
  scrum: "Scrum",
  execute_approved: "Engineer run",
  pr_sync: "PR sync",
  site_sentry: "Site check",
};

export function describe(e: ActivityEvent): string {
  const who = actor(e);
  switch (e.event) {
    case "crew_started":
      // If the actor was already derived from the crew name, do not repeat it.
      return e.role
        ? `${who} joined a ${prettyRole(e.crew ?? "")} working session`
        : `${who} working session started`;
    case "crew_finished":
      return e.role
        ? `${who} wrapped a ${prettyRole(e.crew ?? "")} working session`
        : `${who} working session wrapped`;
    case "crew_failed":
      return e.error ? `${who} hit a blocker: ${presentError(e.error).headline}` : `${who} hit a blocker`;
    case "crew_checkin":
      return `${who} checked in and is available`;
    case "decision_submitted":
      return `${who} proposed work for operator review`;
    case "decision_resolved": {
      const status =
        (typeof e.payload?.["status"] === "string" && (e.payload["status"] as string)) ||
        "resolved";
      return `${who} marked a Decision ${status}`;
    }
    case "pr_opened":
      return `${who} opened a PR`;
    case "pr_merged":
      return `${who} merged a PR`;
    case "audit_finding_created":
      return `${who} raised an audit finding`;
    case "question_submitted":
      return `${who} asked for operator input`;
    case "question_escalated":
      return `${who} escalated a blocker to the operator`;
    case "scrum_created":
      return `${who} published scrum notes`;
    case "sprint_planned":
      return `${who} prepared the sprint plan`;
    case "sprint_skipped": {
      // #299: no sprint — but say which skip this was. #488: when the
      // grounding check dropped every item, name each item and its
      // contradiction (the payload carries them); never bundle a guess
      // at the causes.
      const p = e.payload ?? {};
      const n = typeof p["sprint_number"] === "number" ? ` ${p["sprint_number"]}` : "";
      const where = e.project ? ` for ${e.project}` : "";
      if (p["reason"] === "repo_unreadable") {
        const detail = typeof p["detail"] === "string" && p["detail"] ? `: ${p["detail"]}` : "";
        return `No sprint${n}${where}: the repo could not be read, so nothing was planned${detail}`;
      }
      if (p["reason"] === "needs_launch_brief") {
        return `No sprint${n}${where}: a fresh project needs a launch brief before the crew can plan`;
      }
      const dropped = Array.isArray(p["dropped"])
        ? (p["dropped"] as unknown[]).filter((d): d is string => typeof d === "string")
        : [];
      const total = typeof p["dropped_total"] === "number" ? p["dropped_total"] : dropped.length;
      if (!dropped.length) {
        return `No sprint${n}${where}: nothing proposed survived the check against the repo`;
      }
      const more = total > dropped.length ? `; and ${total - dropped.length} more` : "";
      return `No sprint${n}${where}: ${total} proposed item${total === 1 ? "" : "s"} contradicted the repo — ${dropped.join("; ")}${more}`;
    }
    case "ritual_missed": {
      const label =
        typeof e.payload?.["label"] === "string" ? e.payload["label"] : "Scheduled ritual";
      const expectedAt =
        typeof e.payload?.["expected_at"] === "string" ? e.payload["expected_at"] : null;
      return `${label} MISSED RUN${expectedAt ? ` — expected at ${expectedAt}` : ""}`;
    }
    case "job_retrying":
    case "job_dead": {
      const p = e.payload ?? {};
      const label = JOB_LABEL[String(p["kind"] ?? "")] ?? "Job";
      const where = e.project ? ` for ${e.project}` : "";
      const attemptNum = typeof p["attempt"] === "number" ? p["attempt"] : null;
      const maxAttempts = typeof p["max_attempts"] === "number" ? p["max_attempts"] : null;
      const attempt =
        attemptNum !== null && maxAttempts !== null ? ` (try ${attemptNum} of ${maxAttempts})` : "";
      // #423: "out of retries" only when the attempt count says so — a job
      // dead on try 1 of 3 (e.g. guardrail-blocked) is FAILED, not out of
      // retries.
      const outOfRetries = attemptNum !== null && maxAttempts !== null && attemptNum >= maxAttempts;
      const verdict =
        e.event === "job_dead"
          ? outOfRetries
            ? "FAILED, out of retries"
            : "FAILED"
          : "failed, will retry";
      // RCA-2 R4: a failure a later run of the same job has succeeded past
      // is history, not a current failure — the same #415 recovery rule
      // Home's tile and the Jobs list apply. Say it recovered instead of
      // leaving the River contradicting Home's "no failures".
      if (e.recovered_at) {
        return `${label}${where} ${verdict}${attempt} — recovered: a later run succeeded${e.error ? `: ${presentError(e.error).headline}` : ""}`;
      }
      return `${label}${where} ${verdict}${attempt}${e.error ? `: ${presentError(e.error).headline}` : ""}`;
    }
    case "llm_fallback": {
      // #225: a fallback provider served this tenant's LLM calls. Degraded,
      // never silent.
      const p = e.payload ?? {};
      const step = typeof p["step"] === "string" ? p["step"] : "a fallback";
      const model = typeof p["model"] === "string" ? ` (${p["model"]})` : "";
      const where = e.project ? ` for ${e.project}` : "";
      return `LLM DEGRADED${where}: running on ${step}${model}${e.error ? ` because ${presentError(e.error).headline}` : ""}`;
    }
    case "ask_failed": {
      // First-user test B1: Ask your crew failed and nothing said so.
      const why = e.error ? `: ${presentError(e.error).headline}` : "";
      return `Ask your crew could not answer${e.project ? ` for ${e.project}` : ""}${why}`;
    }
    case "llm_fallback_unconfigured": {
      // #284: a config warning before any outage — the cascade has no step
      // billed to another account, so an Anthropic credit or key outage
      // would stop this tenant's crews.
      const p = e.payload ?? {};
      const steps = Array.isArray(p["steps"]) ? (p["steps"] as unknown[]).map(String) : [];
      const which = steps.length ? ` (${steps.join(", ")} have no key)` : "";
      return `No fallback AI provider is configured${which}: an Anthropic outage will stop this workspace's crews`;
    }
    case "notification_failed": {
      const p = e.payload ?? {};
      const why = e.error ? `: ${presentError(e.error).headline}` : "";
      if (typeof p["alert"] === "string") {
        // #262: the site alert happened, but its email didn't go out.
        const what = p["alert"] === "recovered" ? "back-up" : "site-down";
        return `The ${what} email${e.project ? ` for ${e.project}` : ""} FAILED to send${why}`;
      }
      // #226: a proposal is waiting, but its owner was never told.
      const sprint = typeof p["sprint_number"] === "number" ? `Sprint ${p["sprint_number"]} ` : "";
      const where = e.project ? ` for ${e.project}` : "";
      return `${sprint}proposal${where} is waiting, but the owner NOTIFICATION FAILED${e.error ? `: ${presentError(e.error).headline}` : ""}`;
    }
    // Tenant Site Sentry (#262, D5), in the owner's terms.
    case "site_down": {
      const p = e.payload ?? {};
      const site = typeof p["url"] === "string" ? p["url"] : (e.project ?? "The site");
      const told = p["emailed"] === true ? " Owner emailed." : "";
      return `SITE DOWN: ${site} failed two checks in a row${e.error ? ` (${e.error})` : ""}.${told}`;
    }
    case "site_recovered": {
      const p = e.payload ?? {};
      const site = typeof p["url"] === "string" ? p["url"] : (e.project ?? "The site");
      return `${site} is back up: two checks in a row passed`;
    }
    case "deploy_check_failed": {
      const p = e.payload ?? {};
      const sha = typeof p["sha"] === "string" ? ` ${p["sha"].slice(0, 7)}` : "";
      const where = e.project ? ` of ${e.project}` : "";
      return `DEPLOY BROKE THE SITE: the deploy${sha}${where} failed all 3 checks${e.error ? ` (${e.error})` : ""}`;
    }
    // Self-healing ops (#274): the operator's feed only. ``detail`` is the
    // readable private text when the public summary is only a pointer.
    // Question deadlines (question-deadlines D2): the sweep's moves.
    case "question_asked":
    case "question_nudged":
    case "question_withdrawn":
    case "question_judgment_queued":
    case "question_dropped": {
      const p = e.payload ?? {};
      const q = typeof p["question"] === "string" ? `"${p["question"]}"` : "a question";
      const reason = typeof p["reason"] === "string" && p["reason"] ? ` (${p["reason"]})` : "";
      switch (e.event) {
        case "question_asked":
          return p["authority"] === "owner"
            ? `High-risk question for the owner: ${q}`
            : `The PO asked the owner: ${q}`;
        case "question_nudged":
          return `The PO reminded the owner: ${q}`;
        case "question_withdrawn":
          return `Question closed as moot${reason}: ${q}`;
        case "question_judgment_queued":
          return `No answer in time: the PO will decide ${q}`;
        default:
          return `Dropped with no answer${reason}: ${q}`;
      }
    }
    case "incident_opened":
    case "incident_regressed": {
      const p = e.payload ?? {};
      const sev = typeof p["severity"] === "string" ? p["severity"].toUpperCase() : "";
      const tenants = typeof p["tenants"] === "number" && p["tenants"] > 1 ? ` across ${p["tenants"]} tenants` : "";
      const verb = e.event === "incident_regressed" ? "INCIDENT CAME BACK" : "INCIDENT";
      return `${verb}${sev ? ` (${sev})` : ""}: ${incidentTitle(p)}${tenants}`;
    }
    case "incident_resolved": {
      const p = e.payload ?? {};
      const how = p["resolution"] === "fixed" ? "Fixed" : "Stopped on its own";
      return `${how}: ${incidentTitle(p)}`;
    }
    case "job_succeeded": {
      const p = e.payload ?? {};
      const label = JOB_LABEL[String(p["kind"] ?? "")] ?? "Job";
      // #793 changed the producer's wording; historical job records still
      // carry the old text. These are sync records (including closed PRs),
      // not the live open-PR count.
      const raw = typeof p["outcome"] === "string" ? p["outcome"] : "";
      const legacy = p["kind"] === "pr_sync" ? /^synced (\d+) PRs: (\d+) changed$/.exec(raw) : null;
      const outcome = legacy
        ? `: processed ${legacy[1]} PR sync records (open and closed): ${legacy[2]} changed`
        : raw ? `: ${raw}` : "";
      return `${label}${e.project ? ` for ${e.project}` : ""} done${outcome}`;
    }
    case "monthly_demo_ready":
      return `${who} prepared demo material`;
    case "pm_answered":
      return `${who} answered as Product Manager`;
    case "spokesperson_answered":
      return `${who} answered in the Leadership Room`;
    case "consultation_answered":
      return `${who} weighed in on a leadership question`;
    case "launch_budget_warning":
    case "launch_budget_hold":
    case "launch_budget_raised":
    case "operator_cap_reached":
    case "autonomy_consent_changed":
    case "notifier_test": {
      // Written by the crew or the owner's own change, with its line already built.
      const line = e.payload?.["summary"];
      return typeof line === "string" && line ? line : `${who} updated the launch budget`;
    }
    case "crew_hello": {
      // team-presets D6: the member's own intro, composed from stored fields.
      const line = e.payload?.["intro"];
      return typeof line === "string" && line ? line : `${who} joined the team`;
    }
    case "launch_sprint_closed": {
      // The crew's own summary line (built from task and PR facts, never a model).
      const line = e.payload?.["summary"];
      return typeof line === "string" && line ? line : `${who} closed a launch sprint`;
    }
    case "guardrail_blocked": {
      // Say what was refused and where, not just that something was: the
      // recorded detail ("push refused on 'main' in owner/repo") is the
      // whole story, and the kind names the rule.
      const kinds = Array.isArray(e.payload?.["agents"]) ? (e.payload["agents"] as unknown[]) : [];
      const kind = typeof kinds[0] === "string" ? kinds[0] : "";
      const rule = GUARDRAIL_KIND[kind] ?? "a safety rule";
      const where = e.project ? ` @ ${e.project}` : "";
      return e.error
        ? `Blocked by ${rule}${where}: ${e.error}`
        : `Blocked by ${rule}${where}`;
    }
    default:
      // Friendly fall-through: "engineer @ AaaG · pr pushed 4 files" —
      // never the raw enum name (#244).
      return `${who} · ${e.event.replace(/_/g, " ")}`;
  }
}

/**
 * The one-line summary an event actually carries (#347 Phase 3), or null
 * when it carries none — the row then stays one line; the feed never
 * invents a summary. Scrum notes arrive with the ritual's own summary
 * sentence in the payload (written by the scrum job, capped at 280
 * chars); decision rows carry their summary on the event itself. Other
 * payload classes (job outcomes, PR rows) record no summary text today —
 * that absence is the recorded gap, not something to paper over.
 */
export function eventSummary(e: ActivityEvent): string | null {
  if (e.event === "scrum_created") {
    const s = e.payload?.["summary"];
    return typeof s === "string" && s.trim() ? s.trim() : null;
  }
  if (e.event === "decision_submitted" || e.event === "decision_resolved") {
    return e.decision_summary && e.decision_summary.trim() ? e.decision_summary : null;
  }
  return null;
}

export type EventClass = "decision" | "question" | "pr" | "failure";

/**
 * The event classes that must read stronger than routine narration in
 * the feed (#347 Phase 3): things the owner decides, is asked, merges,
 * or must fix. Everything else returns null and renders as a plain row.
 */
export function eventClass(e: ActivityEvent): EventClass | null {
  switch (e.event) {
    case "decision_submitted":
    case "decision_resolved":
      return "decision";
    case "question_submitted":
    case "question_asked":
    case "question_escalated":
    case "question_nudged":
    case "question_withdrawn":
    case "question_dropped":
    case "question_judgment_queued":
      return "question";
    case "pr_opened":
    case "pr_merged":
      return "pr";
    default:
      // One failure definition for the River and Home's Failures tile
      // (first-user test M3); see lib/failure-events.ts.
      return isFailureEvent(e) ? "failure" : null;
  }
}

export function deepLinks(e: ActivityEvent): Array<{ label: string; href: string }> {
  const out: Array<{ label: string; href: string }> = [];
  if (e.decision_id) {
    // A bare hash tells the owner nothing; name what the link opens. A
    // scrum row's decision id is the ritual record — its scrum notes.
    out.push({
      label: e.event === "scrum_created" ? "Scrum notes" : "Decision",
      href: `/hq/decisions/${e.decision_id}`,
    });
  }
  const prUrl = (e.payload?.["pr_url"] as string | undefined) ?? null;
  if (prUrl) {
    const m = /\/pull\/(\d+)/.exec(prUrl);
    out.push({ label: m ? `#${m[1]}` : "PR", href: prUrl });
  }
  const incidentId = e.payload?.["incident_id"];
  if (e.event.startsWith("incident_") && typeof incidentId === "string") {
    out.push({ label: "incident", href: `/admin/incidents#incident-${incidentId}` });
  }
  // crew-transcripts: agent_spoke rows link to the full per-run conversation,
  // anchored to this message's position in the thread.
  if (e.event === "agent_spoke" && e.run_id) {
    const seqRaw = e.payload?.["sequence"];
    const seq = typeof seqRaw === "number" ? seqRaw : undefined;
    out.push({
      label: "transcript",
      href: seq !== undefined
        ? `/stage/transcripts/${encodeURIComponent(e.run_id)}#msg-${seq}`
        : `/stage/transcripts/${encodeURIComponent(e.run_id)}`,
    });
  }
  return out;
}
