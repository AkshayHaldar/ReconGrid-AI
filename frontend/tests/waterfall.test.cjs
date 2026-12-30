const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const ts = require("typescript");
const React = require("react");
const { renderToStaticMarkup } = require("react-dom/server");

const src = (file) => readFileSync(path.join(__dirname, "../src", file), "utf8");

// Runs the real modules; only the "@/lib" aliases and the network are supplied by the test.
function load(file, modules = {}, globals = {}) {
  const compiled = ts.transpileModule(src(file), {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2020,
      jsx: ts.JsxEmit.ReactJSX,
      esModuleInterop: true,
    },
  }).outputText;
  const exports_ = {};
  const requireStub = (name) => modules[name] ?? require(name);
  new Function("exports", "require", ...Object.keys(globals), compiled)(exports_, requireStub, ...Object.values(globals));
  return exports_;
}

const formatters = load("lib/formatters.ts");
const waterfallLib = load("lib/waterfall.ts", { "./formatters": formatters });
const { FeeWaterfallBar } = load("components/FeeWaterfallBar.tsx", {
  "@/lib/waterfall": waterfallLib,
  "@/lib/formatters": formatters,
});
const { formatDecimalINR } = formatters;
const { buildWaterfallStages, stageAfterClick } = waterfallLib;

// Figures a double cannot hold, so any pass through a JS number would change the digits.
const SERVER = {
  batch_id: "hdfc",
  total_records: 1203,
  settlement_count: 1200,
  gross_volume: "9007199254740993.07",
  mdr_fees: "180143985094819.86",
  gst_on_fees: "32425917317067.57",
  tds_194o: "90071992547409.93",
  refund_deductions: "0.00",
  expected_net_inflow: "8704557359781695.71",
  net_bank_inflow: "8704557359781695.70",
  variance: "0.01",
  is_in_balance: false,
  unresolved_records: 4,
  unlinked_records: 3,
  unlinked_bank_inflow: "-18450.04",
  stage_counts: {
    gross_volume: 1200,
    mdr_fees: 1100,
    gst_on_fees: 1099,
    tds_194o: 7,
    refund_deductions: 0,
    net_bank_inflow: 1200,
  },
  share_of_gross: {
    mdr_fees: "2.00",
    gst_on_fees: "0.36",
    tds_194o: "1.00",
    refund_deductions: "0.00",
    net_bank_inflow: "96.64",
  },
};

const render = (props) => renderToStaticMarkup(React.createElement(FeeWaterfallBar, props));

test("formatDecimalINR groups server decimal strings without converting them", () => {
  const cases = {
    "0.00": "₹ 0.00",
    "7.5": "₹ 7.50",
    "999.99": "₹ 999.99",
    "1000": "₹ 1,000.00",
    "123456.78": "₹ 1,23,456.78",
    "14285900.00": "₹ 1,42,85,900.00",
    "-18819.79": "(₹ 18,819.79)",
    "-0.00": "₹ 0.00",
    "9007199254740993.07": "₹ 9,00,71,99,25,47,40,993.07",
  };
  for (const [input, expected] of Object.entries(cases)) {
    assert.equal(formatDecimalINR(input), expected, input);
  }
  for (const bad of ["", "abc", "1e5", "1,000.00", "1.005"]) {
    assert.equal(formatDecimalINR(bad), "₹ --", bad);
  }
});

test("stages carry the server's strings and counts in waterfall order", () => {
  const stages = buildWaterfallStages(SERVER);

  assert.deepEqual(
    stages.map((s) => [s.id, s.formattedAmount, s.shareOfGross, s.transactionCount]),
    [
      ["GROSS", "₹ 9,00,71,99,25,47,40,993.07", "100.00", 1200],
      ["MDR_FEE", "₹ 18,01,43,98,50,94,819.86", "2.00", 1100],
      ["GST_TAX", "₹ 3,24,25,91,73,17,067.57", "0.36", 1099],
      ["TDS_194O", "₹ 9,00,71,99,25,47,409.93", "1.00", 7],
      ["REFUNDS", "₹ 0.00", "0.00", 0],
      ["NET_CREDIT", "₹ 8,70,45,57,35,97,81,695.70", "96.64", 1200],
    ]
  );
  assert.deepEqual(
    stages.filter((s) => s.isPositive).map((s) => s.id),
    ["GROSS", "MDR_FEE", "GST_TAX", "TDS_194O", "NET_CREDIT"]
  );
});

test("a negative net inflow gets no bar slice and an empty batch has no gross share", () => {
  const stages = buildWaterfallStages({ ...SERVER, gross_volume: "0.00", net_bank_inflow: "-5.00" });

  assert.equal(stages[0].shareOfGross, "0.00");
  assert.equal(stages.at(-1).isPositive, false);
  assert.equal(stages.at(-1).formattedAmount, "(₹ 5.00)");
});

test("the bar renders the server figures, the variance and the rows left outside", () => {
  const html = render({ waterfall: SERVER });

  for (const stage of buildWaterfallStages(SERVER)) assert.ok(html.includes(stage.formattedAmount), stage.id);
  assert.match(html, /Whole batch: .*1203.* ledger rows/);
  assert.match(html, /Variance: ₹ 0\.01 short of expected/);
  assert.match(html, /Not in this waterfall: .*3 rows.* with no settlement .*\(₹ 18,450\.04\)/);
  assert.match(html, /width:96\.64%/);
  assert.doesNotMatch(html, /In Balance/);
});

