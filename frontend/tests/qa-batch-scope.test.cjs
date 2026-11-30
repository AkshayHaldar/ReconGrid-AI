const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");
const React = require("react");

function load(file, bindings = {}) {
  const exports = {};
  const source = readFileSync(path.join(__dirname, "../src", file), "utf8");
  vm.runInNewContext(
    ts.transpileModule(source, {
      compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020, jsx: ts.JsxEmit.ReactJSX },
    }).outputText,
    { exports, Error, process: { env: {} }, window: {}, require: () => ({}), ...bindings }
  );
  return exports;
}

test("askQaAgent sends the batch id, and defaults to the default batch", async () => {
  const bodies = [];
  const api = load("lib/api.ts", {
    fetch: async (url, options) => {
      bodies.push(JSON.parse(options.body));
      return { ok: true, json: async () => ({ data: {} }) };
    },
  });

  await api.askQaAgent("match rate?", "rec-1", [], "hdfc");
  await api.askQaAgent("match rate?");

  assert.deepEqual(bodies.map((body) => body.batch_id), ["hdfc", "default"]);
  assert.equal(bodies[0].context_record_id, "rec-1");
});

test("chat memory only carries messages and citations of the active batch", () => {
  const { qaContext } = load("lib/qaContext.ts");
  const messages = [
    { sender: "agent", text: "welcome" },
    { sender: "user", text: "hdfc question", batchId: "hdfc" },
    { sender: "agent", text: "hdfc answer", batchId: "hdfc", sourceRecordId: "hdfc-record" },
    { sender: "user", text: "icici question", batchId: "icici" },
    { sender: "agent", text: "icici answer", batchId: "icici", sourceRecordId: "icici-record" },
    { sender: "agent", text: "icici general answer", batchId: "icici", sourceRecordId: null },
  ];

  const hdfc = qaContext(messages, "hdfc");
  assert.deepEqual(Array.from(hdfc.history, (item) => item.content), ["welcome", "hdfc question", "hdfc answer"]);
  assert.equal(hdfc.contextRecordId, "hdfc-record");
  assert.equal(qaContext(messages, "icici").contextRecordId, "icici-record");
  assert.equal(qaContext(messages, "sbi").contextRecordId, null);
});

test("the dashboard hands the selected bank batch to the Q&A panel", () => {
  const state = [];
  let cursor = 0;
  const hooks = {
    ...React,
    useState: (initial) => {
      const i = cursor++;
      if (!(i in state)) state[i] = initial;
      return [state[i], (next) => { state[i] = typeof next === "function" ? next(state[i]) : next; }];
    },
    useMemo: (fn) => fn(),
    useCallback: (fn) => fn,
    useEffect() {},
    useRef: (value) => ({ current: value }),
  };
  const page = load("app/page.tsx", {
    require(name) {
      if (name === "react") return hooks;
      if (name === "react/jsx-runtime") return require(name);
      if (name === "@/lib/useLedgerRecords") {
        return { useLedgerRecords: () => ({ records: [], loading: false, pager: {} }) };
      }
      return new Proxy({}, { get: (_, key) => key });
    },
  });
  const find = (node, type) => {
    if (!node || typeof node !== "object") return;
    if (node.type === type) return node.props;
    for (const child of React.Children.toArray(node.props?.children)) {
      const result = find(child, type);
      if (result) return result;
    }
  };
  const render = () => {
    cursor = 0;
    return page.default();
  };

  assert.equal(find(render(), "SettlementQaPanel").batchId, "default");
  find(render(), "Header").onBankChange("HDFC");
  assert.equal(find(render(), "SettlementQaPanel").batchId, "hdfc");
});
