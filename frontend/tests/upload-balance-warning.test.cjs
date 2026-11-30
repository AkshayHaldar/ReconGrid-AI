const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

const source = readFileSync(path.join(__dirname, "../src/lib/formatters.ts"), "utf8");
const compiled = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
}).outputText;
const exports_ = {};
vm.runInNewContext(compiled, { exports: exports_ });
const { formatBalanceWarning } = exports_;

test("no warning without a balance check or when it balances", () => {
  assert.equal(formatBalanceWarning(undefined), null);
  assert.equal(formatBalanceWarning(null), null);
  assert.equal(
    formatBalanceWarning({ is_balanced: true, expected_closing_balance: "10.00", closing_balance: "10.00" }),
    null
  );
});

test("a mismatch names the expected and printed closing balances", () => {
  const warning = formatBalanceWarning({
    is_balanced: false,
    expected_closing_balance: "135000.00",
    closing_balance: "-400.00",
  });
  assert.match(warning, /gives ₹ 1,35,000\.00/);
  assert.match(warning, /closes at \(₹ 400\.00\)/);
});
