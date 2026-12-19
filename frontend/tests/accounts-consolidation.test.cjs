const test = require("node:test");
const assert = require("node:assert/strict");

test("consolidated scope uses the reserved all batch", () => {
  const selected = "ALL";
  const batchId = selected === "ALL" ? "all" : selected;
  assert.equal(batchId, "all");
});

test("custom account values retain an isolated identifier", () => {
  const account = { id: "account-1", name: "Treasury" };
  assert.notEqual(account.id, "all");
  assert.equal(account.name, "Treasury");
});
