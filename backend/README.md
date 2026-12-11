# ReconGrid AI — Backend Engine

[![Python 3.11+](https://img.shields.io/badge/Python-3.11+-brightgreen.svg)](https://python.org)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.110+-teal.svg)](https://fastapi.tiangolo.com)
[![SQLAlchemy 2.0](https://img.shields.io/badge/SQLAlchemy-2.0-red.svg)](https://docs.sqlalchemy.org)
[![Pydantic v2](https://img.shields.io/badge/Pydantic-v2-e92063.svg)](https://docs.pydantic.dev)
[![Alembic](https://img.shields.io/badge/Alembic-Migrations-red.svg)](https://alembic.sqlalchemy.org)
[![Tests Passing](https://img.shields.io/badge/pytest-Passing-brightgreen.svg)](./tests)

[← Back to Main Repository](../README.md) • [Architecture Guide](../ARCHITECTURE.md) • [System Design](../SYSTEM-DESIGN.md) • [Contributing](../CONTRIBUTING.md)

---

## 1. Overview

The `backend` directory contains the core reconciliation engine, ingestion parsers, and financial ledger services for ReconGrid AI.

It is built as an asynchronous **FastAPI** application with **SQLAlchemy 2.0** and **Pydantic v2**, backed by SQLite for zero-config local development and PostgreSQL 15 for production.

### Core Architectural Guarantees:
1. **Zero Floating-Point Math:** All financial values use Python standard library `Decimal(18, 2)` with explicit rounding (`ROUND_HALF_UP`). Floats are rejected at the Pydantic schema boundary.
2. **Deterministic Matching Core:** Reconciliation decisions are made entirely by deterministic rules (UTRs, normalized entropy, fuzzy strings, date windows, fee formulas). No LLM is in the critical decision path.
3. **Guardrailed Natural Language:** The Settlement Q&A Agent uses LLMs (NVIDIA NIM / LLaMA 3.3 70B) strictly for read-only explanation. Every numeric token is cross-checked against database records by a regex guardrail.
4. **Append-Only Auditing:** Human decisions append a successor and link the previous record through `superseded_by_id` in the same transaction. Decision endpoints return the successor ID for subsequent actions such as Undo. A stale decision returns HTTP 409 so the caller can reload the active ledger.

---

## 2. Directory Layout

```
backend/
├── alembic/                # Database migration scripts
│   └── versions/           # Versioned migration files
├── app/
│   ├── api/v1/             # HTTP route controllers
│   │   ├── bank.py         # Bank statement upload (CSV/PDF) and password hints
│   │   ├── demo.py         # Synthetic batch seeding and database reset
│   │   ├── qa.py           # Settlement Q&A query endpoints
│   │   ├── razorpay.py     # Razorpay API sync and stored settlement retrieval
│   │   ├── reconciliation.py # Ledger query, approvals, and conflict resolution
│   │   └── webhooks.py     # HMAC-verified real-time Razorpay webhooks
│   ├── core/
│   │   ├── config.py       # Pydantic Settings management (.env)
│   │   ├── database.py     # Async engine & session factory (SQLite / PostgreSQL)
│   │   ├── locks.py        # Per-batch write lock (advisory lock / BEGIN IMMEDIATE)
│   │   └── logging.py      # Structured JSON logging with structlog
│   ├── models/             # SQLAlchemy async ORM models
│   │   ├── bank_transaction.py
│   │   ├── qa_interaction_log.py
│   │   ├── razorpay_settlement.py
│   │   ├── reconciliation_log.py
│   │   └── webhook_event.py
│   ├── schemas/            # Pydantic v2 schemas (with strict float rejection)
│   ├── services/           # Core domain logic
│   │   ├── diagnostics.py  # Fee formulas (2% MDR + 18% GST, 1% TDS, refunds)
│   │   ├── guardrail.py    # Regex-based anti-hallucination number validator
│   │   ├── ingestion.py    # Statement normalizer & deduplication service
│   │   ├── razorpay_client.py # Async HTTP client with cursor pagination & backoff
│   │   ├── reconciliation.py # 4-tier matching engine & subset-sum scan
│   │   ├── settlement_qa.py  # LLM narration with fact retrieval
│   │   └── tally_export.py   # Accounting ERP XML export generator
│   ├── utils/
│   │   ├── csv_parser.py   # Dialect sniffing, preamble skip, UTR extraction
│   │   ├── fuzzy.py        # Levenshtein distance & token sort ratios
│   │   ├── money.py        # Decimal money arithmetic and INR currency formatters
│   │   └── pdf_parser.py   # Encrypted PDF text & table extractor
│   └── worker.py           # Webhook outbox worker (python -m app.worker)
├── scripts/                # Benchmarking and synthetic data generators
│   ├── benchmark_throughput.py
│   ├── generate_scorecard_report.py
│   └── seed_test_transactions.py
├── tests/                  # Test suites
│   ├── integration/        # Synthetic batch, messy fixtures, and end-to-end flows
│   └── unit/               # Float rejection, schema validation, parser tests
├── alembic.ini             # Alembic configuration
├── pyproject.toml          # Project metadata, dependencies, ruff & mypy configs
└── requirements.txt        # Pinned requirements
```

---

## 3. Local Development Setup

### 1. Create and Activate Virtual Environment

From the `backend/` directory:

```bash
python -m venv .venv
```

* **Windows (PowerShell):**
  ```powershell
  .venv\Scripts\Activate.ps1
  ```
* **macOS / Linux:**
  ```bash
  source .venv/bin/activate
  ```

### 2. Install Dependencies

```bash
pip install -e ".[dev]"
```

### 3. Initialize Database

Copy the default environment configuration (configured for local SQLite by default):

```bash
# Windows: copy .env.example .env
# macOS/Linux: cp .env.example .env
cp .env.example .env

# Apply migrations
alembic upgrade head
```

### 4. Run the API Server

```bash
uvicorn app.main:app --reload --port 8000
```

Open **[http://localhost:8000/docs](http://localhost:8000/docs)** for interactive Swagger API testing.

### API Authentication

Every `/api/v1/*` endpoint requires a bearer token except `POST /api/v1/webhooks/razorpay`, which remains protected by Razorpay HMAC signature verification. Configure per-user credentials through `API_CREDENTIALS_JSON`; each entry contains a SHA-256 digest, a stable user ID (trimmed and limited to 255 characters), and one of `ADMIN`, `CA_REVIEWER`, or `READ_ONLY_AUDITOR`:

```text
API_CREDENTIALS_JSON=[{"token_sha256":"<64-character-sha256-digest>","user_id":"org:user-id","role":"CA_REVIEWER"}]
```

Generate high-entropy tokens for users outside the application, retain the raw token only in the user's secret store, and configure only its digest on the server. Do not commit credentials or tokens. Production requires at least one configured credential.

To generate a CSPRNG-backed 32-byte credential, run:

```bash
python scripts/provision_api_token.py --user-id org:service-user --role CA_REVIEWER
```

The command prints a plaintext token and its SHA-256 configuration digest. Copy the plaintext token immediately to an operator-managed secret store. **The plaintext token cannot be recovered from the digest**, and the provisioning command must not be used to copy or persist plaintext tokens into application logs or repository files. A 64-character digest alone does not prove how the original token was generated; existing credentials remain backward-compatible, but weak or legacy credentials should be rotated by provisioning a new token and replacing its digest.

For local development only, an explicit loopback-only bypass can be enabled with `ENV=development`, `AUTH_DEV_BYPASS=true`, `AUTH_DEV_USER_ID=<local-id>`, and `AUTH_DEV_ROLE=<role>`. This is needed when using the local frontend, whose API requests do not currently include a bearer token. The bypass is disabled by default, ignores forwarded-IP headers, and causes startup validation to fail outside development. Its trimmed user ID has the same 255-character maximum. Automated tests use configured test credentials rather than the bypass.

Local frontend reconciliation actions also require an active attribution signing key. Generate a local key with `python -c "import secrets; print(secrets.token_urlsafe(32))"`, then set `ATTRIBUTION_SIGNING_KEY_ID` and add that key under the same ID in `ATTRIBUTION_SIGNING_KEYRING_JSON`. Do not reuse this development key or enable the bypass in a deployed environment.

### Actor-attribution integrity and external checkpoints

Human reconciliation actions are recorded in a separate HMAC-SHA-256 attribution chain. These events use `ATTRIBUTION_SIGNING_KEYRING_JSON` and `ATTRIBUTION_SIGNING_KEY_ID`; every current and historical attribution or archive signing key must be a printable secret of at least 32 bytes. The active attribution key must be different from `AUDIT_SIGNING_KEY`, which is reserved for audit certificates. Configure key IDs using letters, digits, `.`, `_`, or `-`. Generate new values with a cryptographically secure random generator (for example, Python's `secrets.token_urlsafe(32)`) and store them in the deployment secret manager, not in this repository.

If an earlier deployment used `AUDIT_SIGNING_KEYRING_JSON` for attribution, move those exact key IDs and values into `ATTRIBUTION_SIGNING_KEYRING_JSON` before upgrading. If it used `AUDIT_SIGNING_KEY` as the attribution HMAC key, retain that exact value in the attribution ring under the key ID recorded on those historical events, but configure a different current attribution key for new events. The legacy value is accepted only for verification; it is never selected as the active attribution key. This preserves existing event signatures without re-signing them.

For rotation, add the new key under a new ID while retaining every historical attribution key, then set `ATTRIBUTION_SIGNING_KEY_ID` to the new ID. Existing events are not re-signed. Retain historical keys for as long as any event signed by them must be verifiable; protect encrypted backups separately from database backups and test recovery by restoring the keyring to a controlled environment. Removing a required historical key produces `KEY_UNAVAILABLE`; a missing active key prevents new human mutations.

External snapshots use the independent `ATTRIBUTION_ARCHIVE_SIGNING_KEYRING_JSON` / `ATTRIBUTION_ARCHIVE_SIGNING_KEY_ID` keyring and `ATTRIBUTION_ARCHIVE_AUTH_TOKEN`. Archive signing keys and the archive authentication token must not reuse attribution or certificate signing material. Rotate archive keys by retaining historical archive keys and changing the active ID; do not rewrite old exports.

To enable an external archive, configure `ATTRIBUTION_ARCHIVE_URL` as an HTTPS origin, add its exact host (or `host:port`) to `ATTRIBUTION_ARCHIVE_ALLOWED_HOSTS`, and configure the archive authentication token and independent signing key. Wildcards, URL credentials, non-HTTPS URLs, paths, redirects, and destinations not on this server-side allowlist are rejected. The API never accepts an archive URL from a request. TLS certificate verification is enabled, and archive connections have bounded timeouts.

The configured service must be independently administered and provide immutable/idempotent storage and readback for this protocol:

```text
POST /v1/attribution-checkpoints/{batch_id}/exports
GET  /v1/attribution-checkpoints/{batch_id}/exports/{export_id}
GET  /v1/attribution-checkpoints/{batch_id}/latest
```

The POST receives a signed envelope and an `Idempotency-Key`. The content-addressed export ID remains stable across signing-key rotation: for an existing ID, the archive must return its original signed envelope for the same payload and reject a different payload. The application reads the export back and verifies its HMAC and contents before reporting success. Schedule or invoke the ADMIN-only `POST /api/v1/reconciliation/{batch_id}/attribution-archive` operation to export snapshots. The `GET .../verify-audit-chain` response reports local attribution status separately from `external_archive.status`. Only `CURRENT` coverage with archived checkpoints sets `deletion_protection_verified`; unconfigured, missing, stale, unavailable, or unverifiable archives never do. Coverage applies only through the archived snapshot: it does not automatically archive each subsequent action. The service cannot prove that the configured destination is organizationally independent or truly WORM; those are operator and provider trust requirements. An in-database copy is not independent protection against coordinated database deletion.

### Run the Webhook Worker

In a second terminal (same virtual environment and `.env`):

```bash
python -m app.worker
```

It reconciles webhook events that are still `QUEUED`; see [Webhook acknowledgement and background work](#webhook-acknowledgement-and-background-work). Stop it with Ctrl+C or SIGTERM; an event in progress finishes first.

---

## 4. Testing & Verification

All tests can be executed directly with `pytest`:

```bash
# 1. Quick sanity test (diagnostics unit test, runs in < 1 second)
pytest tests/unit/test_diagnostics.py -v

# 2. Verify schema-level float rejection (Zero-Float Policy)
pytest tests/unit/test_schema_float_rejection.py -v

# 3. Test messy Indian bank statement fixtures (SBI, HDFC, ICICI, Axis)
pytest tests/integration/test_messy_fixtures_e2e.py -v

# 4. Run the 50+ record synthetic batch integration test
pytest tests/integration/test_synthetic_batch.py -v

# 5. Run full test suite with line-by-line coverage
pytest --cov=app --cov-report=term-missing

# 6. Run linting and static type checking
ruff check .
mypy app
```

Tests use a per-run SQLite file under pytest's temporary directory, shared by the test fixtures and reset between tests. Persistent SQLite paths, including `backend/test_recongrid.db`, are refused before destructive setup. PostgreSQL tests require `--postgres`, an explicit `POSTGRES_TEST_DATABASE_URL` with a distinct test database name, and `POSTGRES_TEST_DATABASE_ALLOW_TRUNCATE=YES`; the test database name must differ from the database named by `DATABASE_URL`, even when the URLs use different hosts.

---

## 5. Running Throughput Benchmarks

ReconGrid AI includes an end-to-end benchmark script that creates synthetic transaction batches, executes multi-tier matching, persists results to the database, and measures throughput:

```bash
python scripts/benchmark_throughput.py
```

### Measured Benchmark Results:
| Batch Size | Time | Throughput | Peak RAM | Match Rate | Unresolved Anomalies | Conservation |
|:---:|:---:|:---:|:---:|:---:|:---:|:---:|
| **50** | `0.035s` | **1,424 rows/s** | 1.5 MB | 96.0% | 2 (₹ 99,998.00) | 100% (0 lost) |
| **200** | `0.108s` | **1,855 rows/s** | 2.7 MB | 95.0% | 10 (₹ 499,990.00) | 100% (0 lost) |
| **500** | `0.314s` | **1,594 rows/s** | 6.5 MB | 94.8% | 9 (₹ 449,991.00) | 100% (0 lost) |
| **1,000** | `0.972s` | **1,029 rows/s** | 12.9 MB | 94.8% | 17 (₹ 849,983.00) | 100% (0 lost) |

---

## 6. Zero-Float Policy (How It Works)

Python's standard `float` type uses binary IEEE 754 representations, leading to precision errors in currency calculations:

```python
>>> 100.00 - (100.00 * 0.02) - (100.00 * 0.02 * 0.18)
97.64
>>> float(0.1) + float(0.2)
0.30000000000000004
```

In ReconGrid:
- All monetary fields in `app/schemas/` are typed as `Decimal`.
- Custom Pydantic validators reject raw floats: passing `{"amount": 100.5}` triggers an immediate `ValidationError`. Payloads must supply integers, string representations (`"100.50"`), or paise.
- All calculations in `app/services/diagnostics.py` use `ROUND_HALF_UP` with 2 decimal places.

---

## 7. Useful Terminal (cURL) Commands

```bash
# Seed 60 synthetic records with exact matches, fee deltas, and anomalies
curl -X POST "http://localhost:8000/api/v1/demo/seed?count=60&batch_id=default"

# Get reconciliation summary metrics
curl -X GET "http://localhost:8000/api/v1/reconciliation/default/status"

# Fetch audit scorecard with per-tier breakdown
curl -X GET "http://localhost:8000/api/v1/reconciliation/default/scorecard"

# Ask the Settlement Q&A Agent
curl -X POST "http://localhost:8000/api/v1/qa/ask" \
  -H "Content-Type: application/json" \
  -d '{"query": "Why did order 4521 settle with a delta?", "history": []}'

# Export the reconciled audit ledger as CSV
curl -X GET "http://localhost:8000/api/v1/reconciliation/default/export" -o recongrid_audit.csv
```

---

## 8. Database Migrations (Alembic)

When modifying SQLAlchemy models in `app/models/`:

```bash
# Create an autogenerated migration
alembic revision --autogenerate -m "add index on utr"

# Apply pending migrations
alembic upgrade head

# Roll back the most recent migration
alembic downgrade -1
```

### Webhook acknowledgement and background work

`POST /api/v1/webhooks/razorpay` verifies the HMAC and commits a deduplicated event before responding. Settlement events return HTTP 200 with `data.status = "queued"`, the event ID and `action_taken = "RECONCILIATION_QUEUED"` in the existing API envelope. Settlement upsert and reconciliation then run in a FastAPI background task with its own database session (unless `WEBHOOK_INLINE_RECONCILE=false`, see below); the request session is never passed to the worker. Unsupported events are recorded without scheduling reconciliation.

The stored event status progresses from `QUEUED` to `PROCESSED`. A worker exception rolls back settlement/reconciliation writes, logs `webhook_reconciliation_failed` with the event ID, and records `FAILED`. A redelivery of that same signed event can atomically requeue a failed attempt. Completed or already queued duplicate deliveries are acknowledged without creating another task.

#### Outbox worker and crash recovery

The `QUEUED` row is the outbox entry: it is committed before the provider gets HTTP 200, so it survives an API crash or restart. `python -m app.worker` (the `worker` service in `docker-compose.yml`) polls `processed_webhook_events` and hands each `QUEUED` event to the same `reconcile_webhook_event` the API uses. That call claims the event inside one transaction: it takes the batch lock, re-reads the row only if it is still `QUEUED` (`FOR UPDATE SKIP LOCKED` on PostgreSQL), upserts the settlement, reconciles and marks it `PROCESSED`. There is no separate in-progress status. A crash or kill mid reconcile rolls the whole attempt back, so the row is simply `QUEUED` again, and two callers racing for the same event (API task and worker, or two workers) end with one reconciliation and one no-op.

| Setting | Default | Meaning |
|---|---|---|
| `WEBHOOK_INLINE_RECONCILE` | `true` | `true`: the API still reconciles right after acknowledging (FastAPI background task) and the worker only takes events still `QUEUED` after `WEBHOOK_STALE_AFTER_SECONDS`. `false`: the API only enqueues and the worker reconciles every event on its next poll. `docker-compose.yml` sets `false`. |
| `WEBHOOK_STALE_AFTER_SECONDS` | `60` | How long, measured from the row's `updated_at`, a `QUEUED` event belongs to the in-process task before the worker recovers it. Ignored when inline reconcile is off. |
| `WEBHOOK_WORKER_POLL_SECONDS` | `5` | Sleep between polls when the outbox is empty. |

Without a running worker, inline reconcile still works as before, but an event left `QUEUED` by a crash waits until a worker starts. `FAILED` events are not retried by the worker; a redelivery requeues them as before. The provider has already received HTTP 200, so do not rely on it automatically retrying a later background failure. No production latency guarantee is implied by local tests. The worker does not use Redis yet: the outbox is the PostgreSQL table, so no extra dependency is needed.

#### Per-batch write lock

Every path that rewrites a batch's reconciliation snapshot takes the same lock first, through `app.core.locks.lock_batch`: the webhook reconcile (batch `default`), `POST /bank/upload` (before its first insert), `POST /razorpay/sync` (after the settlement fetch, before its upserts; it commits and releases the lock while refunds are fetched from Razorpay, then takes it again and re-reads before reconciling) and the human mutations (`records/{id}/approve`, `deny`, `revert`, `resolve-conflict` and `{batch_id}/batch-approve`). On PostgreSQL it is `pg_advisory_xact_lock(1380405828, <32-bit key from sha256(batch_id)>)`, so writers of the same batch queue up while other batches are not blocked. SQLite uses `BEGIN IMMEDIATE` before the reads; it has a single writer per database, so there every batch shares the lock and queued work can delay another write. The lock is released on commit/rollback. This keeps a webhook, an upload, a sync or a review action from committing an older snapshot over a newer one. Production latency must be measured with the intended database.

A `settlement.processed` event without a nonempty settlement entity is rejected before an event is recorded, allowing a corrected redelivery. If a provider settlement ID is absent, the fallback uses `setl_` plus a 59-character event-ID digest, keeping the identifier within its 64-character column without truncating common event-ID prefixes.
