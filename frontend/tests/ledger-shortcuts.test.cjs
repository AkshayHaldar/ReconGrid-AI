const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");
const React = require("react");

function compile(file, jsx) {
  const source = readFileSync(path.join(__dirname, file), "utf8");
  return ts.transpileModule(source, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2020,
      esModuleInterop: true,
      ...(jsx ? { jsx: ts.JsxEmit.ReactJSX } : {}),
    },
  }).outputText;
}

const shortcuts = {};
vm.runInNewContext(compile("../src/lib/ledgerShortcuts.ts"), { exports: shortcuts });
const { ledgerShortcut, moveFocus, refocusAfterChange, isTypingTarget, canReview, revealDelta, focusAnnouncement } = shortcuts;

const idle = { overlayOpen: false, rowFocused: false };
const focused = { overlayOpen: false, rowFocused: true };
const plain = (value) => JSON.parse(JSON.stringify(value));

test("J/K always move, arrows only once a row is focused", () => {
  assert.deepEqual(plain(ledgerShortcut({ key: "j" }, idle)), { type: "move", delta: 1 });
  assert.deepEqual(plain(ledgerShortcut({ key: "k" }, idle)), { type: "move", delta: -1 });
  // Caps Lock sends upper case without Shift.
  assert.deepEqual(plain(ledgerShortcut({ key: "J" }, idle)), { type: "move", delta: 1 });
  assert.equal(ledgerShortcut({ key: "ArrowDown" }, idle), null);
  assert.equal(ledgerShortcut({ key: "ArrowUp" }, idle), null);
  assert.deepEqual(plain(ledgerShortcut({ key: "ArrowDown" }, focused)), { type: "move", delta: 1 });
  assert.deepEqual(plain(ledgerShortcut({ key: "ArrowUp" }, focused)), { type: "move", delta: -1 });
});

test("A/D need a focused row and ignore key repeat", () => {
  assert.equal(ledgerShortcut({ key: "a" }, idle), null);
  assert.equal(ledgerShortcut({ key: "d" }, idle), null);
  assert.deepEqual(plain(ledgerShortcut({ key: "a" }, focused)), { type: "approve" });
  assert.deepEqual(plain(ledgerShortcut({ key: "D" }, focused)), { type: "deny" });
  assert.equal(ledgerShortcut({ key: "a", repeat: true }, focused), null);
  assert.equal(ledgerShortcut({ key: "d", repeat: true }, focused), null);
});

test("tabs 1 to 6, search and assistant keys", () => {
  const tabs = ["1", "2", "3", "4", "5", "6"].map((key) => ledgerShortcut({ key }, idle).tab);
  assert.deepEqual(tabs, ["ALL", "MATCHED", "SUGGESTED", "CONFLICT", "EXCEPTION", "PENDING_SETTLEMENT_DATA"]);
  assert.deepEqual(plain(ledgerShortcut({ key: "/" }, idle)), { type: "search" });
  assert.deepEqual(plain(ledgerShortcut({ key: "?", shiftKey: true }, idle)), { type: "assistant" });
});

test("nothing fires behind an open dialog", () => {
  const overlay = { overlayOpen: true, rowFocused: true };
  for (const key of ["j", "k", "a", "d", "ArrowDown", "1", "6", "/", "?", "Escape"]) {
    assert.equal(ledgerShortcut({ key }, overlay), null, key);
  }
});

test("browser combos and Shift+letter are left alone", () => {
  for (const mod of ["ctrlKey", "metaKey", "altKey"]) {
    for (const key of ["a", "d", "j", "k", "1", "/"]) {
      assert.equal(ledgerShortcut({ key, [mod]: true }, focused), null, `${mod}+${key}`);
    }
  }
  assert.equal(ledgerShortcut({ key: "J", shiftKey: true }, focused), null);
  assert.equal(ledgerShortcut({ key: "A", shiftKey: true }, focused), null);
  assert.equal(ledgerShortcut({ key: "x" }, focused), null);
  assert.equal(ledgerShortcut({ key: "Enter" }, focused), null);
});

