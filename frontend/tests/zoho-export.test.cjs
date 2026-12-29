const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

function loadApi() {
  const exports = {};
  const source = readFileSync(path.join(__dirname, "../src/lib/api.ts"), "utf8");
  vm.runInNewContext(
    ts.transpileModule(source, {
      compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
    }).outputText,
    {
      exports,
      AbortController,
      URLSearchParams,
      Error,
      process: { env: {} },
      window: {},
      require: () => ({}),
    }
  );
  return exports;
}

test("zohoExportUrl targets the batch Zoho Books journal export endpoint", () => {
  const api = loadApi();
  assert.equal(api.zohoExportUrl("default"), "/api/v1/reconciliation/default/export-zoho");
  assert.equal(
    api.zohoExportUrl("batch/with spaces"),
    "/api/v1/reconciliation/batch%2Fwith%20spaces/export-zoho"
  );
  assert.equal(api.zohoJournalExportUrl("default"), api.zohoExportUrl("default"));
});
