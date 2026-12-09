/**
 * What an approved-but-not-started Sprint card says about when the engineer
 * crew will pick it up (issues #197 and #201).
 *
 * The founder's approvals ride the org repo's Mon/Wed/Fri execute sweeps.
 * A tenant's approval queues a job that the job runner picks up within
 * minutes; if the job couldn't be queued, the scheduler's hourly safety-net
 * sweep catches it. The card names the path that actually
 * applies, so it never counts down to a run that won't happen. A failed
 * dispatch stays visible until the run starts.
 */
import { CRON_SCHEDULES, describeScheduleFor } from "./cron-schedule";
import type { SprintCard } from "./schemas";
import { humanizeError } from "./humanize";

export type PickupNotice = {
  tone: "muted" | "warn" | "danger";
  text: string;
  /** Tooltip: the cron lines behind the text. */
  title: string;
};

type PickupCard = Pick<SprintCard, "expedited" | "engineer_dispatch"> &
  Partial<Pick<SprintCard, "execution_job">>;

// #244: errors read as sentences here too.
function human(raw: string): string {
  return humanizeError(raw)?.headline ?? raw;
}

function hhmm(iso: string): string {
  const d = new Date(iso);
  const hh = String(d.getUTCHours()).padStart(2, "0");
  const mm = String(d.getUTCMinutes()).padStart(2, "0");
  return `${hh}:${mm} UTC`;
}

export function pickupNotice(
  card: PickupCard,
  viewerIsFounder: boolean,
  now: Date = new Date(),
): PickupNotice {
  if (viewerIsFounder) {
    const regular = CRON_SCHEDULES["execute-approved"];
    const expedited = CRON_SCHEDULES["execute-expedited"];
    const title = `Regular sweep: ${regular.exprs.join(", ")} UTC. Expedited sweep: ${expedited.exprs.join(", ")} UTC.`;
    if (card.expedited) {
      return {
        tone: "warn",
        text: `Expedited pickup: ${describeScheduleFor(expedited, true, now)}`,
        title,
      };
    }
    return {
      tone: "muted",
      text:
        `Next engineer pickup: ${describeScheduleFor(regular, true, now)}` +
        ` · expedited lane: ${describeScheduleFor(expedited, true, now)}`,
      title,
    };
  }

  // Tenants (epic #212): approving queues a durable job; the job runner
  // (dispatcher.yml) is woken at once and otherwise checks every 5 minutes.
  const runner = CRON_SCHEDULES["job-runner"];
  const next = describeScheduleFor(runner, false, now);
  const title = `Queued when you approve; the job runner also checks every 5 minutes (${runner.exprs.join(", ")} UTC).`;
  // #227: the queue knows exactly where the run is; say so.
  const job = card.execution_job;
  if (job) {
    if (job.status === "running") {
      return { tone: "muted", text: "Engineer run in progress", title };
    }
    if (job.status === "dead") {
      return {
        tone: "danger",
        text: `Engineer run failed after ${job.attempts} tries${job.last_error ? `: ${human(job.last_error)}` : ""}`,
        title,
      };
    }
    if (job.status === "succeeded") {
      return { tone: "muted", text: "Engineer run finished; waiting for its PR to show up here", title };
    }
    const runAt = new Date(job.run_at);
    if (job.last_error) {
      return {
        tone: "warn",
        text: `Engineer run retrying at ${hhmm(job.run_at)} after: ${human(job.last_error)}`,
        title,
      };
    }
    if (runAt.getTime() > now.getTime()) {
      return { tone: "muted", text: `Engineer run queued for ${hhmm(job.run_at)}`, title };
    }
    return {
      tone: "muted",
      text: `Engineer run queued since ${hhmm(job.run_at)} · waiting for the job runner (next check: ${next})`,
      title,
    };
  }
  const dispatch = card.engineer_dispatch;
  if (dispatch?.status === "failed") {
    return {
      tone: "danger",
      text: `Engineer run could not be queued when you approved (${hhmm(dispatch.at)}). The hourly safety-net sweep will pick it up.`,
      title,
    };
  }
  if (dispatch?.status === "dispatched") {
    return {
      tone: "muted",
      text: `Engineer run queued ${hhmm(dispatch.at)} · next runner check: ${next}`,
      title,
    };
  }
  return { tone: "muted", text: `Engineer pickup: next runner check ${next}`, title };
}
