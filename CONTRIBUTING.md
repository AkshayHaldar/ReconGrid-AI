# Contributing to ReconGrid AI

Thank you for your interest in contributing! This guide covers everything you need to get the project running locally and submit a quality pull request.

---

## Table of Contents

1. [Open-Source Programs & Issue Assignment (`SWoC27` & `woc-27`)](#open-source-programs--issue-assignment-swoc27--woc-27)
2. [Prerequisites](#prerequisites)
3. [Local Development Setup](#local-development-setup)
4. [Running the Test Suite](#running-the-test-suite)
5. [Linting and Type Checking](#linting-and-type-checking)
6. [Branch and Commit Conventions](#branch-and-commit-conventions)
7. [Pull Request Requirements](#pull-request-requirements)
8. [Extension Points](#extension-points)
   - [Adding Support for a New Bank (CSV / PDF)](#adding-support-for-a-new-bank-csv--pdf)
   - [Adding a New Payment Gateway Adapter](#adding-a-new-payment-gateway-adapter)
9. [Working with Fixtures](#working-with-fixtures)
10. [Database Migrations](#database-migrations)

---

## Open-Source Programs & Issue Assignment (`SWoC27` & `woc-27`)

ReconGrid AI is currently featured in **SWoC27** (Social Winter of Code 2027) and **woc-27** (Winter of Code 2027). Welcome to all participants!

To keep contributions fair and avoid duplicate work, **please follow these rules before writing any code**:

1. **Ask Before You Work (Mandatory Assignment):**
   - **Always comment on the issue and wait for a maintainer to assign it to you** before starting work or opening a pull request.
   - Pull requests submitted for unassigned issues—or by someone other than the assigned contributor—may be closed without review.
2. **State Your Featuring Program / Organization:**
   - When commenting to request an issue, **explicitly mention which program/organization you are contributing through** (for example, **`SWoC27`** or **`woc-27`**, or **`Independent`** if you are not part of either program).
   - This helps maintainers apply the right program labels (`SWoC27` / `woc-27`) and difficulty tags so your contributions are tracked properly.
3. **Share a Brief Approach:**
   - Include a short 2–3 line summary of how you plan to solve the issue when asking for assignment.
   - If you are stuck or unable to continue after being assigned, leave a comment so the issue can be unassigned for another contributor.

> **Example assignment request:**
> *"Hi! I'd like to work on this issue under **SWoC27** (or **woc-27**). Here is my brief approach: [1–2 sentences]. Could you please assign it to me?"*

---

## Prerequisites

| Tool | Required version |
|------|-----------------|
| Python | 3.11+ |
| Node.js | 20+ |
| Docker & Docker Compose | any recent release |
| PostgreSQL | 15+ (or use Docker) |

---

## Local Development Setup

### 1. Clone the repository

```bash
git clone https://github.com/AkshayHaldar/ReconGrid-AI.git
cd ReconGrid-AI
```

### 2. Start backing services with Docker Compose

```bash
docker-compose up -d
```

This starts PostgreSQL and any other required services defined in `docker-compose.yml`.

### 3. Set up the backend

Navigate to `backend/` and create your virtual environment:

```bash
cd backend
python -m venv .venv
```

**Activate your virtual environment:**
* **Windows (PowerShell):**
  ```powershell
  .venv\Scripts\Activate.ps1
  ```
* **macOS / Linux:**
  ```bash
  source .venv/bin/activate
  ```

**Install dependencies in editable development mode:**
```bash
pip install -e ".[dev]"
```

Copy the environment template and initialize the database:

```bash
# Windows: copy ..\.env.example .env (or copy .env.example .env)
# macOS/Linux: cp ../.env.example .env
cp ../.env.example .env

# Run database migrations to initialize SQLite
alembic upgrade head
```

### 4. Set up the frontend

In a separate terminal:

```bash
cd ../frontend
npm install
```

### 5. Start the development servers

**Backend** (from `backend/` with `.venv` active):
```bash
uvicorn app.main:app --reload --port 8000
```
Interactive OpenAPI documentation will be live at [http://localhost:8000/docs](http://localhost:8000/docs).

**Frontend** (from `frontend/`):
```bash
npm run dev
```
Open [http://localhost:3000](http://localhost:3000) to view the reconciliation dashboard.

---

## Running the Test Suite

### Backend

Run a fast sanity check (under 1 second):
```bash
cd backend
pytest tests/unit/test_diagnostics.py -v
```

Run all tests:
```bash
pytest -v
```

With coverage:

```bash
pytest --cov=app --cov-report=term-missing
```

### Frontend

```bash
cd frontend
npm test        # runs frontend unit tests
npm run build   # verifies production build compiles without error
```

### End-to-end (Playwright)

The suite in `frontend/e2e/` starts a real FastAPI backend and a production Next.js build, then drives the dashboard in Chromium: CSV upload, conflict resolution, approve and Undo, the Audit Assistant citation jump, and the CSV, Excel and Tally exports.

**One-time setup** (needs Node.js 20+; the backend dependencies must already be installed, see [Local Development Setup](#local-development-setup)):

```bash
cd frontend
npm install
npx playwright install chromium      # on a fresh Linux machine: npx playwright install --with-deps chromium
```

**Run it:**

```bash
cd frontend
npm run test:e2e
```

You do not need to start any server yourself. Playwright starts the backend on port 8100 (after `alembic upgrade head`) and the frontend on port 3100, and stops both when the run ends.

| Variable | Default | Use |
|----------|---------|-----|
| `E2E_PYTHON` | `backend/.venv` if present, else `python` | Python that has the backend dependencies |
| `E2E_DATABASE_URL` | SQLite file in `frontend/e2e/.data/` | Run against PostgreSQL, as CI does |
| `E2E_API_PORT` / `E2E_WEB_PORT` | `8100` / `3100` | Change if a port is taken |

- The tests **delete data** (the `default` batch and all test-mode settlements). If you set `E2E_DATABASE_URL`, point it at a throwaway database. `DATABASE_URL` and `backend/.env` are ignored.
- No gateway or LLM keys are passed to the backend, and a test fails if the page requests anything outside `127.0.0.1`.
- The run rebuilds `frontend/.next` with the test backend address. Run `npm run build` again before using `npm start`.
- To debug a failure, open the report with `npx playwright show-report`; it holds the trace and a screenshot. In CI, download the `playwright-report` artifact from the failed run.

Tests share one database, so they run one at a time. Each test resets the data and seeds the CSV files in `frontend/e2e/fixtures/`. If you change those files, update the expected totals in the specs.

---

## Linting and Type Checking

### Backend

```bash
cd backend
ruff check .          # linting
ruff format --check . # formatting check
mypy .                # static type checking
```

To auto-fix linting and formatting issues:

```bash
ruff check . --fix
ruff format .
```

### Frontend

```bash
cd frontend
npx tsc --noEmit      # TypeScript type check
npm run lint          # Next.js ESLint
npm run build         # production build check
```

---

## Branch and Commit Conventions

### Branch naming

| Type | Pattern | Example |
|------|---------|---------|
| Feature | `feat/<short-description>` | `feat/add-icici-parser` |
| Bug fix | `fix/<short-description>` | `fix/razorpay-fee-rounding` |
| Documentation | `docs/<short-description>` | `docs/update-readme` |
| Refactoring | `refactor/<short-description>` | `refactor/matching-engine` |

### Commit messages

Use [Conventional Commits](https://www.conventionalcommits.org/):

```
<type>(<scope>): <short description>

[optional body]

Closes #<issue-number>
```

Common types: `feat`, `fix`, `docs`, `refactor`, `test`, `chore`.

---

## Pull Request Requirements

Before opening a PR:

- [ ] You asked to work on the issue first (stating your program: `SWoC27`, `woc-27`, or `Independent`) and were officially assigned by a maintainer.
- [ ] All existing tests pass (`pytest` for backend, `npm test` and `npm run build` for frontend).
- [ ] New code is covered by tests where applicable.
- [ ] Linting passes (`ruff check .` / `npm run lint`).
- [ ] Type checks pass (`mypy .` / `npx tsc --noEmit`).
- [ ] The PR description explains **what** changed and **why**.
- [ ] The PR references the related issue (e.g. `Closes #42`).

---

## Extension Points

### Adding Support for a New Bank (CSV / PDF)

Bank-specific statement parsing logic lives in `backend/app/utils/csv_parser.py` and `backend/app/utils/pdf_parser.py`, coordinated by `backend/app/services/ingestion.py`.

To add support for a new bank (e.g., IndusInd Bank, Yes Bank, or international banks):

1. **Add bank dialect & column mappings:**
   - In `backend/app/utils/csv_parser.py`, add column headers and preamble-skipping rules for your bank.
   - Ensure transaction direction (`CREDIT` vs `DEBIT`), date format parsing, and UTR extraction regex handle the bank's narration format.
2. **Add sample statement fixtures:**
   - Place a small, anonymized statement in `sample_data/` (e.g., `sample_data/indusind_sample.csv`).
   - Ensure all amounts, names, and account numbers are synthetic.
3. **Write tests:**
   - Add unit tests in `backend/tests/unit/test_csv_parser.py` or integration tests in `backend/tests/integration/test_messy_fixtures_e2e.py` verifying clean extraction of `BankTransaction` records.

---

### Adding a New Payment Gateway Adapter

Payment gateway API interactions are encapsulated in `backend/app/services/razorpay_client.py`.

To add an adapter for another gateway (e.g., Cashfree, Stripe, PayU):

1. **Implement Gateway Client:**
   - Create a client class following the async `httpx` + `tenacity` retry pattern in `backend/app/services/`.
   - Ensure the client retrieves gross amounts, MDR fees, GST, TDS, refunds, and UTRs.
   - Convert all monetary units to Python `Decimal(18, 2)` rupees (converting gateway integer paise/cents if needed).
2. **Webhook Verification:**
   - Implement HMAC signature validation in `backend/app/api/v1/webhooks.py` (or a dedicated route) to reject unauthenticated payloads with HTTP 400 Bad Request.
3. **Write tests:**
   - Test mocked gateway pagination, retry backoff, and signature verification in `backend/tests/unit/`.

---

## Working with Fixtures

Test fixtures (sample bank statements and settlement reports) are stored in `sample_data/`. When adding new fixtures:

- Use **anonymised or synthetic data only** — never real customer data.
- Name files descriptively: `<bank>_<scenario>.<ext>` (e.g. `hdfc_partial_match.csv`).
- Keep file sizes small; a few rows are sufficient to cover the parsing scenario.
- Document the scenario the fixture represents in a comment at the top of the file or in a companion `README` in the same directory.

---

## Database Migrations

The project uses SQLAlchemy with Alembic for schema migrations.

To create a new migration after changing a model:

```bash
cd backend
alembic revision --autogenerate -m "describe the change"
```

To apply pending migrations:

```bash
alembic upgrade head
```

CI fails when the models and the migrations disagree. To run the same check locally against an empty PostgreSQL database:

```bash
docker compose exec postgres createdb -U recongrid recongrid_alembic   # once, with the compose database running
export DATABASE_URL=postgresql+asyncpg://recongrid:recongrid@localhost:5432/recongrid_alembic
alembic upgrade head
alembic check
```

`alembic upgrade head` also fails if two branches added a migration with the same parent; renumber yours so there is one head.

To roll back one step:

```bash
alembic downgrade -1
```

Always review the auto-generated migration file before committing to ensure it accurately reflects the intended schema change.
