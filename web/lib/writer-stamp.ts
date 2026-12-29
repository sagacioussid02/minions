/**
 * Writer stamps for web writes (One Source of Truth PR 5 task 10).
 *
 * The web counterpart of Python's `writer_payload` (PR 1): every
 * attributable web write — decisions, provisioning, project creation,
 * job enqueueing, onboarding — carries which fleet wrote it ("web"),
 * from which deployment commit, into which database. The db label
 * mirrors the Python format (`endpoint/database|expectation`): the
 * endpoint is the connection host's first label (Neon's branch id,
 * `-pooler` normalized away) and the database is the URL's database
 * name — never the connection string or any credential. The web makes
 * no expected-identity claim, so its expectation reads
 * "no-expectation", exactly as an unconfigured Python deployment's
 * does.
 */
import { buildInfo } from "./build-info";

export type WriterStamp = {
  writer_fleet: string;
  writer_commit: string;
  writer_db: string;
};

function dbLabel(): string {
  const raw = process.env.DATABASE_URL || process.env.MINIONS_DATABASE_URL || "";
  try {
    const url = new URL(raw);
    let endpoint = url.hostname.split(".")[0] ?? "";
    if (endpoint.endsWith("-pooler")) endpoint = endpoint.slice(0, -"-pooler".length);
    const database = url.pathname.replace(/^\//, "") || "unknown";
    return `${endpoint}/${database}|no-expectation`;
  } catch {
    return "unknown|no-expectation";
  }
}

let cached: WriterStamp | null = null;

export function writerStamp(): WriterStamp {
  if (cached) return cached;
  const sha =
    process.env.MINIONS_BUILD_COMMIT || process.env.VERCEL_GIT_COMMIT_SHA || "";
  cached = {
    writer_fleet: "web",
    writer_commit: sha || buildInfo().commit,
    writer_db: dbLabel(),
  };
  return cached;
}
