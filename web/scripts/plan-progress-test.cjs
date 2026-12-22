/* eslint-disable @typescript-eslint/no-require-imports */
// leadership-kpis task 5: progress against the ten-sprint plan, and what is next.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

const WEB = path.join(__dirname, "..");
const out = ts.transpileModule(fs.readFileSync(path.join(WEB, "lib/plan-progress.ts"), "utf8"), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
}).outputText;
const m = {};
const stub = {
  "@/lib/crew-context": { planSource: (v, s) => `direction v${v}, ${s === "approved" ? "approved" : "draft, not approved yet"}` },
  "@/lib/kpis": { formatValue: (v, u) => (u === "%" ? `${v} %` : u ? `${v} ${u}` : String(v)) },
  "@/lib/sprint-audit": { auditLine: (a) => `Sprint ${a.sprint_number} was judged ${a.verdict}.` },
  "@/lib/settings": {},
  "@/lib/upcoming-rituals": {},
};
vm.runInNewContext(out, { exports: m, Math, Number, Object, Array, JSON, Promise, require: (n) => stub[n] ?? require(n) });

const body = {
  vision: "A tool people trust",
  starts_at_sprint: 4,
  milestones: [
    { name: "Foundation", theme: "make it work", sprints: [1, 3] },
    { name: "Launch", theme: "make it public", sprints: [4, 7] },
    { name: "Growth", theme: "make it grow", sprints: [8, 10] },
  ],
};
const base = { direction: { version: 2, status: "approved", body }, currentSprint: 6, goals: [], audits: [], kpis: null, outcomes: [], rituals: [] };

test("where the project is in the plan, in absolute sprint numbers", () => {
  const p = m.buildPlanProgress(base);
  assert.deepEqual([p.sprint.current, p.sprint.inPlan, p.milestone.name, p.milestone.from, p.milestone.to], [6, 3, "Foundation", 4, 6]);
  assert.match(m.progressLines(p).join(" "), /sprint 6, which is sprint 3 of 10, in Foundation \(sprints 4 to 6\)/);
});

test("the last sprint of a milestone says what starts next", () => {
  const p = m.buildPlanProgress({ ...base, currentSprint: 6 });
  assert.ok(p.next.some((l) => /last of Foundation; Launch starts with sprint 7/.test(l)));
});

test("no plan, an unapproved plan and a finished plan are each said plainly", () => {
  assert.match(m.progressLines(m.buildPlanProgress({ ...base, direction: null }))[0], /no ten-sprint plan yet/);
  assert.equal(m.buildPlanProgress({ ...base, direction: { version: 1, status: "draft", body } }).plan.state, "draft");
  const past = m.buildPlanProgress({ ...base, currentSprint: 15 });
  assert.equal(past.sprint.pastHorizon, true);
  assert.ok(past.next.some((l) => /run its course/.test(l)));
});

test("a thin sprint, the owner's goal and the next ritual are what happens next", () => {
  const p = m.buildPlanProgress({
    ...base,
    goals: [{ sprint: 7, text: "Ship onboarding" }, { sprint: 2, text: "old" }],
    audits: [{ decision_id: "d", sprint_number: 6, verdict: "thin", reasons: [{ text: "1 of 4 shipped", prs: [] }], closed_by: "all_tasks_ended", created_at: "2026-12-20" }],
    rituals: [{ label: "Sprint planning", when: "Wed 7:00 AM" }],
  });
  assert.equal(p.goals.length, 1); // the sprint-2 goal is behind us
  assert.deepEqual(Array.from(p.next.slice(0, 2)), ["Sprint planning: Wed 7:00 AM", "Sprint 7 goal, set by you: Ship onboarding"]);
  assert.ok(p.next.some((l) => /judged thin: the next plan has to say what it does/.test(l)));
  assert.match(m.progressLines(p).join(" "), /1 of 4 shipped/);
});

test("the page and the Product Owner read the same view", () => {
  const page = fs.readFileSync(path.join(WEB, "app/hq/projects/[slug]/page.tsx"), "utf8");
  assert.match(page, /<PlanProgressPanel progress=\{progress\}/);
  const route = fs.readFileSync(path.join(WEB, "app/api/pm-answer/route.ts"), "utf8");
  assert.match(route, /progressLines\(await loadPlanProgress\(/);
});
