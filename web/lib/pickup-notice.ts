/**
 * What an approved-but-not-started Sprint card says about when the engineer
 * crew will pick it up (issues #197 and #201).
 *
 * The founder's approvals ride the org repo's Mon/Wed/Fri execute sweeps.
 * A tenant's approval is dispatched at once, and an hourly backstop sweep
 * catches any dispatch that failed. The card names the path that actually
 * applies, so it never counts down to a run that won't happen. A failed
 * dispatch stays visible until the run starts.
 */
import { CRON_SCHEDULES, describeScheduleFor } from "./cron-schedule";
import type { SprintCard } from "./schemas";

export type PickupNotice = {
  tone: "muted" | "warn" | "danger";
  text: string;
  /** Tooltip: the cron lines behind the text. */
  title: string;
};

type PickupCard = Pick<SprintCard, "expedited" | "engineer_dispatch">;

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

  const backstop = CRON_SCHEDULES["tenant-execute-backstop"];
  const next = describeScheduleFor(backstop, false, now);
  const title = `Started when you approve; hourly backstop sweep: ${backstop.exprs.join(", ")} UTC.`;
  const dispatch = card.engineer_dispatch;
  if (dispatch?.status === "failed") {
    return {
      tone: "danger",
      text: `Engineer run did not start when you approved (${hhmm(dispatch.at)}). Backstop sweep will pick it up: ${next}`,
      title,
    };
  }
  if (dispatch?.status === "dispatched") {
    return {
      tone: "muted",
      text: `Engineer run requested ${hhmm(dispatch.at)} · backstop sweep: ${next}`,
      title,
    };
  }
  return { tone: "muted", text: `Engineer pickup: backstop sweep ${next}`, title };
}
