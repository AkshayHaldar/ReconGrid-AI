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
const { formatBalanceWarning, formatINR } = exports_;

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

test("very large balances keep their paise", () => {
  const warning = formatBalanceWarning({
    is_balanced: false,
    expected_closing_balance: "123456789012345678.91",
    closing_balance: "-123456789012345678.92",
  });
  assert.match(warning, /gives ₹ 1,23,45,67,89,01,23,45,678\.91,/);
  assert.match(warning, /closes at \(₹ 1,23,45,67,89,01,23,45,678\.92\)/);
});

test("exact formatting agrees with the number path for ordinary amounts", () => {
  for (const value of ["0.00", "-0.00", "7.50", "007.50", "-999.99", "1000.00", "14285900.00"]) {
    assert.equal(formatINR(value), formatINR(Number(value)));
  }
});
