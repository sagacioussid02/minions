/**
 * The project dossier on the web (openspec dossier-at-onboarding task 6).
 *
 * `pickAccepted` is the web's copy of src/minions/dossiers/accepted.py: the
 * newest dossier the owner settled (merged, or kept after declining its PR),
 * else the newest verified draft. The owner's onboarding Q&A and rejected
 * drafts never count. web/scripts/dossier-web-test.cjs pins the two together.
 *
 * Citations (design D4) render as links where there is somewhere true to go:
 * `path:start-end` to the file at the dossier's commit, `commits:a->b` to the
 * branch's history. "(inferred)" is shown as such.
 */
import { sql } from "./db";

export const QA_CREW_VERSION = "onboarding-qa/v1";

export type DossierStatus = "drafted" | "pr_open" | "merged" | "kept" | "rejected" | "superseded";

export type DossierRow = {
  id: string;
  status: DossierStatus;
  crew_version: string;
  generated_at: string;
  commit_sha: string;
  markdown: string;
  pr_url: string | null;
  pr_number: number | null;
  /** GitHub's lifecycle state as last observed by a sync/sweep, if ever. */
  gh_pr_state?: string | null;
  /** ISO stamp of that observation; absent means never confirmed. */
  last_synced_at?: string | null;
};

/**
 * The freshness bound for a GitHub observation of a dossier PR. Mirror of
 * `PR_SYNC_FRESHNESS_MS` in lib/queries.ts (and `PR_SYNC_FRESHNESS_BOUND`
 * in src/minions/sync.py): the sync sweeps run at least hourly, so an
 * observation older than this is stale — shown as stale, never silently
 * presented as current.
 */
export const DOSSIER_PR_FRESHNESS_MS = 3 * 3_600_000;

/**
 * The observation's stamp as epoch ms, or null when it cannot support any
 * state claim at all (#534 r2): missing, unparseable, or in the future.
 * An "open" record with no usable stamp is not a check that happened —
 * it renders as unconfirmed, never as "last confirmed".
 */
export function dossierPrObservationMs(
  lastSyncedAt: string | null | undefined,
  nowMs: number = Date.now(),
): number | null {
  if (!lastSyncedAt) return null;
  const t = new Date(lastSyncedAt).getTime();
  return Number.isFinite(t) && t <= nowMs ? t : null;
}

/** True only when a fresh observation confirms the dossier PR open. */
export function dossierPrConfirmedOpen(
  ghState: string | null | undefined,
  lastSyncedAt: string | null | undefined,
  nowMs: number = Date.now(),
): boolean {
  if (ghState !== "open") return false;
  const t = dossierPrObservationMs(lastSyncedAt, nowMs);
  return t !== null && nowMs - t <= DOSSIER_PR_FRESHNESS_MS;
}

const PR_UNCONFIRMED =
  "Not confirmed on GitHub yet: no check has verified this pull request's current state.";

/**
 * The dossier PR's state in words, from the observation alone (#534):
 * only a fresh "open" observation on a still-open draft may be called
 * currently open; a stale one is named stale; an open observation whose
 * draft has since settled locally is historical, not current; and any
 * state without a usable observation stamp is unconfirmed rather than
 * asserted (#534 r2).
 */
export function dossierPrStateLabel(
  ghState: string | null | undefined,
  lastSyncedAt: string | null | undefined,
  nowMs: number = Date.now(),
  draftStatus?: DossierStatus | string | null,
): string {
  const t = dossierPrObservationMs(lastSyncedAt, nowMs);
  if (t === null || !ghState) return PR_UNCONFIRMED;
  if (ghState === "open") {
    if (draftStatus != null && draftStatus !== "pr_open") {
      return "GitHub confirmed this pull request open at the last check, but the dossier has since been settled in Minions — that check is historical, not a current state.";
    }
    return nowMs - t <= DOSSIER_PR_FRESHNESS_MS
      ? "GitHub confirms this pull request is open."
      : "GitHub last confirmed this pull request open, but that check is stale — its current state is unconfirmed.";
  }
  if (ghState === "merged") return "GitHub reports this pull request was merged.";
  if (ghState === "closed") return "GitHub reports this pull request is closed.";
  if (ghState === "nonexistent") return "GitHub reports this pull request no longer exists.";
  return PR_UNCONFIRMED;
}

