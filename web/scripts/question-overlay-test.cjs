/* eslint-disable @typescript-eslint/no-require-imports */
// question-overlays task 3: the overlay shows the owner's waiting questions,
// nearest deadline first, each with what it holds up.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

const WEB = path.join(__dirname, "..");
function load(file, imports = {}) {
  const compiled = ts.transpileModule(fs.readFileSync(path.join(WEB, file), "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const mod = {};
  vm.runInNewContext(compiled, {
    exports: mod, JSON, Math, Object, Map, Set, Date, Number, String, URLSearchParams,
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return mod;
}
const ov = load("lib/question-overlay.ts", { "./questions-waiting": load("lib/questions-waiting.ts") });
const qw = load("lib/questions-waiting.ts");
const qs = load("lib/question-snooze.ts");

test("blocksOf: stored scope first, else derived like Python", () => {
  assert.equal(ov.blocksOf({ blocks: "pr:u", related_pr_url: "v" }), "pr:u");
  assert.equal(ov.blocksOf({ kind: "sprint_goal", goal_sprint: 4 }), "sprint_goal:4");
  assert.equal(ov.blocksOf({ direction_id: "d" }), "direction:d");
  assert.equal(ov.blocksOf({ related_pr_url: "u", related_decision_id: "x" }), "pr:u");
  assert.equal(ov.blocksOf({ related_decision_id: "x" }), "decision:x");
  assert.equal(ov.blocksOf({}), "nothing");
});

test("what waits is said in words", () => {
  assert.match(ov.blocksWords("pr:https://github.com/o/r/pull/21"), /Pull request #21 does not merge/);
  assert.match(ov.blocksWords("sprint_goal:5"), /sprint 5 waits; planning goes on/);
  assert.match(ov.blocksWords("direction:x"), /sprints go on/);
  assert.match(ov.blocksWords("nothing"), /carries on/);
});

const q = (id, decide_at, created_at = "2026-12-01T00:00:00Z") =>
  ov.toWaiting({ id, project: "p", status: "asked", payload: { question: id, decide_at, created_at } });

test("nearest deadline first, none last", () => {
  const out = ov.orderWaiting([q("c", null), q("b", "2026-12-20T00:00:00Z"), q("a", "2026-12-19T00:00:00Z")]);
  assert.equal(out.map((x) => x.id).join(), "a,b,c");
});

test("Not now hides it for the session only", () => {
  const all = [q("a", null), q("b", null)];
  assert.equal(ov.visible(all, ["a"]).map((x) => x.id).join(), "b");
});

const snapshotRow = (over = {}) => ({
  total: 1, next_decide: null, high_risk: 0, next_drop: null, merge_requests: 1,
  question_rows: [{ id: "1", project: "p", status: "escalated", created_at: "2026-12-01T00:00:00Z",
    payload: JSON.stringify({ question: "Q", why: "W", default_answer: "D" }),
    cursor: "infinity|2026-12-01T00:00:00.000000Z|1" }],
  question_after: 1,
  merge_rows: [{ id: "2", project: "p", status: "asked", created_at: "2026-12-02T00:00:00Z",
    payload: { question: "Merge?", kind: "merge_pr", decide_at: "2026-12-20T00:00:00Z" },
    cursor: "2026-12-20T00:00:00.000000Z|2026-12-02T00:00:00.000000Z|2" }],
  merge_after: 1,
  ...over,
});

test("loads only the tenant's waiting, unanswered questions, counts and rows in one statement (#789, #804)", async () => {
  const texts = [];
  let values = [];
  const db = async (strings, ...v) => {
    texts.push(strings.join("?"));
    values = v;
    return [snapshotRow()];
  };
  const out = await ov.loadWaiting(db, "t-1");
  assert.equal(texts.length, 1); // one snapshot, never a count and a list read apart
  assert.match(texts[0], /status IN \('open', 'escalated', 'asked'\)/);
  assert.match(texts[0], /payload->>'answer' IS NULL/);
  assert.equal(values[0], "t-1");
  // One priority across both kinds: the merge request's deadline comes first.
  assert.equal(out.questions.map((q) => q.id).join(), "2,1");
  assert.equal(out.questions[1].default_answer, "D");
  assert.equal(out.questions[1].blocks, "nothing");
  assert.equal(out.counts.mergeRequests, 1);
  assert.equal(JSON.stringify(out.remaining), JSON.stringify({ questions: 0, merges: 0 }));
});

test("a kind past the page says how many more wait and where to continue (#804)", async () => {
  const db = async () => [snapshotRow({ total: 201, question_after: 201 })];
  const out = await ov.loadWaiting(db, "t-1");
  assert.equal(out.remaining.questions, 200);
  assert.equal(out.next.questions, "infinity|2026-12-01T00:00:00.000000Z|1");
  assert.equal(out.next.merges, null);
  // A continuation passes the cursor apart into the keyset predicate.
  let values = [];
  await ov.loadWaiting(async (s, ...v) => { values = v; return [snapshotRow()]; }, "t-1", { questions: out.next.questions });
  assert.ok(values.includes("2026-12-01T00:00:00.000000Z"));
  assert.ok(values.includes("infinity"));
});

test("the overlay's 1 of N is Home's count, merge requests apart (#789)", () => {
  const counts = { total: 33, mergeRequests: 6, nextDecide: null, highRisk: 0, nextDrop: null };
  assert.equal(ov.positionWords({ kind: null }, counts), "1 of 33 questions");
  assert.equal(ov.positionWords({ kind: "merge_pr" }, counts), "1 of 6 merge requests");
  assert.equal(ov.positionWords({ kind: null }, { ...counts, total: 1 }), null);
  assert.equal(ov.positionWords({ kind: null }, null), null);
  const comp = fs.readFileSync(path.join(WEB, "components/hq/QuestionOverlay.tsx"), "utf8");
  assert.doesNotMatch(comp, /1 of \{shown\.length\}/);
  assert.doesNotMatch(comp, /ready (for you )?to merge/);
});

test("the overlay reads again after an answer and never guesses a count (#804)", () => {
  const comp = fs.readFileSync(path.join(WEB, "components/hq/QuestionOverlay.tsx"), "utf8");
  assert.doesNotMatch(comp, /Math\.max\(/); // no local decrement
  assert.match(comp, /setState\(\(cur\) => freshState\(cur\)\)/); // a fresh snapshot after answering
  assert.match(comp, /kindsToRead\(/); // next page only for the kinds that may outrank the top row
  assert.match(comp, /topToShow\(/);
});

test("the overlay is non-modal and mounted on every HQ page", () => {
  const comp = fs.readFileSync(path.join(WEB, "components/hq/QuestionOverlay.tsx"), "utf8");
  assert.doesNotMatch(comp, /aria-modal|role="dialog"|inset-0/);
  assert.match(comp, /Go with the default/);
  assert.match(comp, /Not now/);
  const layout = fs.readFileSync(path.join(WEB, "app/hq/layout.tsx"), "utf8");
  assert.match(layout, /<QuestionOverlay \/>/);
});

test("cursors parse only in the one format, and order as the SQL does (#804)", () => {
  assert.equal(JSON.stringify(qw.parseCursor("infinity|2026-12-01T00:00:00.000000Z|ab-1")),
    JSON.stringify({ k: "infinity", c: "2026-12-01T00:00:00.000000Z", id: "ab-1" }));
  for (const bad of ["", "x", "a|b|c", "infinity|infinity|1", "2026-12-01|2026-12-01T00:00:00.000000Z|1",
    "infinity|2026-12-01T00:00:00.000000Z|1;drop", "infinity|2026-12-01T00:00:00.000000Z|1|2"]) {
    assert.equal(qw.parseCursor(bad), null, bad);
  }
  const rows = ["infinity|2026-12-01T00:00:00.000000Z|b", "2026-12-31T00:00:00.000000Z|2026-12-02T00:00:00.000000Z|z",
    "infinity|2026-12-01T00:00:00.000000Z|a", "2026-12-20T00:00:00.000000Z|2026-12-03T00:00:00.000000Z|y"]
    .map((cursor) => ({ cursor }));
  assert.equal([...rows].sort(qw.byPriority).map((r) => r.cursor.slice(-1)).join(""), "yzab");
  assert.equal(qw.countWords({ total: 1, mergeRequests: 2 }), "1 question waiting on you · 2 merge requests waiting on you");
});


// #804 r3 (Dot): continuing pages, against the real snapshot SQL in PGlite.
async function pglite(t) {
  let PGlite;
  try {
    ({ PGlite } = require("@electric-sql/pglite"));
  } catch {
    t.skip("PGlite not installed");
    return null;
  }
  const db = new PGlite();
  await db.exec(`CREATE TABLE questions (id uuid PRIMARY KEY, tenant_id uuid, project text, status text,
    created_at timestamptz, payload jsonb)`);
  const tagged = async (strings, ...vals) => {
    let text = strings[0];
    for (let i = 1; i < strings.length; i++) text += `$${i}` + strings[i];
    return (await db.query(text, vals)).rows;
  };
  return { db, tagged };
}
const TID = "00000000-0000-4000-8000-0000000000aa";
const uid = (n) => `00000000-0000-4000-8000-${String(n).padStart(12, "0")}`;
async function seed(db, n, { merge = false, decide = () => null, base = 0 } = {}) {
  const values = [];
  for (let i = 0; i < n; i++) {
    const created = new Date(Date.UTC(2026, 11, 1) + (base + i) * 1000).toISOString();
    const payload = { question: `${merge ? "m" : "q"}${i + 1}`, created_at: created };
    if (merge) payload.kind = "merge_pr";
    const d = decide(i);
    if (d) payload.decide_at = d;
    values.push(`('${uid(base + i + 1)}', '${TID}', 'p', 'asked', '${created}', '${JSON.stringify(payload)}'::jsonb)`);
  }
  await db.exec(`INSERT INTO questions VALUES ${values.join(",")}`);
}
// Drive the overlay's loop as the component does: read what kindsToRead asks, fold it in.
async function settle(state, hidden, fetchPage, max = 20) {
  const reads = [];
  for (let i = 0; i < max; i++) {
    const kinds = ov.kindsToRead(state, hidden);
    if (!kinds.length) return { state, reads };
    const req = ov.pageRequest(state, kinds);
    reads.push(req);
    state = ov.absorb(state, state.gen, await fetchPage(req));
  }
  throw new Error("the overlay kept reading");
}

test("201 questions and 401 merge requests, all put away: three reads, no restart, no doubles (#804 r3)", async (t) => {
  const pg = await pglite(t);
  if (!pg) return;
  await seed(pg.db, 201);
  await seed(pg.db, 401, { merge: true, base: 1000 });
  const fetchPage = (req) => ov.loadWaiting(pg.tagged, TID, req);
  // First read: page one of both kinds, and the top row is safe to show.
  let { state, reads } = await settle(ov.freshState(null), [], fetchPage);
  assert.equal(reads.length, 1);
  assert.equal(JSON.stringify(reads[0]), "{}");
  assert.equal(state.rows.length, 400);
  assert.equal(ov.topToShow(state, []).question, "q1");
  // Put every row away, as Not now does, and keep putting away whatever comes.
  let hidden = state.rows.map((x) => x.id);
  const all = [...reads];
  for (;;) {
    const kinds = ov.kindsToRead(state, hidden);
    if (!kinds.length) break;
    const req = ov.pageRequest(state, kinds);
    all.push(req);
    state = ov.absorb(state, state.gen, await fetchPage(req));
    hidden = state.rows.map((x) => x.id);
    assert.ok(all.length < 10, "kept reading");
  }
  assert.equal(all.length, 3, JSON.stringify(all));
  assert.equal(all[1].only, undefined); // both kinds had more
  assert.ok(all[1].questions && all[1].merges);
  assert.equal(all[2].only, "merges"); // the questions were done: never read again from the start
  assert.equal(all[2].questions, undefined);
  assert.equal(state.rows.length, 602);
  assert.equal(new Set(state.rows.map((x) => x.id)).size, 602);
  assert.ok(state.place.questions.done && state.place.merges.done);
  assert.equal(ov.topToShow(state, hidden), null);
  assert.equal(ov.kindsToRead(state, hidden).length, 0); // no more reads, ever
  assert.equal(state.counts.total, 201);
  assert.equal(state.counts.mergeRequests, 401);
  await pg.db.close();
});

test("an earlier-deadline question on page two shows before later merge requests on page one (#804 r3)", async (t) => {
  const pg = await pglite(t);
  if (!pg) return;
  const at = (min) => new Date(Date.UTC(2027, 0, 1) + min * 60000).toISOString();
  await seed(pg.db, 201, { decide: (i) => at(i) });
  await seed(pg.db, 5, { merge: true, base: 1000, decide: (i) => at(300 + i) });
  const fetchPage = (req) => ov.loadWaiting(pg.tagged, TID, req);
  let { state } = await settle(ov.freshState(null), [], fetchPage);
  assert.ok(state.place.merges.done);
  // Put away the first 200 questions: the merge requests held are on top, but q201 outranks them.
  const hidden = state.rows.filter((x) => !ov.isMergePrompt(x)).map((x) => x.id);
  assert.equal(hidden.length, 200);
  assert.equal(ov.topToShow(state, hidden), null); // not shown until the questions' next page is read
  assert.equal(JSON.stringify(ov.kindsToRead(state, hidden)), JSON.stringify(["questions"]));
  const out = await settle(state, hidden, fetchPage);
  assert.equal(out.reads.length, 1);
  assert.equal(out.reads[0].only, "questions");
  assert.equal(ov.topToShow(out.state, hidden).question, "q201");
  await pg.db.close();
});

test("a failed read changes nothing and the retry continues where it was (#804 r3)", async (t) => {
  const pg = await pglite(t);
  if (!pg) return;
  await seed(pg.db, 250);
  const fetchPage = (req) => ov.loadWaiting(pg.tagged, TID, req);
  let { state } = await settle(ov.freshState(null), [], fetchPage);
  const hidden = state.rows.map((x) => x.id);
  const req = ov.pageRequest(state, ov.kindsToRead(state, hidden));
  // The read fails (the component catches it and shows the error): state is untouched.
  const before = JSON.stringify(state);
  const failing = async () => { throw new Error("503"); };
  try {
    state = ov.absorb(state, state.gen, await failing(req));
  } catch {
    // the component shows "Couldn't load the next questions" and waits for Try again
  }
  assert.equal(JSON.stringify(state), before);
  // Retry: the same cursor, not page one.
  const again = ov.pageRequest(state, ov.kindsToRead(state, hidden));
  assert.equal(JSON.stringify(again), JSON.stringify(req));
  assert.ok(again.questions);
  const out = await settle(state, hidden, fetchPage);
  assert.equal(out.state.rows.length, 250);
  assert.equal(ov.topToShow(out.state, hidden).question, "q201");
  await pg.db.close();
});

test("a read from before a fresh start is dropped, and a read that moves no cursor stops the overlay (#804 r3)", async () => {
  const row = (id, cursor, kind = null) => ({ ...ov.toWaiting({ id, project: "p", status: "asked", payload: { question: id, kind }, cursor }) });
  const load = (rows, next, fetched = ["questions", "merges"]) => ({
    questions: rows, counts: { total: 9, mergeRequests: 1, nextDecide: null, highRisk: 0, nextDrop: null },
    remaining: { questions: 1, merges: 0 }, next, fetched,
  });
  const c = (n) => `infinity|2026-12-01T00:00:0${n}.000000Z|${n}`;
  let s = ov.absorb(ov.freshState(null), 1, load([row("1", c(1))], { questions: c(1), merges: null }));
  assert.equal(s.place.questions.after, c(1));
  assert.ok(s.place.merges.done);
  // An answer starts a fresh read (generation 2); the older read's answer changes nothing.
  const fresh = ov.freshState(s);
  assert.equal(fresh.gen, 2);
  assert.equal(ov.absorb(fresh, 1, load([row("9", c(9))], { questions: null, merges: null })), fresh);
  // A read that moves no cursor counts as a stall; after MAX_STALLS the overlay stops reading.
  const stuck = load([], { questions: c(1), merges: null }, ["questions"]);
  s = ov.absorb(s, s.gen, stuck);
  assert.equal(s.stalls, 1);
  s = ov.absorb(s, s.gen, stuck);
  assert.equal(s.stalls, ov.MAX_STALLS);
  assert.equal(ov.kindsToRead(s, ["1"]).length, 0);
  // A cursor never moves back.
  const back = ov.absorb({ ...s, stalls: 0 }, s.gen, load([], { questions: c(0), merges: null }, ["questions"]));
  assert.equal(back.place.questions.after, c(1));
  // The route refuses a cursor it can't read rather than read page one.
  const route = fs.readFileSync(path.join(WEB, "app/api/questions/waiting/route.ts"), "utf8");
  assert.match(route, /!parseCursor\(afterQ\)/);
  assert.match(route, /status: 400/);
  assert.equal(ov.requestParams({ only: "merges", merges: c(1) }), `?only=merges&after_m=${encodeURIComponent(c(1))}`);
});

test("Decisions: a later page's counts replace page one's, and a change is said, never hidden (#804 r3)", () => {
  assert.equal(qw.countsMoved({ total: 3, mergeRequests: 1 }, { total: 3, mergeRequests: 1 }), false);
  assert.equal(qw.countsMoved({ total: 3, mergeRequests: 1 }, { total: 2, mergeRequests: 1 }), true);
  assert.equal(qw.countsMoved({ total: 3, mergeRequests: 1 }, { total: 3, mergeRequests: 0 }), true);
  assert.equal(qw.countsMoved({ total: 3 }, null), false);
  const comp = fs.readFileSync(path.join(WEB, "components/decisions/CrewQuestions.tsx"), "utf8");
  assert.match(comp, /const waiting = extra\.waiting \?\? first/);
  assert.match(comp, /The counts changed while you read/);
  assert.match(comp, /couldn&apos;t be read/);
  assert.doesNotMatch(comp, /d\.remaining\?\.\[kind\] \?\? 0/); // a missing count is never zero
});

test("a snoozed question is out of the waiting list until the snooze passes (question-loop fix)", async (t) => {
  const pg = await pglite(t);
  if (!pg) return;
  const now = Date.now();
  const created = new Date(Date.UTC(2026, 11, 30)).toISOString();
  const rows = [
    [uid(1), { question: "snoozed", created_at: created, snoozed_until: new Date(now + 3600e3).toISOString() }],
    [uid(2), { question: "snooze over", created_at: created, snoozed_until: new Date(now - 3600e3).toISOString() }],
    [uid(3), { question: "never snoozed", created_at: created }],
    [uid(4), { question: "snoozed merge", kind: "merge_pr", created_at: created, snoozed_until: new Date(now + 3600e3).toISOString() }],
  ];
  const values = rows
    .map(([id, payload]) => `('${id}', '${TID}', 'p', 'asked', '${created}', '${JSON.stringify(payload)}'::jsonb)`)
    .join(",");
  await pg.db.exec(`INSERT INTO questions VALUES ${values}`);
  const load = await ov.loadWaiting(pg.tagged, TID, {});
  assert.equal(load.questions.map((q) => q.question).sort().join(","), "never snoozed,snooze over");
  // #833 r2: the counts stay canonical — a snoozed row is still an
  // unresolved owner obligation, counted in the total and told apart in
  // counts.snoozed; only the overlay's pages leave it out.
  assert.equal(load.counts.total, 3);
  assert.equal(load.counts.snoozed, 1);
  assert.equal(load.counts.mergeRequests, 1);
  await pg.db.close();
});

test("a malformed snoozed_until is no snooze and breaks nothing (#833 r2)", async (t) => {
  const pg = await pglite(t);
  if (!pg) return;
  const created = new Date(Date.UTC(2026, 11, 30)).toISOString();
  const rows = [
    [uid(1), { question: "garbage snooze", created_at: created, snoozed_until: "not-a-timestamp" }],
    [uid(2), { question: "plain", created_at: created }],
  ];
  const values = rows
    .map(([id, payload]) => `('${id}', '${TID}', 'p', 'asked', '${created}', '${JSON.stringify(payload)}'::jsonb)`)
    .join(",");
  await pg.db.exec(`INSERT INTO questions VALUES ${values}`);
  // The r1 predicate cast the stored value outright: one malformed row
  // crashed the whole snapshot and the unrelated question vanished too.
  const load = await ov.loadWaiting(pg.tagged, TID, {});
  assert.equal(load.questions.map((q) => q.question).sort().join(","), "garbage snooze,plain");
  assert.equal(load.counts.total, 2);
  assert.equal(load.counts.snoozed, 0);
  await pg.db.close();
});

test("a due question is never hidden by a snooze (#833 r2)", async (t) => {
  const pg = await pglite(t);
  if (!pg) return;
  const now = Date.now();
  const created = new Date(Date.UTC(2026, 11, 30)).toISOString();
  const rows = [
    // Snoozed while its deadline was far off; the deadline was then
    // shortened past — the row is due, so the snooze must not hide it.
    [uid(1), { question: "due after shortening", created_at: created,
      snoozed_until: new Date(now + 12 * 3600e3).toISOString(), decide_at: new Date(now - 60e3).toISOString() }],
    // Snoozed, deadline still ahead: put away as intended.
    [uid(2), { question: "snoozed not due", created_at: created,
      snoozed_until: new Date(now + 12 * 3600e3).toISOString(), decide_at: new Date(now + 30 * 60e3).toISOString() }],
  ];
  const values = rows
    .map(([id, payload]) => `('${id}', '${TID}', 'p', 'asked', '${created}', '${JSON.stringify(payload)}'::jsonb)`)
    .join(",");
  await pg.db.exec(`INSERT INTO questions VALUES ${values}`);
  const load = await ov.loadWaiting(pg.tagged, TID, {});
  assert.equal(load.questions.map((q) => q.question).join(","), "due after shortening");
  assert.equal(load.counts.total, 2);
  assert.equal(load.counts.snoozed, 1);
  await pg.db.close();
});

test("the snooze write derives its clamp inside the UPDATE (#833 r2)", async (t) => {
  const pg = await pglite(t);
  if (!pg) return;
  const now = Date.now();
  const created = new Date(now - 3600e3).toISOString();
  const rows = [
    [uid(1), "asked", { question: "already due", created_at: created, decide_at: new Date(now - 60e3).toISOString() }],
    [uid(2), "asked", { question: "deadline in 12h", created_at: created, decide_at: new Date(now + 12 * 3600e3).toISOString() }],
    [uid(3), "asked", { question: "deadline in 48h", created_at: created, decide_at: new Date(now + 48 * 3600e3).toISOString() }],
    [uid(4), "answered", { question: "settled", created_at: created, answer: "done" }],
  ];
  const values = rows
    .map(([id, status, payload]) => `('${id}', '${TID}', 'p', '${status}', '${created}', '${JSON.stringify(payload)}'::jsonb)`)
    .join(",");
  await pg.db.exec(`INSERT INTO questions VALUES ${values}`);

  // Already due: no snooze is written at all (r1 returned 200 + 24h).
  assert.equal(await qs.snoozeQuestion(pg.tagged, TID, uid(1)), null);
  const due = await pg.db.query(`SELECT payload->>'snoozed_until' AS s FROM questions WHERE id = '${uid(1)}'`);
  assert.equal(due.rows[0].s, null);

  // A deadline inside the window clamps the snooze to the deadline itself,
  // computed by the UPDATE from the row — not by a read beforehand.
  const clamped = await qs.snoozeQuestion(pg.tagged, TID, uid(2));
  assert.equal(clamped.snoozed_until, rows[1][2].decide_at);

  // A deadline past the window gets the full day.
  const full = await qs.snoozeQuestion(pg.tagged, TID, uid(3));
  const drift = Math.abs(Date.parse(full.snoozed_until) - (now + 24 * 3600e3));
  assert.ok(drift < 120e3, `snooze drifted ${drift}ms`);

  // Settled rows match nothing.
  assert.equal(await qs.snoozeQuestion(pg.tagged, TID, uid(4)), null);
  await pg.db.close();
});

test("ISO-shaped but impossible snoozes are no snooze and break nothing (#833 r3)", async (t) => {
  const pg = await pglite(t);
  if (!pg) return;
  const created = new Date(Date.UTC(2026, 11, 30)).toISOString();
  const rows = [
    // Both values pass the old shape regex, then throw on the timestamp
    // cast — in r2 either one took the whole waiting snapshot down.
    [uid(1), { question: "feb thirty", created_at: created, snoozed_until: "2027-02-30T00:00:00Z" }],
    [uid(2), { question: "offset twenty-three fifty-nine", created_at: created, snoozed_until: "2027-01-01T00:00:00+23:59" }],
    [uid(3), { question: "plain", created_at: created }],
  ];
  const values = rows
    .map(([id, payload]) => `('${id}', '${TID}', 'p', 'asked', '${created}', '${JSON.stringify(payload)}'::jsonb)`)
    .join(",");
  await pg.db.exec(`INSERT INTO questions VALUES ${values}`);
  const load = await ov.loadWaiting(pg.tagged, TID, {});
  assert.equal(
    load.questions.map((q) => q.question).sort().join(","),
    "feb thirty,offset twenty-three fifty-nine,plain",
  );
  assert.equal(load.counts.total, 3);
  assert.equal(load.counts.snoozed, 0);
  assert.equal(load.counts.nextSnooze, null);
  await pg.db.close();
});

test("the snapshot projects the earliest snooze expiry, merges included (#833 r3)", async (t) => {
  const pg = await pglite(t);
  if (!pg) return;
  const now = Date.now();
  const created = new Date(Date.UTC(2026, 11, 30)).toISOString();
  const mergeExpiry = new Date(now + 1 * 3600e3).toISOString();
  const questionExpiry = new Date(now + 2 * 3600e3).toISOString();
  const rows = [
    [uid(1), { question: "snoozed question", created_at: created, snoozed_until: questionExpiry }],
    [uid(2), { question: "snoozed merge", kind: "merge_pr", created_at: created, snoozed_until: mergeExpiry }],
    [uid(3), { question: "awake", created_at: created }],
  ];
  const values = rows
    .map(([id, payload]) => `('${id}', '${TID}', 'p', 'asked', '${created}', '${JSON.stringify(payload)}'::jsonb)`)
    .join(",");
  await pg.db.exec(`INSERT INTO questions VALUES ${values}`);
  const load = await ov.loadWaiting(pg.tagged, TID, {});
  assert.equal(load.questions.map((q) => q.question).join(","), "awake");
  // The projection is the earlier of the two expiries — the merge's —
  // even though counts.snoozed counts questions only.
  assert.equal(load.counts.nextSnooze, mergeExpiry);
  // Not yet due at load time; due once the projected moment passes.
  assert.equal(ov.snoozeRefreshDue(load.counts, now), false);
  assert.equal(ov.snoozeRefreshDue(load.counts, Date.parse(mergeExpiry)), true);
  assert.equal(ov.snoozeRefreshDue(null, now), false);
  assert.equal(ov.snoozeRefreshDue({ ...load.counts, nextSnooze: null }, now + 99 * 3600e3), false);
  await pg.db.close();
});

test("a fresh browser re-reads after a server-only snooze runs out (#833 r3)", async (t) => {
  const pg = await pglite(t);
  if (!pg) return;
  const now = Date.now();
  const created = new Date(Date.UTC(2026, 11, 30)).toISOString();
  const expiry = new Date(now + 60e3).toISOString();
  await pg.db.exec(
    `INSERT INTO questions VALUES ('${uid(1)}', '${TID}', 'p', 'asked', '${created}', ` +
    `'${JSON.stringify({ question: "put away elsewhere", created_at: created, snoozed_until: expiry })}'::jsonb)`,
  );
  // A browser with NO local put-away of its own (empty hidden list): the
  // row is out of the first read, and the counts carry the moment it
  // comes back — the only signal such a browser ever gets.
  const first = await ov.loadWaiting(pg.tagged, TID, {});
  assert.equal(first.questions.length, 0);
  assert.equal(first.counts.nextSnooze, expiry);
  assert.equal(ov.snoozeRefreshDue(first.counts, now), false);
  // At the projected moment the refresh is due...
  assert.equal(ov.snoozeRefreshDue(first.counts, Date.parse(expiry) + 1), true);
  // ...and the re-read it triggers (a fresh state, as the component
  // restarts) surfaces the question. The fixtures move the stored snooze
  // into the past to stand in for the clock having passed, the same way
  // the "snooze over" row above does.
  await pg.db.exec(
    `UPDATE questions SET payload = payload || '{"snoozed_until": "${new Date(now - 60e3).toISOString()}"}'::jsonb`,
  );
  const second = await ov.loadWaiting(pg.tagged, TID, {});
  assert.equal(second.questions.map((x) => x.question).join(","), "put away elsewhere");
  assert.equal(second.counts.nextSnooze, null);
  await pg.db.close();
});

test("a local put-away never overrides a row that has become due (#833 r3)", () => {
  const past = new Date(Date.now() - 60e3).toISOString();
  const future = new Date(Date.now() + 3600e3).toISOString();
  const rows = [q("due", past), q("waiting", future), q("no-deadline", null)];
  // The due row's id comes out of the hidden set; the others stay hidden.
  assert.deepEqual(ov.effectiveHidden(rows, ["due", "waiting", "no-deadline"], Date.now()), ["waiting", "no-deadline"]);
  assert.deepEqual(ov.effectiveHidden(rows, [], Date.now()), []);
  // The component wires the rule in for what it shows and what it reads.
  const comp = fs.readFileSync(path.join(WEB, "components/hq/QuestionOverlay.tsx"), "utf8");
  assert.match(comp, /effectiveHidden\(state\.rows/);
  assert.match(comp, /nextSnooze/); // the projection is armed as a re-read clock
  assert.match(comp, /snoozeRefreshDue/);
});

test("the overlay's put-away is deadline-bound and a failed save is said out loud (#833 r2)", () => {
  const comp = fs.readFileSync(path.join(WEB, "components/hq/QuestionOverlay.tsx"), "utf8");
  assert.match(comp, /snoozed_until/); // the persisted deadline replaces the provisional one
  assert.match(comp, /until > now/); // hidden entries expire; they are not session-permanent
  assert.match(comp, /refreshExpired/); // expiry/focus restarts the read
  assert.match(comp, /couldn't be saved/); // a failed snooze surfaces instead of implying it persisted
  assert.doesNotMatch(comp, /Fire-and-forget/); // the r1 swallow is gone
});

test("a special snooze ('infinity') is no snooze and blanks nothing (#833 r4)", async (t) => {
  const pg = await pglite(t);
  if (!pg) return;
  const created = new Date(Date.UTC(2026, 11, 30)).toISOString();
  const rows = [
    // pg_input_is_valid accepts 'infinity' as a timestamptz, so r3 cast it
    // and foldSnapshot threw RangeError converting the infinite Date —
    // taking the OTHER, unrelated question down with it.
    [uid(1), { question: "infinity snooze", created_at: created, snoozed_until: "infinity" }],
    [uid(2), { question: "plain", created_at: created }],
  ];
  const values = rows
    .map(([id, payload]) => `('${id}', '${TID}', 'p', 'asked', '${created}', '${JSON.stringify(payload)}'::jsonb)`)
    .join(",");
  await pg.db.exec(`INSERT INTO questions VALUES ${values}`);
  const load = await ov.loadWaiting(pg.tagged, TID, {});
  assert.equal(load.questions.map((q) => q.question).sort().join(","), "infinity snooze,plain");
  assert.equal(load.counts.total, 2);
  assert.equal(load.counts.snoozed, 0);
  assert.equal(load.counts.nextSnooze, null);
  await pg.db.close();
});

test("a relative snooze ('tomorrow') is no snooze and hides nothing (#833 r4)", async (t) => {
  const pg = await pglite(t);
  if (!pg) return;
  const created = new Date(Date.UTC(2026, 11, 30)).toISOString();
  const rows = [
    // 'tomorrow' also parses as a timestamptz, but it is a moving deadline,
    // not a persisted absolute snooze: r3 hid the row until it rolled by.
    [uid(1), { question: "tomorrow snooze", created_at: created, snoozed_until: "tomorrow" }],
    [uid(2), { question: "plain", created_at: created }],
  ];
  const values = rows
    .map(([id, payload]) => `('${id}', '${TID}', 'p', 'asked', '${created}', '${JSON.stringify(payload)}'::jsonb)`)
    .join(",");
  await pg.db.exec(`INSERT INTO questions VALUES ${values}`);
  const load = await ov.loadWaiting(pg.tagged, TID, {});
  assert.equal(load.questions.map((q) => q.question).sort().join(","), "plain,tomorrow snooze");
  assert.equal(load.counts.total, 2);
  assert.equal(load.counts.snoozed, 0);
  assert.equal(load.counts.nextSnooze, null);
  await pg.db.close();
});

test("the wake projection is the earlier of snooze expiry and deadline (#833 r4)", async (t) => {
  const pg = await pglite(t);
  if (!pg) return;
  const now = Date.now();
  const created = new Date(Date.UTC(2026, 11, 30)).toISOString();
  const deadline = new Date(now + 60e3).toISOString();
  const rows = [
    // Snoozed for 23h, but its deadline was shortened to a minute from
    // now: the row comes back at the deadline, not at the snooze expiry.
    // r3 projected the raw snooze (23h), so the overlay slept through it.
    [uid(1), { question: "snoozed, deadline soon", created_at: created,
      snoozed_until: new Date(now + 23 * 3600e3).toISOString(), decide_at: deadline }],
    [uid(2), { question: "awake", created_at: created }],
  ];
  const values = rows
    .map(([id, payload]) => `('${id}', '${TID}', 'p', 'asked', '${created}', '${JSON.stringify(payload)}'::jsonb)`)
    .join(",");
  await pg.db.exec(`INSERT INTO questions VALUES ${values}`);
  const load = await ov.loadWaiting(pg.tagged, TID, {});
  assert.equal(load.questions.map((q) => q.question).join(","), "awake");
  assert.equal(load.counts.snoozed, 1);
  assert.equal(load.counts.nextSnooze, deadline);
  await pg.db.close();
});

test("the snooze watch re-reads and picks up a deadline shortened after the last read (#833 r4)", async (t) => {
  const pg = await pglite(t);
  if (!pg) return;
  const now = Date.now();
  const created = new Date(Date.UTC(2026, 11, 30)).toISOString();
  const snooze = new Date(now + 23 * 3600e3).toISOString();
  await pg.db.exec(
    `INSERT INTO questions VALUES ('${uid(1)}', '${TID}', 'p', 'asked', '${created}', ` +
    `'${JSON.stringify({ question: "snoozed far off", created_at: created, snoozed_until: snooze, decide_at: new Date(now + 48 * 3600e3).toISOString() })}'::jsonb)`,
  );
  const first = await ov.loadWaiting(pg.tagged, TID, {});
  assert.equal(first.questions.length, 0);
  assert.equal(first.counts.nextSnooze, snooze);
  // While a snooze is in force the watch is active — on the server's
  // projection alone, or on a local put-away alone — so focus and the
  // bounded interval re-read instead of trusting the projection held.
  assert.equal(ov.snoozeWatchActive(first.counts, 0), true);
  assert.equal(ov.snoozeWatchActive({ ...first.counts, nextSnooze: null }, 1), true);
  assert.equal(ov.snoozeWatchActive({ ...first.counts, nextSnooze: null }, 0), false);
  assert.equal(ov.snoozeWatchActive(null, 0), false);
  // The deadline is shortened AFTER that read. The counts already held
  // still point at the 23h snooze; only a re-read learns the new moment.
  const sooner = new Date(now + 60e3).toISOString();
  await pg.db.exec(
    `UPDATE questions SET payload = payload || '{"decide_at": "${sooner}"}'::jsonb WHERE id = '${uid(1)}'`,
  );
  const second = await ov.loadWaiting(pg.tagged, TID, {});
  assert.equal(second.counts.nextSnooze, sooner);
  // The component wires the watch into its focus and interval checks.
  const comp = fs.readFileSync(path.join(WEB, "components/hq/QuestionOverlay.tsx"), "utf8");
  assert.match(comp, /snoozeWatchActive/);
  assert.match(comp, /addEventListener\("focus", refreshExpired\)/);
  assert.match(comp, /setInterval\(refreshExpired, 30_000\)/);
  await pg.db.close();
});

// #833 r5: the draft on the card belongs to the question on the card.
// The r4 defect lives in the component's state, not in any one function,
// so these fixtures drive the real QuestionOverlay.tsx — transpiled, with
// deterministic hook/timer/fetch stubs — over real PGlite snapshots, the
// same shape as Dot's r4 probe.
function mountQuestionOverlay(fetchImpl) {
  const slots = [];
  let cursor = 0;
  let tree = null;
  let dirty = true;
  const focusHandlers = new Set();
  const intervals = new Map();
  const timeouts = new Map();
  let timerSeq = 0;
  const storage = new Map();
  const sameDeps = (a, b) =>
    a === b ||
    (Array.isArray(a) && Array.isArray(b) && a.length === b.length && a.every((v, i) => Object.is(v, b[i])));
  const React = {
    createElement: (type, props, ...children) => ({
      type,
      props: { ...(props ?? {}), children: children.length === 1 ? children[0] : children },
    }),
    useState: (init) => {
      const i = cursor++;
      if (!slots[i]) slots[i] = { kind: "state", value: typeof init === "function" ? init() : init };
      const slot = slots[i];
      return [slot.value, (v) => { slot.value = typeof v === "function" ? v(slot.value) : v; dirty = true; }];
    },
    useRef: (init) => {
      const i = cursor++;
      if (!slots[i]) slots[i] = { kind: "ref", current: init };
      return slots[i];
    },
    useCallback: (fn, deps) => {
      const i = cursor++;
      const slot = slots[i];
      if (slot && slot.kind === "cb" && sameDeps(slot.deps, deps)) return slot.fn;
      slots[i] = { kind: "cb", deps, fn };
      return fn;
    },
    useEffect: (fn, deps) => {
      const i = cursor++;
      const slot = slots[i];
      if (!slot || slot.kind !== "fx" || !sameDeps(slot.deps, deps)) {
        slots[i] = { kind: "fx", deps, fn, cleanup: slot ? slot.cleanup : undefined, pending: true };
      }
    },
  };
  const compiled = ts.transpileModule(fs.readFileSync(path.join(WEB, "components/hq/QuestionOverlay.tsx"), "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.React },
  }).outputText;
  const mod = { exports: {} };
  vm.runInNewContext(compiled, {
    exports: mod.exports,
    module: mod,
    React,
    console,
    require: (name) => {
      if (name === "react") return React;
      if (name === "next/navigation") return { usePathname: () => "/hq/crew" };
      if (name === "@/lib/question-overlay") return ov;
      if (name === "@/lib/time-format") return { formatLocalDate: () => "the day" };
      return require(name);
    },
    window: {
      addEventListener: (type, fn) => { if (type === "focus") focusHandlers.add(fn); },
      removeEventListener: (type, fn) => { if (type === "focus") focusHandlers.delete(fn); },
    },
    sessionStorage: {
      getItem: (k) => (storage.has(k) ? storage.get(k) : null),
      setItem: (k, v) => storage.set(k, String(v)),
      removeItem: (k) => storage.delete(k),
    },
    fetch: fetchImpl,
    setInterval: (cb) => { const id = ++timerSeq; intervals.set(id, cb); return id; },
    clearInterval: (id) => intervals.delete(id),
    setTimeout: (cb) => { const id = ++timerSeq; timeouts.set(id, cb); return id; },
    clearTimeout: (id) => timeouts.delete(id),
    Date, JSON, Math, Object, Map, Set, URLSearchParams,
  });
  const component = mod.exports.QuestionOverlay;
  const render = () => { cursor = 0; tree = component(); dirty = false; };
  const runEffects = () => {
    let ran = false;
    for (const slot of slots) {
      if (slot && slot.kind === "fx" && slot.pending) {
        slot.pending = false;
        if (slot.cleanup) slot.cleanup();
        slot.cleanup = slot.fn() || undefined;
        ran = true;
      }
    }
    return ran;
  };
  const settle = async () => {
    for (let round = 0; round < 80; round++) {
      if (dirty) render();
      const ran = runEffects();
      for (let k = 0; k < 6; k++) await new Promise((r) => setImmediate(r));
      const pendingFx = slots.some((s) => s && s.kind === "fx" && s.pending);
      if (!dirty && !ran && !pendingFx) return;
    }
    throw new Error("the overlay did not settle");
  };
  const walk = function* (node) {
    if (!node || typeof node !== "object") return;
    if (Array.isArray(node)) { for (const n of node) yield* walk(n); return; }
    yield node;
    yield* walk(node.props ? node.props.children : undefined);
  };
  const texts = () => {
    const out = [];
    const collect = (node) => {
      if (typeof node === "string") { out.push(node); return; }
      if (!node || typeof node !== "object") return;
      if (Array.isArray(node)) { node.forEach(collect); return; }
      collect(node.props ? node.props.children : undefined);
    };
    collect(tree);
    return out;
  };
  const textarea = () => [...walk(tree)].find((el) => el.type === "textarea") ?? null;
  const answerButton = () =>
    [...walk(tree)].find((el) => el.type === "button" && el.props.children === "Answer") ?? null;
  return {
    settle,
    texts,
    textarea,
    answerButton,
    timeoutsPending: () => timeouts.size,
    fireTimeouts: async () => {
      const cbs = [...timeouts.values()];
      timeouts.clear();
      for (const cb of cbs) cb();
      await settle();
    },
    fireFocus: async () => { for (const fn of [...focusHandlers]) fn(); await settle(); },
    type: async (value) => { textarea().props.onChange({ target: { value } }); await settle(); },
    clickAnswer: async () => { answerButton().props.onClick(); await settle(); },
    clickAnswerIfEnabled: async () => {
      const b = answerButton();
      if (b && !b.props.disabled) b.props.onClick();
      await settle();
    },
  };
}

// The overlay's fetches, served from the real snapshot SQL; an answer
// settles its row in the table, as the route does.
function overlayFetch(pg, posts, control = {}) {
  // #833 r6 controls: hold waiting reads open (deferWaiting/releaseWaiting),
  // count them (waitingFetches), and rewrite the projected snooze expiry to
  // one fixed value on every snapshot (snoozeRewrite) — a browser whose
  // clock is ahead of the server's sees the same expiry as due forever.
  control.waitingResolvers = [];
  control.releaseWaiting = () => {
    const rs = control.waitingResolvers.splice(0);
    for (const r of rs) r();
  };
  return async (url, init) => {
    if (url.startsWith("/api/questions/waiting")) {
      control.waitingFetches = (control.waitingFetches ?? 0) + 1;
      const params = new URLSearchParams(url.slice(url.indexOf("?") + 1));
      const req = {};
      if (params.get("only")) req.only = params.get("only");
      if (params.get("after_q")) req.questions = params.get("after_q");
      if (params.get("after_m")) req.merges = params.get("after_m");
      const load = await ov.loadWaiting(pg.tagged, TID, req);
      if (control.snoozeRewrite && load.counts.nextSnooze) {
        load.counts = { ...load.counts, nextSnooze: control.snoozeRewrite };
      }
      const respond = () => ({ ok: true, status: 200, json: async () => load });
      if (control.deferWaiting) {
        return new Promise((resolve) => {
          control.waitingResolvers.push(() => resolve(respond()));
        });
      }
      return respond();
    }
    if (url === "/api/questions/answer") {
      const body = JSON.parse(init.body);
      posts.push(body);
      const apply = async () => {
        const patch = JSON.stringify({ answer: body.answer }).replaceAll("'", "''");
        await pg.db.exec(
          `UPDATE questions SET status = 'answered', payload = payload || '${patch}'::jsonb WHERE id = '${body.question_id}'`,
        );
        return { ok: true, status: 200, json: async () => ({}) };
      };
      if (control.deferAnswer) {
        return new Promise((resolve) => { control.releaseAnswer = () => resolve(apply()); });
      }
      return apply();
    }
    if (url === "/api/questions/snooze") {
      return { ok: true, status: 200, json: async () => ({ snoozed_until: new Date(Date.now() + 3600e3).toISOString() }) };
    }
    throw new Error(`unexpected fetch: ${url}`);
  };
}

// Q1 snoozed for 23h with a deadline 48h out; Q2 awake, due in an hour.
// While Q1's snooze holds, Q2 is the question on the card.
async function seedSnoozedPair(pg) {
  const now = Date.now();
  const created = new Date(Date.UTC(2026, 11, 30)).toISOString();
  const rows = [
    [uid(1), { question: "Q1: the earlier question", created_at: created,
      snoozed_until: new Date(now + 23 * 3600e3).toISOString(), decide_at: new Date(now + 48 * 3600e3).toISOString() }],
    [uid(2), { question: "Q2: the question on the card", created_at: created, decide_at: new Date(now + 3600e3).toISOString() }],
  ];
  const values = rows
    .map(([id, payload]) => `('${id}', '${TID}', 'p', 'asked', '${created}', '${JSON.stringify(payload)}'::jsonb)`)
    .join(",");
  await pg.db.exec(`INSERT INTO questions VALUES ${values}`);
  return { q1: uid(1), q2: uid(2) };
}

async function shortenQ1(pg, id) {
  const patch = JSON.stringify({ decide_at: new Date(Date.now() - 60e3).toISOString() });
  await pg.db.exec(`UPDATE questions SET payload = payload || '${patch}'::jsonb WHERE id = '${id}'`);
}

test("a resurfaced question never shows or submits another question's draft (#833 r5)", async (t) => {
  const pg = await pglite(t);
  if (!pg) return;
  const { q1 } = await seedSnoozedPair(pg);
  const posts = [];
  const ui = mountQuestionOverlay(overlayFetch(pg, posts));
  await ui.settle();
  assert.ok(ui.texts().includes("Q2: the question on the card"));
  await ui.type("Answer intended only for Q2");
  assert.equal(ui.textarea().props.value, "Answer intended only for Q2");
  assert.equal(ui.answerButton().props.disabled, false);
  // Q1's deadline is shortened to due; the focus refresh resurfaces it
  // (the r4 snooze watch, kept). The card is now Q1's.
  await shortenQ1(pg, q1);
  await ui.fireFocus();
  assert.ok(ui.texts().includes("Q1: the earlier question"));
  // So the box is Q1's: empty, with Answer off — Q2's text is nowhere on
  // this card and cannot be submitted to Q1.
  assert.equal(ui.textarea().props.value, "");
  assert.equal(ui.answerButton().props.disabled, true);
  await ui.clickAnswerIfEnabled();
  assert.equal(posts.length, 0);
  await pg.db.close();
});

test("a refresh that keeps the same question on top keeps its draft (#833 r5)", async (t) => {
  const pg = await pglite(t);
  if (!pg) return;
  await seedSnoozedPair(pg);
  const posts = [];
  const ui = mountQuestionOverlay(overlayFetch(pg, posts));
  await ui.settle();
  await ui.type("Q2's own draft, still unsubmitted");
  // The snooze watch is active (Q1 is put away), so focus re-reads; Q1 is
  // still snoozed and not due, so Q2 stays on the card — with its draft.
  await ui.fireFocus();
  assert.ok(ui.texts().includes("Q2: the question on the card"));
  assert.equal(ui.textarea().props.value, "Q2's own draft, still unsubmitted");
  assert.equal(posts.length, 0);
  await pg.db.close();
});

test("a slow answer for one question never clears the draft now on the card (#833 r5)", async (t) => {
  const pg = await pglite(t);
  if (!pg) return;
  const { q1, q2 } = await seedSnoozedPair(pg);
  const posts = [];
  const control = { deferAnswer: true };
  const ui = mountQuestionOverlay(overlayFetch(pg, posts, control));
  await ui.settle();
  await ui.type("Q2's submitted answer");
  await ui.clickAnswer();
  assert.deepEqual(posts, [{ question_id: q2, answer: "Q2's submitted answer" }]);
  // While Q2's answer is still in flight, Q1's deadline lands and the
  // focus refresh puts Q1 on the card; the owner starts typing on it.
  await shortenQ1(pg, q1);
  await ui.fireFocus();
  assert.ok(ui.texts().includes("Q1: the earlier question"));
  await ui.type("Q1's own draft");
  // Q2's answer finally lands. Only Q2's own draft entry may be cleared.
  control.releaseAnswer();
  await ui.settle();
  assert.ok(ui.texts().includes("Q1: the earlier question"));
  assert.equal(ui.textarea().props.value, "Q1's own draft");
  await pg.db.close();
});

test("the answer post is bound to the question on the card (#833 r5)", async (t) => {
  const pg = await pglite(t);
  if (!pg) return;
  const { q2 } = await seedSnoozedPair(pg);
  const posts = [];
  const ui = mountQuestionOverlay(overlayFetch(pg, posts));
  await ui.settle();
  await ui.type("A direct answer for Q2");
  await ui.clickAnswer();
  assert.deepEqual(posts, [{ question_id: q2, answer: "A direct answer for Q2" }]);
  await pg.db.close();
});

test("a pending refresh keeps the card on screen, draft and all (#833 r6)", async (t) => {
  const pg = await pglite(t);
  if (!pg) return;
  await seedSnoozedPair(pg);
  const posts = [];
  const control = {};
  const ui = mountQuestionOverlay(overlayFetch(pg, posts, control));
  await ui.settle();
  assert.ok(ui.texts().includes("Q2: the question on the card"));
  await ui.type("Q2's draft, mid-refresh");
  // The next re-read hangs (a slow network). While it is pending, the
  // refresh the snooze watch triggers must not blank the card: on r5 the
  // restart reset the rows before the fetch and the card — the textarea
  // the owner may be focused in — unmounted until the read landed.
  control.deferWaiting = true;
  await ui.fireFocus();
  assert.ok(ui.texts().includes("Q2: the question on the card"));
  assert.equal(ui.textarea()?.props.value, "Q2's draft, mid-refresh");
  control.releaseWaiting();
  await ui.settle();
  assert.ok(ui.texts().includes("Q2: the question on the card"));
  assert.equal(ui.textarea().props.value, "Q2's draft, mid-refresh");
  await pg.db.close();
});

test("a browser ahead of the server arms each snooze expiry once (#833 r6)", async (t) => {
  const pg = await pglite(t);
  if (!pg) return;
  await seedSnoozedPair(pg);
  const posts = [];
  // The server projects Q1's snooze expiry; this browser's clock is
  // already past it, so every snapshot it holds reports the same expiry
  // as due — the shape that looped on r5.
  const ahead = new Date(Date.now() - 60e3).toISOString();
  const control = { snoozeRewrite: ahead };
  const ui = mountQuestionOverlay(overlayFetch(pg, posts, control));
  await ui.settle();
  assert.ok(ui.texts().includes("Q2: the question on the card"));
  // A wake timer is armed for the projected expiry.
  assert.equal(ui.timeoutsPending(), 1);
  // It fires: one restart, one re-read. The new snapshot projects the
  // SAME expiry (the server's clock has not reached it), so no second
  // timer may be armed for it — on r5 the effect re-armed on every
  // snapshot and the overlay re-read in a loop.
  await ui.fireTimeouts();
  assert.equal(ui.timeoutsPending(), 0);
  const fetches = control.waitingFetches;
  await ui.fireTimeouts();
  assert.equal(control.waitingFetches, fetches);
  assert.ok(ui.texts().includes("Q2: the question on the card"));
  await pg.db.close();
});
