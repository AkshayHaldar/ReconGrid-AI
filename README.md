# ReconGrid AI

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](https://opensource.org/licenses/MIT)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11+-brightgreen.svg)](https://python.org)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.110+-teal.svg)](https://fastapi.tiangolo.com)
[![Next.js 14](https://img.shields.io/badge/Next.js-14.2-black.svg)](https://nextjs.org)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL-15-316192.svg?logo=postgresql&logoColor=white)](https://www.postgresql.org)
[![Alembic](https://img.shields.io/badge/Alembic-Migrations-red.svg)](https://alembic.sqlalchemy.org)
[![Backend CI](https://github.com/AkshayHaldar/ReconGrid-AI/actions/workflows/backend-ci.yml/badge.svg)](https://github.com/AkshayHaldar/ReconGrid-AI/actions/workflows/backend-ci.yml)
[![PRs Welcome](https://img.shields.io/badge/PRs-Welcome-green.svg)](./CONTRIBUTING.md)
[![SWoC27](https://img.shields.io/badge/Featured-SWoC27-orange.svg)](./CONTRIBUTING.md)
[![woc-27](https://img.shields.io/badge/Featured-woc--27-purple.svg)](./CONTRIBUTING.md)

An open-source, audit-grade settlement reconciliation and discrepancy-diagnostic engine with a guardrailed Q&A assistant for Razorpay merchants and finance teams.

Originally built for **Razorpay Buildathon 2026 (Track 04: AI Finance Controller)**, ReconGrid AI replaces manual `VLOOKUP` reconciliation with deterministic `Decimal` matching, automated fee/tax diagnostics, tamper-evident SHA-256 audit chains, and one-click CA approval workflows.

---

## Why ReconGrid AI?

A ₹10,000.00 customer payment never lands as ₹10,000.00 in your bank account:

```
Gross customer payment:                    ₹ 10,000.00
 - Gateway fee (2.0% MDR):                 -   ₹ 200.00
 - 18% GST on fee (18% of ₹200):           -    ₹ 36.00
 - E-commerce TDS (Section 194-O, 1%):     -   ₹ 100.00
────────────────────────────────────────────────────────
Net amount credited to your bank:           ₹ 9,664.00
```

Add batched settlements, mid-cycle refund clawbacks, dispute holdbacks, and messy bank CSVs/PDFs (HDFC, SBI, ICICI, Axis, Kotak, PNB, Bank of Baroda, Federal, Canara), and finance teams lose hours every month reconciling statements.

**Strict Architectural Boundary:**
1. **100% Deterministic Money Math:** All matching, fee decomposition, TDS/GST schedules, and trial balances use Python `Decimal(18, 2)` (`ROUND_HALF_UP`)—zero floating-point math, zero AI in financial decisions.
2. **Guardrailed AI Explanations:** The Settlement Q&A Agent narrates pre-computed database facts only, backed by a regex numeric guardrail (`app/services/guardrail.py`) that rejects any hallucinated numbers.
3. **Zero Silent Drops & Tamper-Evident Audit:** Every ingested row is conserved ($\sum(\text{matched} + \text{suggested} + \text{conflicts} + \text{exceptions} + \text{pending}) = \text{total ingested}$) in an append-only, SHA-256 chained ledger with month-end period sign-off.

> **Fintech Terms at a Glance:** **UTR** (*Unique Transaction Reference*) is the bank transfer ID used as our primary match key. Razorpay APIs send amounts in integer **paise** (`₹100.00 = 10000 paise`), which ingestion normalizes into `Decimal` rupees.

---

## Architecture & Matching Pipeline

```
Bank Statements (CSV / Encrypted PDF)       Razorpay Gateway (REST API / Webhooks)
                 │                                           │
                 └─────────────────────┬─────────────────────┘
                                       ▼
                     ┌───────────────────────────────────┐
                     │ Deterministic Multi-Tier Matcher  │
                     │ • Tier 1:   Exact UTR + Amount    │
                     │ • Tier 1.5: Normalized UTR (98%)  │
                     │ • Tier 2:   Fuzzy Narration (90%) │
                     │ • Tier 0:   Date Fallback (±3d)   │
                     │ • Tier 3:   MDR/GST/TDS/Refund/   │
                     │             Dispute/Subset-Sum    │
                     └─────────────────┬─────────────────┘
                                       │
                       ┌───────────────┴───────────────┐
                       ▼                               ▼
         ┌───────────────────────────┐   ┌───────────────────────────┐
         │ Append-Only Audit Ledger  │   │ Guardrailed Q&A Assistant │
         │ • 1-click CA approve/deny │   │ • Deterministic tools     │
         │ • Conflict displacement   │   │ • Regex number guardrail  │
         │ • CSV / XLSX / Tally XML  │   │ • Logged to qa_history    │
         └───────────────────────────┘   └───────────────────────────┘
```

### Measured Throughput Benchmarks

| Batch Size | Time | Throughput | Peak RAM | Match Rate | Conservation |
|:---:|:---:|:---:|:---:|:---:|:---:|
| **50** | 0.035s | 1,424 rows/s | 1.5 MB | 96.0% | 100% (0 lost) |
| **200** | 0.108s | 1,855 rows/s | 2.7 MB | 95.0% | 100% (0 lost) |
| **500** | 0.314s | 1,594 rows/s | 6.5 MB | 94.8% | 100% (0 lost) |
| **1,000** | 0.972s | 1,029 rows/s | 12.9 MB | 94.8% | 100% (0 lost) |
| **5,000** | 32.63s | 153 rows/s | 67.5 MB | 94.7% | 100% (0 lost) |

---

## Tech Stack

- **Backend:** Python 3.11+, FastAPI, Pydantic v2, SQLAlchemy 2.0 (async), Alembic
- **Database:** SQLite (`aiosqlite`) for local dev / PostgreSQL 15 (`asyncpg`) for production & Docker
- **Frontend:** Next.js 14 (App Router), TypeScript, Tailwind CSS, TanStack Virtual, Lucide icons
- **Infrastructure:** Docker & Docker Compose, Redis 7, background webhook outbox worker
- **Gateway & AI/OCR:** Razorpay REST API + HMAC-SHA256 webhooks; NVIDIA NIM, OpenAI, Anthropic, or offline Ollama / vLLM for Q&A; Gemini, OpenAI Vision, or OCR.space for scanned PDFs

---

## Quickstart (3 Minutes)

No live Razorpay keys or real bank files are required—use the built-in synthetic data seeder.

**Prerequisites:** Python 3.11+, Node.js 20+, Git *(Docker Compose optional for PostgreSQL + Redis)*.

### 1. Backend
```bash
git clone https://github.com/AkshayHaldar/ReconGrid-AI.git
cd ReconGrid-AI/backend

python -m venv .venv
# Windows (PowerShell): .venv\Scripts\Activate.ps1
# macOS / Linux:        source .venv/bin/activate

pip install -r requirements.txt
cp .env.example .env          # On Windows: copy .env.example .env
# Optional: set ENABLE_DEMO=true in .env to enable /api/v1/demo/* endpoints

alembic upgrade head
uvicorn app.main:app --reload --port 8000
```
*(Optional)* Run `python -m app.worker` in another terminal to recover stale `QUEUED` webhooks. API docs: [http://localhost:8000/docs](http://localhost:8000/docs).

### 2. Frontend
```bash
cd ../frontend
npm install
npm run dev
```
Open [http://localhost:3000](http://localhost:3000).

### 3. Seed Demo Data
With `ENABLE_DEMO=true` in `.env`, seed 60 synthetic records across all matching tiers:
```bash
curl -X POST "http://localhost:8000/api/v1/demo/seed?count=60&batch_id=default"
```

### Alternative: Docker Compose
```bash
docker compose up --build -d
```
Starts PostgreSQL 15 (`5432`), Redis 7 (`6379`), FastAPI backend (`8000`), webhook worker, and Next.js frontend (`3000`).

---

## Testing & CI Checks

```bash
# Backend (from backend/)
pip install -e ".[dev]"
pytest -v
pytest --cov=app --cov-report=term-missing
ruff check . && ruff format --check . && mypy .
python scripts/benchmark_throughput.py

# Frontend (from frontend/)
npm test && npm run lint && npx tsc --noEmit && npm run build
npm run test:e2e      # Playwright E2E suite (auto-starts backend & frontend)
```

**Required CI Status Checks (`main`):** `Backend pytest`, `Ruff`, `mypy`, `Frontend typecheck`, `Frontend lint`, `Frontend production build`, `Security audit`, `Backend Docker build`, `Frontend Docker build`, and `PostgreSQL integration tests`.

<details>
<summary>Sample cURL workflow</summary>

```bash
curl -X POST "http://localhost:8000/api/v1/demo/seed?count=60&batch_id=default"
curl -X GET "http://localhost:8000/api/v1/reconciliation/default/status"
curl -X GET "http://localhost:8000/api/v1/reconciliation/default/scorecard"
curl -X POST "http://localhost:8000/api/v1/qa/ask" -H "Content-Type: application/json" \
  -d '{"query": "Why did order 4521 settle with a delta?", "history": []}'
curl -X GET "http://localhost:8000/api/v1/reconciliation/default/export" -o recongrid_audit.csv
```

</details>

---

## API Reference

All application endpoints are prefixed with `/api/v1` (`/health` and `/metrics` are root-level).

| Area | Endpoints |
|---|---|
| **Bank Statements** | `POST /bank/upload`, `GET /bank/transactions`, `GET /bank/password-hints` |
| **Razorpay & Webhooks** | `POST /razorpay/sync`, `GET /razorpay/settlements`, `POST /webhooks/razorpay`, `GET /webhooks/recent`, `GET /webhooks/health` |
| **Reconciliation Ledger** | `GET /reconciliation/{batch_id}/status`, `scorecard`, `waterfall`, `records`, `lock`, `verify-audit-chain` |
| **CA Actions & Close** | `POST /reconciliation/records/{record_id}/approve`, `deny`, `revert`, `resolve-conflict`; `POST /reconciliation/{batch_id}/batch-approve`, `lock` |
| **Exports & Schedules** | `GET /reconciliation/{batch_id}/export`, `export-xlsx`, `export-tally-xml`, `tax-schedule`, `tax-schedule/export`, `scorecard/export`, `audit-certificate` |
| **Audit Q&A** | `POST /qa/ask`, `GET /qa/history` |
| **Demo & Ops** | `POST /demo/seed`, `POST /demo/reset`, `GET /demo/sample-statement`, `GET /health`, `GET /metrics` |

**Rate limiting.** `POST /qa/ask`, `POST /bank/upload` and `POST /webhooks/razorpay` allow a limited number of requests per client IP in a sliding window (defaults: 30, 20 and 300 per 60 seconds; `RATE_LIMIT_QA_ASK`, `RATE_LIMIT_BANK_UPLOAD`, `RATE_LIMIT_WEBHOOK_RAZORPAY`, `RATE_LIMIT_WINDOW_SECONDS`; `0` turns a limit off, `RATE_LIMIT_ENABLED=false` turns all off). Over the limit the API answers `429` with a `Retry-After` header and `{"success": false, "error": {"code": "RATE_LIMITED", ...}}`. Counts live in Redis (`REDIS_URL`) when `ENV=production` (or `RATE_LIMIT_BACKEND=redis`) and in process memory otherwise; if Redis is unreachable the API keeps limiting from memory. Behind a reverse proxy set `RATE_LIMIT_TRUST_PROXY_HEADERS=true` so the client IP is read from `X-Forwarded-For`, and only when the proxy overwrites that header.

---

## Open Source & Contributing

ReconGrid AI is currently featured in **SWoC27** (Social Winter of Code 2027) and **woc-27** (Winter of Code 2027).

Before starting work on any issue:
1. **Ask before you work:** Comment on the issue and wait for a maintainer to assign it to you.
2. **State your program:** Explicitly mention which featuring program/organization (**`SWoC27`**, **`woc-27`**, or **`Independent`**) you are contributing under, along with a brief approach.

See [CONTRIBUTING.md](./CONTRIBUTING.md) for local setup, bank/gateway extension guides, testing rules, and PR requirements.

### Roadmap
- **Bank Parsers:** IndusInd Bank, Yes Bank, and international statement formats *(HDFC, ICICI, SBI, Axis, Kotak, PNB, BOB, Federal, and Canara are already supported)*.
- **Gateway Adapters:** Shared `GatewayAdapter` interface with connectors for Stripe, Cashfree, PayU, and Pine Labs.
- **ERP Exports:** Zoho Books and QuickBooks *(Tally Prime XML and styled `.xlsx` workbooks are already built in)*.
- **Auth & Security:** Role-based access control (CA / Auditor / Admin), actor attribution, and API rate limiting.
- **Frontend UX:** Keyboard shortcuts (`A`/`D`/`J`/`K`) and a dark/light theme toggle.

---

## Project Structure & Docs

```
ReconGrid-AI/
├── .github/              # CI workflows, issue/PR templates, branch rules
├── backend/              # FastAPI app (api, core, models, repositories, schemas, services, utils, worker, tests)
├── frontend/             # Next.js 14 dashboard (src, tests, e2e)
├── docs/                 # Deep-dive docs (AUDIT_CHAIN, CODE-STANDARDS, RAZORPAY-INTEGRATION, REPO_MAP, etc.)
├── sample_data/          # Synthetic bank statement fixtures (HDFC, ICICI, SBI)
└── docker-compose.yml    # PostgreSQL 15, Redis 7, Backend, Worker & Frontend
```

| Document | Audience | What It Covers |
|---|---|---|
| [PROJECT-OVERVIEW.md](./PROJECT-OVERVIEW.md) | Everyone / CAs | Problem statement, financial rules, edge cases, benchmarks |
| [ARCHITECTURE.md](./ARCHITECTURE.md) | Engineers | Component design, data flows, security boundaries |
| [SYSTEM-DESIGN.md](./SYSTEM-DESIGN.md) | Backend / DevOps | Queue architecture, rate limits, failure modes |
| [CONTRIBUTING.md](./CONTRIBUTING.md) | Contributors | Program assignment rules, local setup, testing, PR checklist |
| [backend/README.md](./backend/README.md) | Backend Engineers | API modules, Alembic migrations, outbox worker, test suites |
| [docs/RAZORPAY-INTEGRATION.md](./docs/RAZORPAY-INTEGRATION.md) | Integrators | Razorpay sync, webhook HMAC verification, cursor pagination |

---

## License

Licensed under the [MIT License](./LICENSE). Copyright (c) 2026 Akshay Haldar.