const SETTLED: DossierStatus[] = ["merged", "kept"];
const VERIFIED: DossierStatus[] = ["drafted", "pr_open"];

export function pickAccepted(rows: DossierRow[]): DossierRow | null {
  const crew = rows.filter((r) => r.crew_version !== QA_CREW_VERSION);
  for (const statuses of [SETTLED, VERIFIED]) {
    const found = crew.filter((r) => statuses.includes(r.status));
    if (found.length > 0) {
      return found.reduce((a, b) => (Date.parse(b.generated_at) > Date.parse(a.generated_at) ? b : a));
    }
  }
  return null;
}

/** Section titles in the v2 order (D2); v1 dossiers have a subset. */
export const SECTION_TITLES = [
  "Purpose",
  "Functional requirements",
  "Non-functional requirements",
  "Build & run",
  "Infra & deploy topology",
  "Branching & working agreements",
  "Architecture",
  "Data model & flows",
  "Security posture",
  "Hot spots",
  "Tech-debt register",
  "Recent incidents",
  "Open questions",
] as const;

export type DossierSectionText = { title: string; body: string };

function stripFrontmatter(md: string): string {
  if (md.startsWith("---\n")) {
    const end = md.indexOf("\n---\n", 4);
    if (end >= 0) return md.slice(end + 5);
  }
  return md;
}

/** The dossier's known sections, in the order they appear, empty ones dropped. */
export function dossierSections(markdown: string): DossierSectionText[] {
  const lines = stripFrontmatter(markdown).split("\n");
  const out: DossierSectionText[] = [];
  let current: { title: string; lines: string[] } | null = null;
  for (const line of lines) {
    const m = /^# (.+?)\s*$/.exec(line);
    const title = m ? SECTION_TITLES.find((t) => m[1].startsWith(t)) : undefined;
    if (title) {
      if (current) out.push({ title: current.title, body: current.lines.join("\n").trim() });
      current = { title, lines: [] };
    } else if (current) {
      current.lines.push(line);
    }
  }
  if (current) out.push({ title: current.title, body: current.lines.join("\n").trim() });
  return out.filter((s) => s.body !== "");
}

export type Piece =
  | { kind: "text"; text: string }
  | { kind: "code"; text: string }
  | { kind: "cite"; label: string; href: string | null }
  | { kind: "inferred" };

const PATH_CITE = /^([A-Za-z0-9_./-]+\.[A-Za-z0-9]+):(\d+)(?:-(\d+))?$/;
const COMMITS_CITE = /^commits:([^\s]+)->([^\s]+)$/;

function cite(token: string, repo: string | null, sha: string): Piece {
  const path = PATH_CITE.exec(token);
  if (path) {
    const [, file, start, end] = path;
    const lines = end && end !== start ? `#L${start}-L${end}` : `#L${start}`;
    return {
      kind: "cite",
      label: token,
      href: repo && /^[0-9a-f]{7,40}$/i.test(sha) ? `https://github.com/${repo}/blob/${sha}/${file}${lines}` : null,
    };
  }
  const commits = COMMITS_CITE.exec(token);
  if (commits) {
    return {
      kind: "cite",
      label: `merges ${commits[1]} → ${commits[2]}`,
      href: repo ? `https://github.com/${repo}/commits/${encodeURIComponent(commits[2])}` : null,
    };
  }
  if (token.startsWith("branch-protection:")) {
    return { kind: "cite", label: `branch protection on ${token.slice(18)}`, href: null };
  }
  if (token === "github:default-branch") return { kind: "cite", label: "repository settings", href: null };
  if (token === "owner:onboarding") return { kind: "cite", label: "your onboarding answers", href: null };
  return { kind: "code", text: token };
}

