const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

function load(fetch) {
  const exports = {};
  const source = readFileSync(path.join(__dirname, "../src/lib/feeProfile.ts"), "utf8");
  vm.runInNewContext(
    ts.transpileModule(source, {
      compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
    }).outputText,
    { exports, Error, fetch, require: () => ({ getApiBase: () => "/api/v1" }) }
  );
  return exports;
}

test("percent and rate convert exactly, without floating point", () => {
  const { percentToRate, rateToPercent } = load();
  assert.equal(percentToRate("1.75"), "0.0175");
  assert.equal(percentToRate("2"), "0.02");
  assert.equal(percentToRate("0"), "0");
  assert.equal(percentToRate(".5"), "0.005");
  assert.equal(rateToPercent("0.02"), "2");
  assert.equal(rateToPercent("0.0175"), "1.75");
  assert.throws(() => percentToRate("-1"));
  assert.throws(() => percentToRate("2%"));
});

test("saveFeeProfile sends the rules and surfaces the validation message", async () => {
  const requests = [];
  const { saveFeeProfile } = load(async (url, options) => {
    requests.push({ url, options });
    return {
      ok: false,
      json: async () => ({ success: false, error: { message: "Invalid", details: [{ msg: "rate too high" }] } }),
    };
  });
  const rules = [{ name: "UPI", mdr_rate: "0", flat_fee: "0" }];
  await assert.rejects(saveFeeProfile("batch a", rules, false, "0.18"), /rate too high/);
  assert.equal(requests[0].url, "/api/v1/reconciliation/batch%20a/fee-profile");
  assert.equal(requests[0].options.method, "PUT");
  assert.deepEqual(JSON.parse(requests[0].options.body), { rules, apply_tds_194o: false, gst_rate: "0.18" });
});