test("Escape clears row focus only when a row is focused", () => {
  assert.equal(ledgerShortcut({ key: "Escape" }, idle), null);
  assert.deepEqual(plain(ledgerShortcut({ key: "Escape" }, focused)), { type: "clearFocus" });
});

test("moveFocus starts at the first row and stops at both ends", () => {
  const ids = ["a", "b", "c"];
  assert.equal(moveFocus(ids, null, 1), "a");
  assert.equal(moveFocus(ids, null, -1), "a");
  assert.equal(moveFocus(ids, "a", 1), "b");
  assert.equal(moveFocus(ids, "c", 1), "c");
  assert.equal(moveFocus(ids, "a", -1), "a");
  assert.equal(moveFocus(ids, "gone", 1), "a");
  assert.equal(moveFocus([], null, 1), null);
});

test("refocusAfterChange keeps focus through reloads and takes the row at the same spot", () => {
  assert.deepEqual(plain(refocusAfterChange(["a", "b", "c"], "b", 0)), { focusedId: "b", index: 1 });
  // Reload in progress: keep the id until rows come back.
  assert.deepEqual(plain(refocusAfterChange([], "b", 1)), { focusedId: "b", index: 1 });
  // "b" was approved out of the Suggested tab: "c" moved up into its slot.
  assert.deepEqual(plain(refocusAfterChange(["a", "c"], "b", 1)), { focusedId: "c", index: 1 });
  // The last row left: fall back to the new last row.
  assert.deepEqual(plain(refocusAfterChange(["a"], "c", 2)), { focusedId: "a", index: 0 });
  assert.deepEqual(plain(refocusAfterChange(["a"], null, 3)), { focusedId: null, index: 3 });
});

test("typing targets and reviewable rows", () => {
  for (const tagName of ["INPUT", "TEXTAREA", "SELECT"]) assert.equal(isTypingTarget({ tagName }), true);
  assert.equal(isTypingTarget({ tagName: "DIV", isContentEditable: true }), true);
  assert.equal(isTypingTarget({ tagName: "BUTTON" }), false);
  assert.equal(isTypingTarget(null), false);
  assert.equal(canReview({ match_status: "SUGGESTED" }), true);
  for (const match_status of ["MATCHED", "CONFLICT", "EXCEPTION", "PENDING_SETTLEMENT_DATA"]) {
    assert.equal(canReview({ match_status }), false);
  }
  assert.equal(canReview(undefined), false);
});

test("revealDelta scrolls only as far as needed to clear the sticky headers", () => {
  // Band 100..500 (100 = bottom of a sticky header).
  assert.equal(revealDelta(200, 250, 100, 500), 0);
  assert.equal(revealDelta(80, 130, 100, 500), -20); // under the header: scroll up
  assert.equal(revealDelta(480, 530, 100, 500), 30); // below the fold: scroll down
  assert.equal(revealDelta(600, 1200, 100, 500), 500); // taller than the band: align its top
  assert.equal(revealDelta(100, 500, 100, 500), 0);
});

test("focusAnnouncement says which row A/D act on, and only offers them on suggestions", () => {
  assert.equal(
    focusAnnouncement({ bank_utr: "UTR1", bank_amount: "1037.00", match_status: "SUGGESTED" }, 2, 60),
    "Row 2 of 60: UTR1, 1037.00, suggested match. Press A to approve or D to deny."
  );
  assert.equal(
    focusAnnouncement({ bank_utr: null, bank_amount: "5.00", match_status: "CONFLICT" }, 1, 3),
    "Row 1 of 3: no UTR, 5.00, conflict."
  );
});

