const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

function load(file) {
  const exports = {};
  const requests = [];
  let reply = { ok: true, json: async () => ({ data: {} }) };
  const source = readFileSync(path.join(__dirname, "../src/lib", file), "utf8");
  vm.runInNewContext(
    ts.transpileModule(source, {
      compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
    }).outputText,
    {
      exports,
      Error,
      encodeURIComponent,
      process: { env: {} },
      window: {},
      require: () => ({}),
      fetch: async (url, options) => {
        requests.push({ url, options });
        return reply;
      },
    }
  );
  return { ...exports, requests, answer: (next) => { reply = next; } };
}

const ok = (data) => ({ ok: true, json: async () => ({ success: true, data }) });
const refused = (message) => ({ ok: false, json: async () => ({ success: false, error: { message } }) });

test("retryWebhookEvent posts to the encoded event id", async () => {
  const api = load("api.ts");
  api.answer(ok({ status: "queued", event_id: "evt/1", action_taken: "RECONCILIATION_QUEUED" }));

  const ack = await api.retryWebhookEvent("evt/1");

  assert.equal(ack.status, "queued");
  assert.equal(api.requests[0].url, "/api/v1/webhooks/evt%2F1/retry");
  assert.equal(api.requests[0].options.method, "POST");
});

test("retryWebhookEvent surfaces the server's reason, with a fallback", async () => {
  const api = load("api.ts");
  api.answer(refused("Only FAILED webhook events can be retried. This event is PROCESSED."));
  await assert.rejects(() => api.retryWebhookEvent("evt_1"), /This event is PROCESSED/);

  api.answer({ ok: false, json: async () => { throw new Error("not json"); } });
  await assert.rejects(() => api.retryWebhookEvent("evt_1"), /Failed to retry the webhook/);
});

test("verifyAuditChain asks for the batch without caching and returns the result", async () => {
  const api = load("api.ts");
  api.answer(ok({ status: "VERIFIED", tampered: false, total_records: 3, verified_records: 3 }));

  const result = await api.verifyAuditChain("hdfc");

  assert.equal(result.verified_records, 3);
  assert.equal(api.requests[0].url, "/api/v1/reconciliation/hdfc/verify-audit-chain");
  assert.equal(api.requests[0].options.cache, "no-store");

  api.answer(refused("boom"));
  await assert.rejects(() => api.verifyAuditChain("hdfc"), /Failed to verify the audit chain/);
});

test("auditCertificateUrl points at the batch certificate", () => {
  const api = load("api.ts");
  assert.equal(api.auditCertificateUrl(), "/api/v1/reconciliation/default/audit-certificate");
  assert.equal(api.auditCertificateUrl("a b/c"), "/api/v1/reconciliation/a%20b%2Fc/audit-certificate");
});

test("audit verdicts", () => {
  const { auditVerdict } = load("auditChain.ts");
  const verdict = (tampered, total_records) => {
    const { label, canDownload } = auditVerdict({ tampered, total_records });
    return [label, canDownload];
  };
  assert.deepEqual(verdict(false, 12), ["VERIFIED", true]);
  assert.deepEqual(verdict(true, 12), ["COMPROMISED", true]);
  assert.deepEqual(verdict(true, 0), ["COMPROMISED", true]);
  assert.deepEqual(verdict(false, 0), ["NO RECORDS", false]);
});

test("only FAILED events offer a retry", () => {
  const { canRetryWebhook } = load("gatewayPulse.ts");
  assert.equal(canRetryWebhook({ processing_status: "FAILED" }), true);
  for (const processing_status of ["QUEUED", "PROCESSED", "REJECTED_SIGNATURE", "REJECTED_MALFORMED"]) {
    assert.equal(canRetryWebhook({ processing_status }), false, processing_status);
  }
});

test("the row line follows the event through a retry", () => {
  const { retryLine } = load("gatewayPulse.ts");
  const line = (processing_status, notice) => {
    const result = retryLine({ event_id: "evt_1", processing_status }, notice);
    return result && [result.text, result.isError];
  };
  const sent = { eventId: "evt_1" };

  assert.equal(line("FAILED", null), null);
  assert.equal(line("PROCESSED", null), null);
  assert.deepEqual(line("QUEUED", sent), ["Queued for reconciliation.", false]);
  assert.deepEqual(line("PROCESSED", sent), ["Retry succeeded.", false]);
  assert.match(line("FAILED", sent)[0], /failed again/);
  assert.deepEqual(line("PROCESSED", { eventId: "evt_1", error: "refused" }), ["refused", true]);
  assert.equal(line("PROCESSED", { eventId: "evt_other" }), null);
});

test("an accepted retry clears the failed badge of that row only", () => {
  const { markRetryQueued, ingestionLabel, canRetryWebhook } = load("gatewayPulse.ts");
  const failed = (event_id) => ({ event_id, processing_status: "FAILED", ingestion_status: "FAILED", utr: "U1" });

  const rows = markRetryQueued([failed("evt_1"), failed("evt_2")], "evt_1");

  assert.equal(rows[0].processing_status, "QUEUED");
  assert.equal(ingestionLabel(rows[0].ingestion_status), "Reconciliation Triggered");
  assert.equal(canRetryWebhook(rows[0]), false);
  assert.equal(rows[0].utr, "U1");
  assert.equal(rows[1].processing_status, "FAILED");
  assert.equal(rows[1].ingestion_status, "FAILED");
});

test("Tab stays inside the audit chain dialog", () => {
  const { trapTabTarget } = load("auditChain.ts");
  // Close button and download link.
  assert.equal(trapTabTarget(1, 2, false), 0);
  assert.equal(trapTabTarget(0, 2, true), 1);
  assert.equal(trapTabTarget(0, 2, false), null);
  assert.equal(trapTabTarget(1, 2, true), null);
  // Only the close button (empty batch): focus stays on it.
  assert.equal(trapTabTarget(0, 1, false), 0);
  assert.equal(trapTabTarget(0, 1, true), 0);
  // Focus ended up outside the dialog.
  assert.equal(trapTabTarget(-1, 2, false), 0);
  assert.equal(trapTabTarget(-1, 2, true), 1);
  assert.equal(trapTabTarget(-1, 0, false), null);
});
