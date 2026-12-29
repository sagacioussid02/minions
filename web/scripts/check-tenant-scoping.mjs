#!/usr/bin/env node
/**
 * Tenant-scoping tripwire (public-saas-onboarding go-live).
 *
 * Every web query (all of app/ and lib/, route handlers included) must
 * filter every tenant-scoped table by `tenant_id`. The web connects as the
 * table owner with no `app.tenant_id` set, and the RLS policies are
 * permissive when it is unset (org repo migration 0015_tenant_rls), so for
 * the web this check is the isolation guard, not a backstop.
 *
 *   node scripts/check-tenant-scoping.mjs              # report only (exit 0)
 *   MINIONS_ENFORCE_TENANT_SCOPING=1 node scripts/...  # fail on any gap (exit 1)
 *   node scripts/check-tenant-scoping.mjs <root>       # scan <root>/app and <root>/lib
 *
 * How it reads a query (GPT Sol audit Finding 3). The old guard passed a
 * table reference when the text `tenant_id` appeared anywhere within 10
 * lines, so an unrelated variable, or a filter on the *other* table of a
 * JOIN, let an unscoped query through; a SQL line starting with `* FROM`
 * was skipped as a comment; and `FROM ${table}` was never seen. Now:
 *
 *   - Each string literal (template, '…' or "…") is one statement unit.
 *     Only text inside a unit counts, both for the table reference and for
 *     its filter, so nothing outside the query can satisfy it.
 *   - Every scoped table referenced in the unit (FROM / JOIN / INTO /
 *     UPDATE) needs its own predicate: `<alias>.tenant_id` when it has an
 *     alias, `<table>.tenant_id` or a bare `tenant_id` when it doesn't. A
 *     bare `tenant_id` also covers an aliased table when that table is the
 *     only one in the unit.
 *   - A table name that comes from an expression (`FROM ${t}`) can't be
 *     checked, so it is a gap unless marked.
 *   - An intentional cross-tenant query says so with a
 *     `tenant-scoping: allow-global` comment inside the query or on one of
 *     the 3 lines above it.
 */