// Runs the real dashboard page with a tiny stateful hooks shim, so the keydown
// listener, the focus state and the approve/deny handlers are exercised together.
function mountDashboard(initialRecords) {
  const slots = [];
  let cursor = 0;
  let dirty = false;
  let pending = [];
  const store = { records: initialRecords };
  const listeners = {};
  const calls = { approve: [], deny: [] };
  const dialog = { open: false };

  const changed = (prev, next) => !prev || !next || prev.length !== next.length || next.some((d, i) => !Object.is(d, prev[i]));
  const hooks = {
    ...React,
    useState(initial) {
      const i = cursor++;
      if (!(i in slots)) slots[i] = { value: initial };
      const slot = slots[i];
      return [slot.value, (next) => {
        const value = typeof next === "function" ? next(slot.value) : next;
        if (!Object.is(value, slot.value)) { slot.value = value; dirty = true; }
      }];
    },
    useRef(initial) {
      const i = cursor++;
      if (!(i in slots)) slots[i] = { current: initial };
      return slots[i];
    },
    useMemo(fn, deps) {
      const i = cursor++;
      if (!(i in slots) || changed(slots[i].deps, deps)) slots[i] = { value: fn(), deps };
      return slots[i].value;
    },
    useCallback(fn, deps) {
      return hooks.useMemo(() => fn, deps);
    },
    useEffect(fn, deps) {
      const i = cursor++;
      if (!(i in slots) || deps === undefined || changed(slots[i].deps, deps)) {
        slots[i] = { deps };
        pending.push(fn);
      }
    },
  };

  const exports = {};
  vm.runInNewContext(compile("../src/app/page.tsx", true), {
    exports,
    console: { error() {} },
    setTimeout: () => 0,
    clearTimeout() {},
    window: {
      addEventListener: (type, fn) => { listeners[type] = fn; },
      removeEventListener() {},
      open() {},
    },
    document: {
      getElementById: () => null,
      querySelector: (selector) => (selector === '[role="dialog"]' && dialog.open ? {} : null),
    },
    require(name) {
      if (name === "react") return hooks;
      if (name === "react/jsx-runtime") return require(name);
      if (name === "@/lib/ledgerShortcuts") return shortcuts;
      if (name === "@/lib/api") return {
        fetchStatus: async () => ({ total_records: store.records.length }),
        approveRecord: async (id) => { calls.approve.push(id); return { ...store.records.find((r) => r.id === id), match_status: "MATCHED" }; },
        denyRecord: async (id) => { calls.deny.push(id); return { ...store.records.find((r) => r.id === id), match_status: "EXCEPTION" }; },
      };
      if (name === "@/lib/useLedgerRecords") return {
        useLedgerRecords: () => ({
          records: store.records, loading: false, revision: 0, totalCount: store.records.length, hasMore: false, error: null,
          pager: {
            setRecords(update) { store.records = update(store.records); dirty = true; },
            reload: async () => {},
          },
        }),
      };
      return new Proxy({}, { get: (_, key) => key });
    },
  });

  let tree;
  function settle() {
    for (let round = 0; round < 25; round++) {
      dirty = false;
      cursor = 0;
      tree = exports.default();
      const effects = pending;
      pending = [];
      effects.forEach((fn) => fn());
      if (!dirty) return;
    }
    throw new Error("dashboard did not settle");
  }
  function find(node, type) {
    if (!node || typeof node !== "object") return;
    if (node.type === type) return node.props;
    for (const child of React.Children.toArray(node.props?.children)) {
      const result = find(child, type);
      if (result) return result;
    }
  }
  settle();

  return {
    calls,
    dialog,
    store,
    settle,
    table: () => find(tree, "ReconciliationTable"),
    announced: () => {
      let text = null;
      (function walk(node) {
        if (!node || typeof node !== "object") return;
        if (node.props?.["data-testid"] === "ledger-focus-announcer") text = node.props.children;
        React.Children.toArray(node.props?.children).forEach(walk);
      })(tree);
      return text;
    },
    header: () => find(tree, "Header"),
    press(key, extra = {}) {
      let prevented = false;
      listeners.keydown({ key, target: { tagName: "BODY" }, preventDefault: () => { prevented = true; }, ...extra });
      settle();
      return prevented;
    },
  };
}