test("the badge follows the server: over, unresolved, or in balance", () => {
  assert.match(render({ waterfall: { ...SERVER, variance: "-18819.79" } }), /Variance: ₹ 18,819\.79 over expected/);
  assert.match(render({ waterfall: { ...SERVER, variance: "0.00" } }), /No variance, 4 rows unresolved/);
  assert.match(
    render({ waterfall: { ...SERVER, variance: "0.00", unresolved_records: 0 } }),
    /No variance, 3 rows without a settlement/
  );
  const balanced = render({
    waterfall: { ...SERVER, variance: "0.00", unresolved_records: 0, unlinked_records: 0, is_in_balance: true },
  });
  assert.match(balanced, /Waterfall: In Balance \(₹0\.00 Variance\)/);
  assert.doesNotMatch(balanced, /Not in this waterfall/);
  assert.match(
    render({ waterfall: { ...SERVER, variance: "0.00", unresolved_records: 1 } }),
    /No variance, 1 row unresolved/
  );
});

// Card titles and bar labels of the elements marked as the active filter.
const pressed = (html) =>
  [...html.matchAll(/aria-pressed="true"[^>]*?(?:title|aria-label)="([^":]+)/g)].map((match) => match[1]);

test("a stage click selects that stage's rows, a second click clears it", () => {
  assert.equal(stageAfterClick(null, "REFUNDS"), "REFUNDS");
  assert.equal(stageAfterClick("MDR_FEE", "REFUNDS"), "REFUNDS");
  assert.equal(stageAfterClick("REFUNDS", "REFUNDS"), null);
  assert.equal(stageAfterClick(null, "NET_CREDIT"), "NET_CREDIT");
});

test("only the selected stage is marked active and the filter can be reset", () => {
  const idle = render({ waterfall: SERVER });
  assert.deepEqual(pressed(idle), []);
  assert.doesNotMatch(idle, /Reset Filter/);

  // Net inflow is marked on its card and on its slice of the bar.
  const net = render({ waterfall: SERVER, activeStage: "NET_CREDIT" });
  assert.deepEqual(pressed(net), ["Net Bank Inflow", "Net Bank Inflow"]);
  assert.match(net, /Reset Filter/);

  // A zero refund total has no bar slice, only the card.
  assert.deepEqual(pressed(render({ waterfall: SERVER, activeStage: "REFUNDS" })), ["Refund Deductions"]);
});

test("loading, failure and empty batches show no figures", () => {
  assert.match(render({ waterfall: null }), /Loading fee &amp; tax waterfall/);
  const failed = render({ waterfall: null, failed: true });
  assert.match(failed, /could not be loaded/);
  assert.match(failed, /Retry/);
  assert.doesNotMatch(failed, /₹/);
  assert.equal(render({ waterfall: { ...SERVER, total_records: 0 } }), "");
});

test("the waterfall code does no number conversion or arithmetic on amounts", () => {
  const forbidden = /parseFloat|parseInt|\bNumber\(|toFixed|Math\.|formatINR|ReconciliationRecordItem/;
  for (const file of ["lib/waterfall.ts", "lib/useFeeWaterfall.ts", "components/FeeWaterfallBar.tsx"]) {
    assert.doesNotMatch(src(file), forbidden, file);
  }
  const formatter = src("lib/formatters.ts").split("export function formatDecimalINR")[1].split("\n}\n")[0];
  assert.doesNotMatch(formatter, /parseFloat|parseInt|\bNumber\(|toFixed|Math\./);
  // The cards no longer receive the loaded ledger window.
  assert.doesNotMatch(src("components/SummaryCards.tsx"), /records(\?:|=\{| = \[\])|ReconciliationRecordItem/);
});

test("fetchWaterfall asks for the whole batch with no ledger filters", async () => {
  const urls = [];
  const api = load("lib/api.ts", {}, {
    process: { env: {} },
    window: {},
    fetch: async (url) => {
      urls.push(url);
      return Response.json({ data: SERVER });
    },
  });

  assert.deepEqual(await api.fetchWaterfall("hdfc bank"), SERVER);
  assert.deepEqual(urls, ["/api/v1/reconciliation/hdfc%20bank/waterfall"]);
});

test("fetchRecordWindow passes the stage to the server, which picks the rows", async () => {
  const urls = [];
  const api = load("lib/api.ts", {}, {
    process: { env: {} },
    window: {},
    fetch: async (url) => {
      urls.push(url);
      return Response.json({ data: { records: [], total_count: 0, next_cursor: null, has_more: false } });
    },
  });
  const query = { batchId: "hdfc", status: "ALL", search: "", diagnostic: "ALL", sort: "date", direction: "desc" };

  await api.fetchRecordWindow({ ...query, waterfallStage: "REFUNDS" });
  await api.fetchRecordWindow(query);

  const [staged, plain] = urls.map((url) => new URL(url, "http://local").searchParams);
  assert.deepEqual(
    [staged.get("waterfall_stage"), staged.get("status"), staged.get("diagnostic")],
    ["REFUNDS", "ALL", "ALL"]
  );
  assert.equal(plain.has("waterfall_stage"), false);
});

test("fetchWaterfall rejects on an error response", async () => {
  const api = load("lib/api.ts", {}, {
    process: { env: {} },
    window: {},
    fetch: async () => new Response("nope", { status: 500 }),
  });

  await assert.rejects(api.fetchWaterfall("hdfc"), /Failed to fetch fee waterfall/);
});
