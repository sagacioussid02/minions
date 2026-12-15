/**
 * What an owner needs to know about an incident: what broke, when, what it
 * hit, who has it, and whether it is waiting on them. Founder-only, like
 * /admin/incidents: it counts impact across every tenant.
 */

import { incidentCause } from "./error-presentation";

export type IncidentFacts = {
  summary: string;
  sample: string | null;
  severity: string;
  status: string;
  resolution: string | null;
  regression: boolean;
  firstSeen: Date;
  lastSeen: Date;
  resolvedAt: Date | null;
  occurrences: number;
  projects: string | null;
  kinds: string | null;
  diagnosisState: string | null;
  cause: string | null;
  fixState: string | null;
  fixPr: number | null;
};

export type IncidentBrief = {
  title: string;
  state: string;
  tone: "danger" | "warn" | "ok";
  needsYou: boolean;
  when: string;
  affected: string;
  owner: string;
  next: string;
  action: { label: string; href: string } | null;
  raw: string;
};

const KIND_LABEL: Record<string, string> = {
  weekly_planning: "sprint planning",
  scrum: "daily scrum",
  execute_approved: "engineer runs",
  pr_sync: "PR updates",
  site_sentry: "site checks",
};

function stamp(d: Date): string {
  const day = d.toLocaleDateString("en-US", { month: "short", day: "numeric", timeZone: "UTC" });
  return `${day}, ${d.toISOString().slice(11, 16)} UTC`;
}

const times = (n: number) => (n === 1 ? "once" : n === 2 ? "twice" : `${n} times`);

function affected(f: IncidentFacts): string {
  const kinds = (f.kinds ?? "")
    .split(",")
    .map((k) => k.trim())
    .filter(Boolean)
    .map((k) => KIND_LABEL[k] ?? "background jobs");
  const what = [...new Set(kinds)].sort().join(", ") || "background jobs";
  const where = (f.projects ?? "")
    .split(",")
    .map((p) => p.trim())
    .filter(Boolean)
    .join(", ");
  return `${what.charAt(0).toUpperCase()}${what.slice(1)}${where ? ` on ${where}` : ""}`;
}

type Step = Pick<IncidentBrief, "needsYou" | "owner" | "next" | "action">;

const DETAILS = { label: "See details", href: "/admin/incidents" };

function openStep(f: IncidentFacts, ownerFix: string | null): Step {
  const you = (next: string, action = DETAILS): Step => ({ needsYou: true, owner: "You", next, action });
  const crew = (next: string): Step => ({ needsYou: false, owner: "The crew", next, action: DETAILS });
  switch (f.fixState) {
    case "proposed":
      return you("The crew has a fix ready to start. Approve or reject it.", {
        label: "Review the fix",
        href: "/hq/decisions",
      });
    case "running":
      return crew("Writing a fix now.");
    case "opened":
      return you(`Review the fix${f.fixPr ? ` (PR #${f.fixPr})` : ""} and merge it.`);
    case "rejected":
    case "declined":
      return you("You turned the crew's fix down, so this one is yours.");
    case "no_test":
    case "failed":
      return you("The crew couldn't write a fix it could test. This one is yours.");
  }
  if (ownerFix) return you(ownerFix);
  switch (f.diagnosisState) {
    case "running":
      return crew("Looking for the cause.");
    case "done":
      return crew("Cause found; a fix hasn't been proposed yet.");
    case "needs_human":
    case "failed":
      return you("The crew couldn't work out the cause. Take a look.");
  }
  return { needsYou: false, owner: "Nobody yet", next: "The crew picks it up on its next check.", action: DETAILS };
}

export function incidentBrief(f: IncidentFacts): IncidentBrief {
  const raw = f.sample || f.summary;
  const cause = incidentCause(raw);
  const shared = {
    title: f.cause || cause.title,
    affected: affected(f),
    when:
      `${stamp(f.firstSeen)}` +
      (f.occurrences > 1 ? ` to ${stamp(f.lastSeen)}` : "") +
      `, failed ${times(Math.max(1, f.occurrences))}` +
      (f.regression ? " (it came back)" : ""),
    raw,
  };
  if (f.status === "resolved") {
    const fixed = f.resolution === "fixed";
    return {
      ...shared,
      state: fixed ? "Fixed" : "Stopped on its own",
      tone: "ok",
      needsYou: false,
      owner: "Closed",
      next: `${fixed ? "Nothing to do." : "Nothing was changed. Nothing to do now."}${
        !fixed && cause.prevent ? ` ${cause.prevent}` : ""
      }`,
      action: DETAILS,
    };
  }
  const step = openStep(f, cause.ownerFix);
  return { ...shared, ...step, state: "Open", tone: step.needsYou ? "danger" : "warn" };
}