/** One line of dossier text as plain text, code, citations and "(inferred)" marks. */
export function linePieces(line: string, repo: string | null, sha: string): Piece[] {
  const out: Piece[] = [];
  const re = /`([^`]+)`|\(inferred\)/g;
  let last = 0;
  for (let m = re.exec(line); m; m = re.exec(line)) {
    if (m.index > last) out.push({ kind: "text", text: line.slice(last, m.index) });
    out.push(m[1] !== undefined ? cite(m[1], repo, sha) : { kind: "inferred" });
    last = m.index + m[0].length;
  }
  if (last < line.length) out.push({ kind: "text", text: line.slice(last) });
  return out;
}

export type DossierAsk = {
  id: string;
  status: string;
  blocked: string | null;
};

export type ProjectDossier = {
  dossier: DossierRow | null;
  repo: string | null;
  ask: DossierAsk | null;
  /** The newest analysis job; its run has the same id. */
  analysisRunId: string | null;
  analysisStatus: string | null;
};

type Sql = (strings: TemplateStringsArray, ...values: unknown[]) => Promise<unknown>;

function iso(v: unknown): string {
  return v instanceof Date ? v.toISOString() : String(v);
}

export async function loadProjectDossier(
  tenantId: string,
  project: { slug: string; name: string },
  db: Sql = sql(),
): Promise<ProjectDossier> {
  const rows = (await db`
    SELECT id::text, status, generated_at, commit_sha, pr_url, pr_number,
           COALESCE(payload->>'crew_version', 'discoverer/v1') AS crew_version,
           COALESCE(payload->>'markdown', '') AS markdown,
           payload->>'gh_pr_state' AS gh_pr_state,
           payload->>'last_synced_at' AS last_synced_at
    FROM dossier_drafts
    WHERE tenant_id = ${tenantId}::uuid AND project = ${project.name}
    ORDER BY generated_at DESC
    LIMIT 50
  `) as Array<Omit<DossierRow, "generated_at"> & { generated_at: unknown }>;
  const dossier = pickAccepted(rows.map((r) => ({ ...r, generated_at: iso(r.generated_at) })));

  const repoRows = (await db`
    SELECT manifest_json->'source'->>'repo' AS repo FROM tenant_projects
    WHERE tenant_id = ${tenantId}::uuid AND project = ${project.slug}
  `) as Array<{ repo: string | null }>;
  const repo = repoRows[0]?.repo && /^[\w.-]+\/[\w.-]+$/.test(repoRows[0].repo) ? repoRows[0].repo : null;

  const asks = (await db`
    SELECT id::text, status, payload->>'dossier_merge_blocked' AS blocked
    FROM decisions
    WHERE tenant_id = ${tenantId}::uuid AND project = ${project.name} AND type = 'dossier_merge'
    ORDER BY created_at DESC
    LIMIT 1
  `) as DossierAsk[];

  const jobs = (await db`
    SELECT id::text, status FROM jobs
    WHERE tenant_id = ${tenantId}::uuid AND project = ${project.slug} AND kind = 'dossier_analysis'
    ORDER BY created_at DESC
    LIMIT 1
  `) as Array<{ id: string; status: string }>;

  return {
    dossier,
    repo,
    ask: asks[0] ?? null,
    analysisRunId: jobs[0]?.id ?? null,
    analysisStatus: jobs[0]?.status ?? null,
  };
}

/** What the dossier's state is, in words (no dates, no promises). */
export function dossierState(d: DossierRow | null, ask: DossierAsk | null, analysisStatus: string | null): string {
  if (!d) {
    if (analysisStatus === "pending" || analysisStatus === "running") return "The crew is reading the code.";
    if (analysisStatus === "dead") return "The crew could not finish reading the code. It will try again with the next analysis.";
    return "No dossier yet.";
  }
  if (d.status === "merged") return "Merged into the repo.";
  if (d.status === "kept") return "You declined the pull request; the crew still uses this dossier.";
  if (ask?.status === "pending") {
    // #534: only a fresh GitHub observation may be called open; the ask
    // alone proves the crew opened a PR, not its current state.
    return dossierPrConfirmedOpen(d.gh_pr_state, d.last_synced_at)
      ? "Waiting for you: GitHub confirms the pull request is open."
      : "Waiting for you: the crew opened a pull request, but GitHub has not confirmed its current state.";
  }
  if (ask?.status === "approved") {
    return ask.blocked ? `Approved, not merged: ${ask.blocked}` : "Approved; the crew merges it on its next pass.";
  }
  if (!d.pr_url) return "Kept in Minions; no pull request.";
  return dossierPrConfirmedOpen(d.gh_pr_state, d.last_synced_at)
    ? "The pull request is open."
    : "The crew opened a pull request; GitHub has not confirmed its current state.";
}
