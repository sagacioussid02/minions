/**
 * "When minions started": 2 to 3 plain points from a project's baseline
 * (project-direction A1). Facts only; a fact the baseline does not know
 * (null) is left out, never guessed.
 */

export type BaselineFacts = {
  languages?: Record<string, number>;
  package_files?: string[];
  ci_files?: string[];
  has_ci?: boolean | null;
  has_tests?: boolean | null;
  has_readme?: boolean | null;
  stage?: string | null;
  open_issues?: number | null;
};

export type Baseline = {
  source: "onboarding" | "reconstructed";
  captured_at: string;
  facts: BaselineFacts;
};

const LANGUAGE: Record<string, string> = {
  ts: "TypeScript", tsx: "TypeScript", js: "JavaScript", jsx: "JavaScript", mjs: "JavaScript",
  cjs: "JavaScript", py: "Python", go: "Go", rs: "Rust", rb: "Ruby", java: "Java",
  kt: "Kotlin", swift: "Swift", c: "C", h: "C", cpp: "C++", hpp: "C++", cs: "C#",
  vue: "Vue", svelte: "Svelte", sql: "SQL", sh: "Shell", css: "CSS", scss: "CSS",
};

/** Languages by source-file count, merged by name, most files first. */
export function languageSummary(languages: Record<string, number> = {}): {
  names: string[];
  files: number;
} {
  const byName = new Map<string, number>();
  let files = 0;
  for (const [ext, n] of Object.entries(languages)) {
    files += n;
    const name = LANGUAGE[ext] ?? ext;
    byName.set(name, (byName.get(name) ?? 0) + n);
  }
  const names = [...byName.entries()].sort((a, b) => b[1] - a[1]).map(([name]) => name);
  return { names, files };
}

function list(items: string[]): string {
  if (items.length <= 1) return items.join("");
  return `${items.slice(0, -1).join(", ")} and ${items[items.length - 1]}`;
}

export function baselinePoints(facts: BaselineFacts): string[] {
  const points: string[] = [];
  const { names, files } = languageSummary(facts.languages);
  if (files === 0 && (facts.package_files ?? []).length === 0) {
    points.push("No source code yet");
  } else if (names.length > 0) {
    const shown = names.slice(0, 2);
    const more = names.length > 2 ? ` and ${names.length - 2} more` : "";
    points.push(`${list(shown)}${more}, ${files} source file${files === 1 ? "" : "s"}`);
  }

  const had: string[] = [];
  const lacked: string[] = [];
  const sort = (v: boolean | null | undefined, label: string) => {
    if (v === true) had.push(label);
    else if (v === false) lacked.push(label);
  };
  sort(facts.has_tests, "tests");
  sort(facts.has_readme, "a README");
  sort(facts.has_ci, "CI");
  const parts: string[] = [];
  if (had.length) parts.push(`had ${list(had)}`);
  if (lacked.length) parts.push(`no ${list(lacked.map((l) => l.replace(/^a /, "")))}`);
  if (parts.length) {
    const s = parts.join("; ");
    points.push(s[0].toUpperCase() + s.slice(1));
  }

  if (facts.stage === "fresh") points.push("Classified as a fresh repo");
  else if (facts.stage === "poc_ready") points.push("Classified as a working proof of concept");
  else if (typeof facts.open_issues === "number") {
    points.push(`${facts.open_issues} open issue${facts.open_issues === 1 ? "" : "s"}`);
  }
  return points.slice(0, 3);
}

export function baselineNote(b: Baseline): string | null {
  return b.source === "reconstructed" ? "Reconstructed from the repo before the first sprint proposal" : null;
}
