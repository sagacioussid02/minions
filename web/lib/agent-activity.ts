/**
 * Agent activity lines for the activity profile (#335).
 *
 * Each `activity_log` row already carries what the agent did: a scrum's
 * counts and next step, the first lines of what an agent wrote, a crew
 * failure's error. This module turns a row into a short title (what · result)
 * plus an optional one-line detail, and folds repeated heartbeats into one
 * line, so the profile never shows a bare event name.
 *
 * Pure: no database, no React. Tested by scripts/agent-activity-335-test.cjs.
 */

export type ActivityRow = {
  ts: string;
  event: string;
  decision_id: string | null;
  decision_summary: string | null;
  error: string | null;
  payload: Record<string, unknown> | null;
};

export type ActivityLine = {
  ts: string;
  event: string;
  /** What happened and its result, one short line. */
  sentence: string;
  /** Optional second line: the finding, the next step, the error. */
  detail: string | null;
  /** How many rows this line stands for (check-ins fold together). */
  count: number;
  decision_id: string | null;
  decision_summary: string | null;
  /** The decision as a short label for a chip; null when the line already says it. */
  decision_label: string | null;
  pr_url: string | null;
};

const TITLE_MAX = 96;
const DETAIL_MAX = 160;

/** Crew ids as a person would say them. Unknown crews are humanized. */
const CREW_LABELS: Record<string, string> = {
  crew_heartbeat: "Heartbeat",
  discoverer: "Discovery",
  scrum: "Scrum",
  weekly_planning: "Planning",
  planning: "Planning",
  engineer: "Engineering",
  qa_engineer: "QA",
  code_auditor: "Code audit",
  security: "Security review",
  devils_advocate: "Devil's advocate",
  kickoff: "Kickoff",
  pr_review_loop: "PR review",
  pr_followup: "PR follow-up",
  portfolio_review: "Portfolio review",
  monthly_demo: "Monthly demo",
  questions: "Questions",
  incidents: "Incidents",
  standup: "Standup",
  peer_consult: "Peer consult",
};

function str(v: unknown): string | null {
  return typeof v === "string" && v.trim() ? v.trim() : null;
}

function num(v: unknown): number | null {
  return typeof v === "number" && Number.isFinite(v) ? v : null;
}

export function clip(text: string, max: number): string {
  const clean = text.replace(/\s+/g, " ").trim();
  return clean.length > max ? `${clean.slice(0, max - 1).trimEnd()}…` : clean;
}

function humanize(id: string): string {
  const words = id.replaceAll("_", " ").trim();
  return words ? words.charAt(0).toUpperCase() + words.slice(1) : "Activity";
}

export function crewLabel(crew: unknown): string | null {
  const id = str(crew);
  if (!id) return null;
  return CREW_LABELS[id] ?? humanize(id);
}

function plural(n: number, one: string, many = `${one}s`): string {
  return `${n} ${n === 1 ? one : many}`;
}

