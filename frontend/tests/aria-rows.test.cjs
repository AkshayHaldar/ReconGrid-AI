const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

const source = readFileSync(path.join(__dirname, "../src/lib/ariaRows.ts"), "utf8");
const compiled = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
}).outputText;
const mod = {};
vm.runInNewContext(compiled, { exports: mod });
const { rowIndexFor, rowCountFor } = mod;

const componentSource = readFileSync(
  path.join(__dirname, "../src/components/ReconciliationTable.tsx"),
  "utf8",
);

test("row indices start at 2 under the header row and stay contiguous when nothing is expanded", () => {
  assert.equal(rowIndexFor(0, -1), 2);
  assert.equal(rowIndexFor(4, -1), 6);
});

test("an expanded record's detail row shifts every later record down by one", () => {
  assert.equal(rowIndexFor(0, 1), 2);
  assert.equal(rowIndexFor(1, 1), 3); // the expanded record itself
  assert.equal(rowIndexFor(2, 1), 5); // row 4 is the detail row
  assert.equal(rowIndexFor(3, 1), 6);
});

test("record and detail rows never share a row index", () => {
  const expandedIndex = 2;
  const rows = 6;
  const indices = [];
  for (let i = 0; i < rows; i += 1) {
    indices.push(rowIndexFor(i, expandedIndex));
    if (i === expandedIndex) indices.push(rowIndexFor(i, expandedIndex) + 1);
  }
  assert.deepEqual(indices, [2, 3, 4, 5, 6, 7, 8]);
  assert.equal(new Set(indices).size, indices.length);
});

test("row count covers the header, the loaded records and the expanded detail row", () => {
  assert.equal(rowCountFor(3, false, -1), 4);
  assert.equal(rowCountFor(3, false, 1), 5);
  assert.equal(rowCountFor(0, false, -1), 1);
});

test("row count stays unknown while another page can still load", () => {
  assert.equal(rowCountFor(3, true, -1), -1);
  assert.equal(rowCountFor(3, true, 2), -1);
});

test("the record row and its detail row use different aria-rowindex values", () => {
  assert.match(componentSource, /aria-rowindex=\{rowIndex\}/);
  assert.match(componentSource, /<tr id=\{detailId\} aria-rowindex=\{rowIndex \+ 1\}/);
  assert.doesNotMatch(componentSource, /aria-rowindex=\{index \+ 2\}/);
});

test("the table's aria-rowcount comes from the shared helper", () => {
  assert.match(componentSource, /aria-rowcount=\{rowCountFor\(sortedRecords\.length, hasMore, expandedIndex\)\}/);
});

test("the chevron is a button that exposes the expanded state", () => {
  const cell = /Expand\/Collapse Chevron[\s\S]*?<\/td>/.exec(componentSource)[0];
  assert.match(cell, /<button/);
  assert.match(cell, /type="button"/);
  assert.match(cell, /aria-expanded=\{isExpanded\}/);
  assert.match(cell, /aria-controls=\{detailId\}/);
  assert.match(cell, /aria-label=\{isExpanded \?/);
  assert.match(cell, /e\.stopPropagation\(\)/);
  assert.match(cell, /onToggle\(r\.id\)/);
});

test("aria-controls points at the detail row the row renders", () => {
  assert.match(componentSource, /const detailId = `record-detail-\$\{r\.id\}`;/);
  assert.match(componentSource, /<tr id=\{detailId\}/);
});