import { readFileSync, readdirSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";

const __dirname = dirname(fileURLToPath(import.meta.url));
const WEB = process.argv[2] ? process.argv[2] : join(__dirname, "..");

// Every table with a tenant_id column that the web reads or writes. Keep in
// sync with the migrations (this repo's and the org repo's 0013 / 0015).
const SCOPED_TABLES = [
  "activity_log", "agent_assignments", "agent_chat_messages", "agent_chat_threads",
  "agent_learning", "agent_memory", "agent_profiles", "agile_rituals",
  "audit_findings", "cost_log", "crew_transcripts", "decisions", "deployments",
  "dossier_drafts", "engineer_runs", "interview_consultations", "interview_messages",
  "jobs",
  "interview_task_proposals", "interview_threads", "pm_answers", "questions",
  "incident_impacts", "site_alert_state", "site_alerts", "site_health_samples", "sprint_counters", "tasks",
  "war_rooms",
  "initiative_items",
  "initiative_pauses",
  "lane_sweeps",
  "project_baselines",
  "project_summaries",
  "project_directions",
  "runs",
  "run_events",
  "project_settings",
  "project_settings_changes",
  "sprint_audits",
  "project_kpis",
  "kpi_values",
  "kpi_computed",
  // Added with the per-statement rewrite: tenant tables the old list missed.
  "tenant_projects",
  "tenant_onboarding",
  "tenant_github_installations",
  "issue_mirror",
  "project_charters",
  "renewal_reminders",
  "site_incidents",
  "slot_ledger",
  "work_requests",
  "budget_holds",
];

const ALLOW = /tenant-scoping: allow-global/;
const EXPR = "\u0000"; // stands in for a ${…} expression inside a template

// Words that can follow a table name and are not its alias.
const NOT_ALIAS = new Set(
  (
    "where on join left right inner outer full cross natural using set values " +
    "select returning group order limit offset having union except intersect " +
    "window for fetch default as with lateral and or not into from when then " +
    "else end case is in like ilike between do conflict nothing"
  ).split(" "),
);

function walk(dir) {
  let entries;
  try {
    entries = readdirSync(join(WEB, dir), { withFileTypes: true });
  } catch {
    return [];
  }
  return entries.flatMap((e) => {
    const rel = `${dir}/${e.name}`;
    if (e.isDirectory()) return walk(rel);
    return /\.tsx?$/.test(e.name) ? [rel] : [];
  });
}

/**
 * Every string literal in a TypeScript source, as {text, start, line}.
 * Template expressions are replaced by EXPR in the parent's text, and any
 * template nested inside an expression is returned as a unit of its own.
 * Comments are skipped (they are not queries).
 */
export function stringUnits(src) {
  const units = [];
  let i = 0;
  const n = src.length;
  const lineAt = (pos) => src.slice(0, pos).split("\n").length;

  function readQuoted(q) {
    const start = i;
    i++; // opening quote
    let text = "";
    while (i < n && src[i] !== q) {
      if (src[i] === "\\") {
        text += src.slice(i, i + 2);
        i += 2;
        continue;
      }
      if (src[i] === "\n") break; // unterminated: not a string
      text += src[i++];
    }
    i++; // closing quote
    units.push({ text, start, line: lineAt(start) });
  }

  // Skip a ${ … } expression, collecting nested string literals.
  function readExpr() {
    let depth = 1;
    while (i < n && depth > 0) {
      const c = src[i];
      if (c === "`") readTemplate();
      else if (c === "'" || c === '"') readQuoted(c);
      else if (c === "/" && src[i + 1] === "/") skipLine();
      else if (c === "/" && src[i + 1] === "*") skipBlock();
      else {
        if (c === "{") depth++;
        else if (c === "}") depth--;
        i++;
      }
    }
  }

  function readTemplate() {
    const start = i;
    i++; // opening backtick
    let text = "";
    while (i < n && src[i] !== "`") {
      if (src[i] === "\\") {
        text += src.slice(i, i + 2);
        i += 2;
        continue;
      }
      if (src[i] === "$" && src[i + 1] === "{") {
        i += 2;
        readExpr();
        text += EXPR;
        continue;
      }
      text += src[i++];
    }
    i++; // closing backtick
    units.push({ text, start, line: lineAt(start) });
  }

  function skipLine() {
    while (i < n && src[i] !== "\n") i++;
  }
  function skipBlock() {
    i += 2;
    while (i < n && !(src[i] === "*" && src[i + 1] === "/")) i++;
    i += 2;
  }

  while (i < n) {
    const c = src[i];
    if (c === "/" && src[i + 1] === "/") skipLine();
    else if (c === "/" && src[i + 1] === "*") skipBlock();
    else if (c === "`") readTemplate();
    else if (c === "'" || c === '"') readQuoted(c);
    else i++;
  }
  return units.sort((a, b) => a.start - b.start);
}

function stripSqlComments(text) {
  return text.replace(/\/\*[\s\S]*?\*\//g, " ").replace(/--[^\n]*/g, " ");
}

const tableAlt = SCOPED_TABLES.join("|");
const scopedRef = new RegExp(
  `\\b(FROM|JOIN|INTO|UPDATE)\\s+(?:ONLY\\s+)?(?:public\\.)?(${tableAlt})\\b(?:\\s+(?:AS\\s+)?([A-Za-z_][A-Za-z0-9_]*))?`,
  "gi",
);
const anyRef = /\b(?:FROM|JOIN|UPDATE)\s+(?:ONLY\s+)?(?:public\.)?([A-Za-z_][A-Za-z0-9_]*)/gi;
const exprRef = new RegExp(`\\b(FROM|JOIN|INTO|UPDATE)\\s+${EXPR}`, "i");
const SQL_HINT = /\b(SELECT|INSERT|UPDATE|DELETE|WITH)\b/i;

/** The gaps in one statement unit, as human-readable strings. */
export function unitGaps(rawText) {
  const text = stripSqlComments(rawText);
  if (!SQL_HINT.test(text)) return [];
  const gaps = [];

  const tablesInUnit = new Set();
  for (const m of text.matchAll(anyRef)) tablesInUnit.add(m[1].toLowerCase());

  for (const m of text.matchAll(scopedRef)) {
    const table = m[2].toLowerCase();
    let alias = m[3] ? m[3].toLowerCase() : null;
    if (alias && (NOT_ALIAS.has(alias) || m[1].toUpperCase() === "INTO")) alias = null;
    const bare = /(^|[^.\w])tenant_id\b/i.test(text);
    let ok;
    if (alias) {
      ok =
        new RegExp(`\\b${alias}\\.tenant_id\\b`, "i").test(text) ||
        (bare && tablesInUnit.size === 1);
    } else {
      ok = bare || new RegExp(`\\b${table}\\.tenant_id\\b`, "i").test(text);
    }
    if (!ok) {
      const who = alias ? `${table} ${alias}` : table;
      gaps.push(`${m[1].toUpperCase()} ${who} — no ${alias || table}.tenant_id filter in this query`);
    }
  }
  if (exprRef.test(text)) {
    gaps.push("table name comes from an expression — can't check its tenant_id filter");
  }
  return gaps;
}

/** Gaps in one source file: {refs, gaps: [{line, gap}]}. */
export function fileGaps(src) {
  const lines = src.split("\n");
  const out = [];
  let refs = 0;
  for (const u of stringUnits(src)) {
    const text = stripSqlComments(u.text);
    if (!SQL_HINT.test(text)) continue;
    refs += [...text.matchAll(scopedRef)].length;
    const gaps = unitGaps(u.text);
    if (!gaps.length) continue;
    const above = lines.slice(Math.max(0, u.line - 4), u.line).join("\n");
    if (ALLOW.test(u.text) || ALLOW.test(above)) continue;
    for (const gap of gaps) out.push({ line: u.line, gap });
  }
  return { refs, gaps: out };
}

function main() {
  const FILES = [...walk("app"), ...walk("lib")].sort();
  let refs = 0;
  const gaps = [];
  for (const rel of FILES) {
    let text;
    try {
      text = readFileSync(join(WEB, rel), "utf8");
    } catch {
      continue;
    }
    const r = fileGaps(text);
    refs += r.refs;
    for (const g of r.gaps) gaps.push(`${rel}:${g.line}  ${g.gap}`);
  }

  const enforce = process.env.MINIONS_ENFORCE_TENANT_SCOPING === "1";
  console.log(`tenant-scoping: ${refs} scoped-table refs, ${gaps.length} without a tenant_id filter`);
  if (gaps.length) {
    for (const g of gaps) console.log(`  ⚠ ${g}`);
    if (enforce) {
      console.error("\nFAIL: unscoped tenant tables (MINIONS_ENFORCE_TENANT_SCOPING=1).");
      process.exit(1);
    }
    console.log("\n(non-enforcing) Set MINIONS_ENFORCE_TENANT_SCOPING=1 to fail on gaps.");
  }
}

if (process.argv[1] && fileURLToPath(import.meta.url) === process.argv[1]) main();