const rows = () => [
  { id: "r1", match_status: "MATCHED", bank_utr: "U1", bank_amount: "10.00" },
  { id: "r2", match_status: "SUGGESTED", bank_utr: "U2", bank_amount: "20.00" },
  { id: "r3", match_status: "SUGGESTED", bank_utr: "U3", bank_amount: "30.00" },
  { id: "r4", match_status: "CONFLICT", bank_utr: "U4", bank_amount: "40.00" },
];

test("dashboard: J/K move the focused row passed to the table", () => {
  const page = mountDashboard(rows());
  assert.equal(page.table().focusedRecordId, null);
  page.press("j");
  assert.equal(page.table().focusedRecordId, "r1");
  page.press("j");
  page.press("ArrowDown");
  assert.equal(page.table().focusedRecordId, "r3");
  page.press("k");
  assert.equal(page.table().focusedRecordId, "r2");
  page.press("Escape");
  assert.equal(page.table().focusedRecordId, null);
});

test("dashboard: the live region announces the focused row", () => {
  const page = mountDashboard(rows());
  assert.equal(page.announced(), "");
  page.press("j");
  assert.equal(page.announced(), "Row 1 of 4: U1, 10.00, matched.");
  page.press("j");
  assert.equal(page.announced(), "Row 2 of 4: U2, 20.00, suggested match. Press A to approve or D to deny.");
  page.press("Escape");
  assert.equal(page.announced(), "");
});

test("dashboard: A approves and D denies only the focused SUGGESTED row", () => {
  const page = mountDashboard(rows());
  page.press("j"); // r1 is MATCHED
  assert.equal(page.press("a"), false);
  assert.deepEqual(page.calls.approve, []);

  page.press("j"); // r2
  assert.equal(page.press("a"), true);
  assert.deepEqual(page.calls.approve, ["r2"]);
  // Optimistic update already made it MATCHED, so a second A is a no-op.
  page.press("a");
  assert.deepEqual(page.calls.approve, ["r2"]);

  page.press("j"); // r3
  page.press("d");
  assert.deepEqual(page.calls.deny, ["r3"]);

  page.press("j"); // r4 is CONFLICT
  page.press("a");
  page.press("d");
  assert.deepEqual(page.calls.approve, ["r2"]);
  assert.deepEqual(page.calls.deny, ["r3"]);
});

test("dashboard: shortcuts do nothing while typing or behind a modal or dialog", () => {
  const page = mountDashboard(rows());
  page.press("j");
  page.press("j"); // r2, SUGGESTED

  page.press("a", { target: { tagName: "INPUT", blur() {} } });
  page.press("j", { target: { tagName: "TEXTAREA", blur() {} } });
  assert.deepEqual(page.calls.approve, []);
  assert.equal(page.table().focusedRecordId, "r2");

  page.header().onOpenUpload();
  page.settle();
  page.press("a");
  page.press("j");
  assert.deepEqual(page.calls.approve, []);
  assert.equal(page.table().focusedRecordId, "r2");

  const fresh = mountDashboard(rows());
  fresh.press("j");
  fresh.press("j");
  fresh.dialog.open = true; // e.g. the shortcuts modal or gateway drawer in Header
  fresh.press("d");
  assert.deepEqual(fresh.calls.deny, []);
  fresh.dialog.open = false;
  fresh.press("d");
  assert.deepEqual(fresh.calls.deny, ["r2"]);
});

test("dashboard: focus moves to the next row when the focused one leaves the list", () => {
  const page = mountDashboard(rows());
  page.press("j");
  page.press("j"); // r2
  // Ledger reload after approving from the Suggested tab: r2 is gone.
  page.store.records = [];
  page.settle();
  assert.equal(page.table().focusedRecordId, "r2");
  page.store.records = rows().filter((r) => r.id !== "r2");
  page.settle();
  assert.equal(page.table().focusedRecordId, "r3");
});
