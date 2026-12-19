const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const ts = require("typescript");
const vm = require("node:vm");

function loadApi(fetchImpl) {
  const exports = {};
  const source = readFileSync(path.join(__dirname, "../src/lib/api.ts"), "utf8");
  vm.runInNewContext(ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText, {
    exports, process: { env: {} }, window: {}, FormData, fetch: fetchImpl, URLSearchParams, AbortController, Error,
  });
  return exports;
}

function loadScope() {
  const exports = {};
  const source = readFileSync(path.join(__dirname, "../src/lib/account-scope.ts"), "utf8");
  vm.runInNewContext(ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText, { exports, encodeURIComponent });
  return exports;
}

test("account creation posts the complete account payload", async () => {
  let request;
  const api = loadApi(async (url, options) => { request = { url, options }; return Response.json({ data: { id: "a1" } }, { status: 201 }); });
  await api.createBankAccount({ name: "Treasury", bank_name: "Kotak", account_number_last4: "1234", ifsc: "KKBK0001234" });
  assert.equal(request.url, "/api/v1/accounts");
  assert.deepEqual(JSON.parse(request.options.body), { name: "Treasury", bank_name: "Kotak", account_number_last4: "1234", ifsc: "KKBK0001234" });
});

test("account creation exposes FastAPI validation arrays", async () => {
  const api = loadApi(async () => Response.json({ detail: [{ msg: "String should match pattern" }] }, { status: 422 }));
  await assert.rejects(() => api.createBankAccount({ name: "Treasury", bank_name: "Kotak", account_number_last4: "12" }), /String should match pattern/);
});

test("upload assigns the selected account and consolidated scope remains reserved", async () => {
  let request;
  const api = loadApi(async (url, options) => { request = { url, options }; return Response.json({ data: { inserted_count: 1 } }); });
  await api.uploadBankStatement(new File(["statement"], "statement.csv"), "kotak", undefined, undefined, "account-kotak");
  assert.equal(request.options.body.get("bank_account_id"), "account-kotak");
  assert.equal(request.options.body.get("batch_id"), "kotak");
  assert.notEqual("all", request.options.body.get("batch_id"));
});

test("account filtering is propagated to records and exports can be scoped", async () => {
  const requests = [];
  const api = loadApi(async (url, options) => { requests.push({ url, options }); return Response.json({ data: { records: [], total_count: 0, next_cursor: null, has_more: false } }); });
  await api.fetchRecordWindow({ batchId: "all", accountId: "account-kotak", status: "ALL", search: "", diagnostic: "ALL", sort: "date", direction: "desc" });
  const url = new URL(requests[0].url, "http://test");
  assert.equal(url.searchParams.get("account_id"), "account-kotak");
  const scope = loadScope();
  assert.equal(scope.isConsolidatedScope("ALL"), true);
  assert.equal(scope.accountQuery("account-kotak"), "?account_id=account-kotak");
});