/** Strip markdown decoration from one line: headings, list marks, emphasis. */
function plainLine(line: string): string {
  return line
    .replace(/^\s{0,3}#{1,6}\s+/, "")
    .replace(/^\s*(?:[-*+]|\d+[.)])\s+/, "")
    .replace(/[*_`]+/g, "")
    .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
    .trim();
}

/**
 * The gist of something an agent wrote: its first heading (or first line)
 * as the topic and the next meaningful line as the point. Code blocks and
 * table rules are skipped.
 */
export function gist(markdown: string): { topic: string | null; point: string | null } {
  const lines: string[] = [];
  let inCode = false;
  for (const raw of markdown.split("\n")) {
    if (/^\s*```/.test(raw)) {
      inCode = !inCode;
      continue;
    }
    if (inCode) continue;
    if (/^\s*\|?[\s:-]+\|[\s|:-]*$/.test(raw)) continue;
    const line = plainLine(raw);
    if (line) lines.push(line);
  }
  if (lines.length === 0) return { topic: null, point: null };
  const firstIsHeading = /^\s{0,3}#{1,6}\s/.test(
    markdown.split("\n").find((l) => l.trim() && !/^\s*```/.test(l)) ?? "",
  );
  if (firstIsHeading && lines.length > 1) {
    return { topic: lines[0], point: lines[1] };
  }
  return { topic: null, point: lines[0] };
}

/**
 * The waiting-on-the-operator question count from a scrum row (#393).
 * Structured payload first (scrum writes questions_waiting_count), then the
 * labelled prose of newer summaries. Legacy summaries ("N open question(s)")
 * carry no slice label — that number is the crew-wide live total, and it is
 * never presented to the operator as questions waiting on them, so nothing
 * is extracted from them.
 */
function waitingQuestions(payload: Record<string, unknown>, summary: string): number | null {
  const fromPayload = num(payload.questions_waiting_count);
  if (fromPayload !== null) return fromPayload;
  const m = /(\d+) question\(s\) waiting on the operator/.exec(summary);
  return m ? Number(m[1]) : null;
}

/** "1 open PR, 2 questions waiting on you, 3 blockers" from a scrum row. */
function scrumCounts(payload: Record<string, unknown>): string {
  const summary = str(payload.summary) ?? "";
  const parts: string[] = [];
  const decisions = num(payload.decisions_count);
  if (decisions) parts.push(plural(decisions, "decision"));
  const prs = num(payload.open_pr_count);
  if (prs) parts.push(plural(prs, "open PR"));
  const merged = num(payload.merged_pr_count) ?? Number(/(\d+) merged PR/.exec(summary)?.[1] ?? 0);
  if (merged) parts.push(`${merged} merged`);
  const waiting = waitingQuestions(payload, summary);
  if (waiting) parts.push(`${plural(waiting, "question")} waiting on you`);
  const blockers = num(payload.blocker_count);
  if (blockers) parts.push(plural(blockers, "blocker"));
  return parts.length ? parts.join(", ") : "nothing in flight";
}

function nextStep(summary: string | null): string | null {
  if (!summary) return null;
  const m = /Next:\s*([\s\S]+)$/.exec(summary);
  return m ? m[1].trim() : null;
}

function onDecision(summary: string | null): string {
  return summary ? ` · "${clip(summary, 56)}"` : "";
}

/** One activity row as a title and an optional detail line. */
export function describeAgentEvent(row: ActivityRow): { sentence: string; detail: string | null } {
  const p = row.payload ?? {};
  const crew = crewLabel(p.crew);
  const summary = str(p.summary);
  const on = onDecision(row.decision_summary);
  let sentence: string;
  let detail: string | null = null;

  switch (row.event) {
    case "crew_checkin":
      sentence = "Checked in, available for work";
      break;
    case "scrum_created":
      sentence = `Ran the scrum · ${scrumCounts(p)}`;
      detail = nextStep(summary);
      break;
    case "agent_spoke": {
      const said = gist(str(p.preview) ?? "");
      const where = crew ?? "Crew";
      sentence = said.topic ? `${where} · ${said.topic}` : `${where} · shared notes`;
      detail = said.point;
      break;
    }
    case "crew_started":
      sentence = `Started ${crew ?? "a crew run"}${on}`;
      break;
    case "crew_finished":
      sentence = `Finished ${crew ?? "a crew run"}${on}`;
      break;
    case "crew_failed":
      sentence = `${crew ?? "Crew run"} failed${on}`;
      detail = row.error ?? str(p.error);
      break;
    case "decision_submitted":
      sentence = `Proposed${on || " a decision"}`;
      break;
    case "decision_resolved":
      sentence = `Decision resolved${on}`;
      detail = str(p.reason) ?? str(p.status);
      break;
    case "sprint_planned": {
      const n = num(p.sprint_number);
      sentence = `Planned ${n !== null ? `Sprint ${n}` : "a sprint"}${on}`;
      break;
    }
    case "sprint_skipped": {
      // #488: the count and the first item's named contradiction, rather
      // than the first item alone standing in for all of them.
      const dropped = Array.isArray(p.dropped)
        ? (p.dropped as unknown[]).filter((d): d is string => typeof d === "string")
        : [];
      const total = typeof p.dropped_total === "number" ? p.dropped_total : dropped.length;
      sentence =
        total > 0
          ? `Skipped planning · ${total} proposed item${total === 1 ? "" : "s"} contradicted the repo`
          : "Skipped planning · nothing grounded to build";
      detail = dropped[0] ?? null;
      break;
    }
    case "pr_opened":
    case "pr_merged": {
      const n = num(p.pr_number);
      const verb = row.event === "pr_opened" ? "Opened" : "Merged";
      sentence = `${verb} ${n !== null ? `PR #${n}` : "a PR"}${on}`;
      break;
    }
    case "question_submitted":
      sentence = "Asked for input";
      detail = str(p.question) ?? summary;
      break;
    case "question_withdrawn":
      sentence = `Withdrew a question${str(p.reason) ? ` · ${str(p.reason)}` : ""}`;
      detail = str(p.question);
      break;
    case "incident_opened":
    case "incident_resolved": {
      const sev = str(p.severity);
      sentence = `${row.event === "incident_opened" ? "Incident opened" : "Incident resolved"}${sev ? ` · ${sev}` : ""}`;
      detail = str(p.detail) ?? str(p.resolution);
      break;
    }
    case "audit_finding_created":
      sentence = "Raised an audit finding";
      detail = summary;
      break;
    default:
      sentence = `${crew ? `${crew} · ` : ""}${humanize(row.event).toLowerCase()}${on}`;
      detail = summary;
  }

  return {
    sentence: clip(sentence, TITLE_MAX),
    // A failed run's error stays whole: the operator needs all of it (#244).
    detail: detail ? (row.event === "crew_failed" ? detail : clip(detail, DETAIL_MAX)) : null,
  };
}

/** Events whose decision is the event itself (a scrum record), not work. */
const SELF_DECISION_EVENTS = new Set(["scrum_created"]);

function decisionLabel(row: ActivityRow, sentence: string): string | null {
  if (!row.decision_id || !row.decision_summary) return null;
  if (SELF_DECISION_EVENTS.has(row.event)) return null;
  if (sentence.includes(`"${clip(row.decision_summary, 56)}"`)) return null;
  return clip(row.decision_summary, 60);
}

/**
 * Rows (newest first) as profile lines. Runs of check-ins fold into one
 * line that counts them and keeps the newest time; at most `limit` lines.
 */
export function activityLines(rows: ActivityRow[], limit = 8): ActivityLine[] {
  const lines: ActivityLine[] = [];
  for (const row of rows) {
    const prev = lines[lines.length - 1];
    if (row.event === "crew_checkin" && prev?.event === "crew_checkin") {
      prev.count += 1;
      prev.sentence = `Checked in ×${prev.count}, available for work`;
      continue;
    }
    if (lines.length >= limit) break;
    const { sentence, detail } = describeAgentEvent(row);
    const pr = row.payload?.["pr_url"];
    lines.push({
      ts: row.ts,
      event: row.event,
      sentence,
      detail,
      count: 1,
      decision_id: row.decision_id || null,
      decision_summary: row.decision_summary,
      decision_label: decisionLabel(row, sentence),
      pr_url: typeof pr === "string" ? pr : null,
    });
  }
  return lines;
}
