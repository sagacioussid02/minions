/* eslint-disable @typescript-eslint/no-require-imports */
// #804 r4 (Dot r3): the Decisions page's Show more, driven through the
// component's own handler with a hook fixture. A rapid double click asks once;
// a page asked before a refresh of page one is dropped; a late, older answer
// never overwrites a newer count; a row is shown once.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");
const React = require("react");
const { renderToStaticMarkup } = require("react-dom/server");

function load(file, imports = {}) {
  const source = fs.readFileSync(path.join(__dirname, "..", file), "utf8");
  const compiled = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX },
  }).outputText;
  const mod = {};
  vm.runInNewContext(compiled, {
    exports: mod, Date, Set, Map, Promise, JSON, Number, Array, Error, encodeURIComponent,
    fetch: (...a) => globalThis.fetch(...a),
    require: (name) => (name in imports ? imports[name] : require(name)),
  });
  return mod;
}

// A tiny hook runtime: state, refs and effects persist across renders of
// the one component instance; effects run when their deps change.
function hookRuntime() {
  const slots = [];
  let i = 0;
  const pending = [];
  const react = {
    ...React,
    useState(init) {
      const k = i++;
      if (!(k in slots)) slots[k] = { v: typeof init === "function" ? init() : init };
      const slot = slots[k];
      return [slot.v, (next) => { slot.v = typeof next === "function" ? next(slot.v) : next; }];
    },
    useRef(init) {
      const k = i++;
      if (!(k in slots)) slots[k] = { current: init };
      return slots[k];
    },
    useEffect(fn, deps) {
      const k = i++;
      const prev = slots[k];
      const changed = !prev || !deps || deps.some((d, j) => d !== prev.deps[j]);
      slots[k] = { deps };
      if (changed) pending.push(fn);
    },
  };
  return {
    react,
    render(Component) {
      i = 0;
      const el = Component();
      while (pending.length) pending.shift()();
      return el;
    },
  };
}

function findOnMore(el, kindHint) {
  const found = [];
  const walk = (n) => {
    if (!n || typeof n !== "object") return;
    if (Array.isArray(n)) return n.forEach(walk);
    if (n.props?.onMore) found.push(n);
    walk(n.props?.children);
  };
  walk(el);
  return found.find((n) => n.props.id === kindHint)?.props.onMore;
}

const q = (id, cursor, over = {}) => ({
  id, project: "demo", asker_role: "po", asker_agent_id: "po@demo", target_role: "owner",
  question: id, context: null, related_decision_id: null, related_pr_url: null, status: "asked",
  created_at: "2026-12-30T10:00:00.000Z", escalated_at: null, cursor, ...over,
});
const waiting = (total) => ({ total, questions: total, mergeRequests: 0, escalations: 0 });

function setup() {
  const rt = hookRuntime();
  const query = { data: null, isError: false, isLoading: false, dataUpdatedAt: 1, refetch: () => {} };
  const fetches = [];
  const resolvers = [];
  const fetchFn = (url) => {
    fetches.push(url);
    return new Promise((resolve) => resolvers.push((body) => resolve({ ok: true, json: async () => body })));
  };
  const schemas = load("lib/schemas.ts");
  const mod = load("components/decisions/CrewQuestions.tsx", {
    react: rt.react,
    "@tanstack/react-query": { useQuery: () => query },
    "@/components/crew/QuestionsInbox": { AnswerForm: () => null },
    "@/lib/decisions-inbox": load("lib/decisions-inbox.ts", { "./schemas": schemas }),
    "@/lib/questions-waiting": load("lib/questions-waiting.ts"),
  });
  globalThis.fetch = fetchFn;
  return { rt, query, fetches, resolvers, C: mod.CrewQuestions };
}

const flush = () => new Promise((r) => setImmediate(r));

test("a rapid double Show more asks once and shows each row once", async () => {
  const { rt, query, fetches, resolvers, C } = setup();
  query.data = { questions: [q("A", "c1")], waiting: waiting(3), remaining: { questions: 2, merges: 0 } };
  let el = rt.render(C);
  const more = findOnMore(el, "questions");
  more();
  more(); // the second click while the first is in flight
  assert.equal(fetches.length, 1, "one request for the same kind and cursor");
  resolvers[0]({ questions: [q("B", "c2")], waiting: waiting(3), remaining: { questions: 1, merges: 0 } });
  await flush();
  el = rt.render(C);
  const html = renderToStaticMarkup(el);
  assert.equal((html.match(/data-count="2"/g) ?? []).length >= 1, true);
  assert.doesNotMatch(html, /data-count="3"/, "B is not appended twice");
});

test("a page asked before page one was read again is dropped", async () => {
  const { rt, query, resolvers, C } = setup();
  query.data = { questions: [q("A", "c1")], waiting: waiting(3), remaining: { questions: 2, merges: 0 } };
  let el = rt.render(C);
  findOnMore(el, "questions")();
  // Page one is read again (fresh count 1) before the old answer lands.
  query.data = { questions: [q("A", "c1")], waiting: waiting(1), remaining: { questions: 0, merges: 0 } };
  query.dataUpdatedAt = 2;
  rt.render(C);
  resolvers[0]({ questions: [q("B", "c2")], waiting: waiting(3), remaining: { questions: 1, merges: 0 } });
  await flush();
  el = rt.render(C);
  const html = renderToStaticMarkup(el);
  assert.match(html, /data-waiting-total="1"/, "the fresh count stands");
  assert.doesNotMatch(html, /data-count="2"/, "the stale row B is not appended");
});

test("a late, older answer never overwrites a newer count", () => {
  const lib = load("lib/questions-waiting.ts");
  const base = lib.freshMorePages(1);
  const fallback = { questions: 2, merges: 1 };
  const page = (seq, kind, ids, total, left) => ({
    gen: 1, seq, kind, rows: ids.map((id) => ({ id })), left, waiting: waiting(total),
    shownIds: new Set(["A"]), fallbackRemaining: fallback,
  });
  let s = lib.applyMorePage(base, page(2, "merges", ["M2"], 5, 0)); // newer, arrives first
  s = lib.applyMorePage(s, page(1, "questions", ["B", "A", "M2"], 9, 1)); // older, arrives late
  assert.equal(s.waiting.total, 5, "the newer count stands");
  assert.equal(JSON.stringify(s.rows.map((r) => r.id)), JSON.stringify(["M2", "B"]), "rows once each");
  assert.equal(s.remaining.merges, 0);
  assert.equal(s.remaining.questions, 2, "the older page's remaining is not applied");
  assert.equal(lib.applyMorePage(s, { ...page(3, "questions", ["Z"], 1, 0), gen: 0 }), s, "another generation is dropped");
});
