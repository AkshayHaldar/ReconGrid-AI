# Technical Architecture Map: Razorpay ReconGrid AI

## 1. Stack Overview

### Frontend
- **Framework**: Next.js 14.2.3 (App Router, React 18.3.1)
- **Language**: TypeScript 5.4.5 (Strict Mode)
- **Styling**: Tailwind CSS 3.4.3, custom utility classes (`.font-tabular`, `.financial-surface`, `.citation-highlight`)
- **Icons**: Lucide React 0.363.0
- **Build/Runtime**: Node.js 18+, Next.js standalone server

### Backend (Reference Only - Fixed Production Contracts)
- **Framework**: FastAPI (Python 3.11 / Uvicorn async worker)
- **ORM / Database**: SQLAlchemy 2.0 Async, PostgreSQL (production) / SQLite (development)
- **Reconciliation Engine**: 100% Deterministic Python Decimal arithmetic (zero float, zero LLM in matching pipeline)
- **Diagnostic Engine**: Exact rules for 2% MDR fee + 18% GST, 1% Section 194-O TDS, batched payouts (subset-sum), refunds, FX deltas, and reversals
- **AI Explanations**: LLaMA 3.3 70B (via NVIDIA NIM) behind strict regex-based numeric token guardrail (`backend/app/services/guardrail.py`)

---

## 2. Frontend Directory Structure

```
frontend/
├── package.json
├── tsconfig.json
├── tailwind.config.ts
├── postcss.config.mjs
├── public/
└── src/
    ├── app/
    │   ├── globals.css          # Tabular numbers, custom scrollbars, keyframe animations
    │   ├── layout.tsx           # Root HTML wrapper with dark theme & typography
    │   └── page.tsx             # Monolithic Dashboard view & central state orchestrator
    ├── components/
    │   ├── ConflictDrawer.tsx   # Multi-candidate conflict resolution modal
    │   ├── DemoSyncModal.tsx    # Synthetic test data seeder & Razorpay REST API sync trigger
    │   ├── ExceptionDrawer.tsx  # Forensic audit inspector (raw Bank CSV & Razorpay JSON)
    │   ├── FilterBar.tsx        # Tab filters, search, diagnostic dropdown, batch approval
    │   ├── Header.tsx           # Top navigation bar, bank account selector, global actions
    │   ├── ReconciliationTable.tsx # Ledger data grid with status badges & CA action buttons
    │   ├── SettlementQaPanel.tsx   # Slide-out AI settlement Q&A assistant with session memory
    │   ├── StatusBadge.tsx      # Match status badge with hover tooltip diagnostic
    │   ├── SummaryCards.tsx     # 4-column KPI cards and Trial Balance control strip
    │   └── UploadModal.tsx      # Statement upload dialog (PDF/CSV) with password guide
    └── lib/
        ├── api.ts               # Typed client interfacing with backend REST API
        ├── formatters.ts        # Currency (₹ INR), date, time, and accounting fee formatters
        └── types.ts             # Domain TypeScript definitions
```

---

## 3. State Management & Component Tree

### Current State Hierarchy

```mermaid
graph TD
    DashboardPage["DashboardPage (page.tsx)"] --> Header["Header.tsx"]
    DashboardPage --> SummaryCards["SummaryCards.tsx"]
    DashboardPage --> FilterBar["FilterBar.tsx"]
    DashboardPage --> ReconciliationTable["ReconciliationTable.tsx"]
    ReconciliationTable --> StatusBadge["StatusBadge.tsx"]
    
    DashboardPage --> UploadModal["UploadModal.tsx (Controlled Dialog)"]
    DashboardPage --> DemoSyncModal["DemoSyncModal.tsx (Controlled Dialog)"]
    DashboardPage --> ConflictDrawer["ConflictDrawer.tsx (Controlled Dialog)"]
    DashboardPage --> ExceptionDrawer["ExceptionDrawer.tsx (Controlled Dialog)"]
    DashboardPage --> SettlementQaPanel["SettlementQaPanel.tsx (Controlled Slide-out)"]
```

### State Variables in `page.tsx`
- **Core Domain State**:
  - `status: ReconciliationStatus | null`: Aggregated batch KPIs (total records, match rate, amounts, counts).
  - `records: ReconciliationRecordItem[]`: Filtered list of reconciliation ledger records.
  - `loading: boolean`: Table and page-level loading spinner indicator.
- **Filter & Search State**:
  - `activeTab: string` (`ALL` | `MATCHED` | `SUGGESTED` | `CONFLICT` | `EXCEPTION`): Primary status filter.
  - `selectedDiagnostic: string` (`ALL` | `FEE_DEDUCTION` | `TDS_194O_DEDUCTION` | etc.): Secondary diagnostic filter.
  - `searchQuery: string`: Text search string for UTR, settlement ID, order ID, and bank narrative.
  - `selectedBank: string` (`ALL` | `HDFC` | `ICICI` | `SBI` | `AXIS`): Mock bank account filter.
- **Interactive UI State**:
  - `isUploadOpen: boolean`: Toggle for bank statement upload dialog.
  - `isSyncOpen: boolean`: Toggle for Razorpay sync & synthetic seeder dialog.
  - `isQaOpen: boolean`: Toggle for Settlement Q&A side panel.
  - `conflictTarget: ReconciliationRecordItem | null`: Active record opened in Conflict resolution drawer.
  - `exceptionTarget: ReconciliationRecordItem | null`: Active record opened in Forensic Exception drawer.
  - `highlightedRecordId: string | null`: Target record highlighted when jumped from Q&A citation.
  - `batchApproveLoading: boolean`: Loading state during bulk approval of suggestions.

---

## 4. API Contracts & Backend Integration

All frontend API calls are routed to `http://localhost:8000/api/v1` via `frontend/src/lib/api.ts`:

| Method | Endpoint | Description | Payload / Query Params | Response Type |
|---|---|---|---|---|
| `GET` | `/reconciliation/{batch_id}/status` | Aggregated reconciliation stats | Path: `batch_id` | `ApiResponse[ReconciliationStatusResponse]` |
| `GET` | `/reconciliation/{batch_id}/scorecard` | Tiered audit metrics and exception list | Path: `batch_id` | `ApiResponse[ScorecardResponse]` |
| `GET` | `/reconciliation/{batch_id}/waterfall` | Full-batch fee, GST, TDS and refund waterfall against net bank inflow | Path: `batch_id` | `ApiResponse[FeeWaterfallResponse]` |
| `GET` | `/reconciliation/{batch_id}/records` | Filtered, paginated ledger records | Path: `batch_id`; query: `status`, `q`, `page`, `page_size`, `cursor`, `limit`, `diagnostic`, `sort`, `direction`, `anchor_id`, `settlement_id`, `from_date`, `to_date`, `waterfall_stage` | `ApiResponse[ReconciliationRecordListResponse]` |
| `POST` | `/reconciliation/records/{record_id}/approve` | Approve a suggested match | Body: `ActionRequest` (optional note) | `ApiResponse[ReconciliationRecordItem]` |
| `POST` | `/reconciliation/records/{record_id}/deny` | Move suggestion to exception | Body: `ActionRequest` (optional note) | `ApiResponse[ReconciliationRecordItem]` |
| `POST` | `/reconciliation/records/{record_id}/revert` | Revert human approval or denial | Body: `ActionRequest` (optional note) | `ApiResponse[ReconciliationRecordItem]` |
| `POST` | `/reconciliation/records/{record_id}/resolve-conflict` | Resolve or dismiss a multi-candidate conflict | Body: `ConflictResolveRequest` (`chosen_settlement_id`, optional `note`) | `ApiResponse[ReconciliationRecordItem]` |
| `POST` | `/reconciliation/{batch_id}/batch-approve` | Approve high-confidence suggestions | Body: `BatchApproveRequest` (`min_confidence`) | `ApiResponse[BatchApproveResponse]` |
| `GET` | `/reconciliation/{batch_id}/lock` | Read the sign-off record for a locked batch or its live pre-flight checklist | Path: `batch_id` | `ApiResponse[BatchLockStatus]` |
| `POST` | `/reconciliation/{batch_id}/lock` | Lock and sign off the batch; pre-flight failures return `422`, already locked batches return `409`, and locked batches return `423` on approve, deny, revert, resolve-conflict, batch-approve, and uploads | Body: `LockBatchRequest` (`locked_by`, optional `lock_note`) | `ApiResponse[BatchLockStatus]` |
| `GET` | `/reconciliation/{batch_id}/export` | Download complete audit ledger | Path: `batch_id` | CSV file |
| `GET` | `/reconciliation/{batch_id}/export-xlsx` | Download styled workbook | Path: `batch_id` | XLSX file |
| `GET` | `/reconciliation/{batch_id}/export-tally-xml` | Download Tally journal vouchers | Path: `batch_id`; query: `bank_ledger`, `charges_ledger`, `gst_ledger`, `clearing_ledger` | XML file |
| `GET` | `/reconciliation/{batch_id}/export-zoho` | Download Zoho Books Manual Journal CSV | Path: `batch_id`; query: `bank_ledger`, `charges_ledger`, `gst_ledger`, `clearing_ledger` | CSV file with `X-Skipped-Vouchers` header |
| `GET` | `/reconciliation/{batch_id}/tax-schedule` | Batch TDS and GST schedule | Path: `batch_id`; query: `intra_state` | `ApiResponse` containing tax schedule |
| `GET` | `/reconciliation/{batch_id}/tax-schedule/export` | Download tax schedule with attestation | Path: `batch_id`; query: `intra_state` | CSV file |
| `GET` | `/reconciliation/{batch_id}/scorecard/export` | Download formal audit scorecard | Path: `batch_id` | Plaintext report |
| `GET` | `/reconciliation/{batch_id}/verify-audit-chain` | Verify batch audit chain | Path: `batch_id` | `ApiResponse` containing verification result |
| `GET` | `/reconciliation/{batch_id}/audit-certificate` | Download JSON audit certificate | Path: `batch_id` | JSON file |
| `POST` | `/bank/upload` | Upload and ingest bank statement | Form: `file`, `batch_id`, optional `password`, optional `column_mappings` | `ApiResponse[BankUploadResponse]` |
| `GET` | `/bank/password-hints` | Return bank PDF password guidance | None | `ApiResponse[list[dict]]` |
| `GET` | `/bank/transactions` | List bank transaction rows for a batch | Query: `batch_id` (defaults to `default`) | `ApiResponse[list[BankTransactionResponse]]` |
| `POST` | `/razorpay/sync` | Fetch gateway settlements and reconcile | JSON body: `count`; query: `batch_id` (defaults to `default`) | `ApiResponse[RazorpaySyncResponse]` |
| `GET` | `/razorpay/settlements` | List all stored settlements | None | `ApiResponse[list[RazorpaySettlementResponse]]` |
| `POST` | `/webhooks/razorpay` | Receive signed Razorpay webhook | Razorpay event JSON; `X-Razorpay-Signature` header | `ApiResponse[WebhookAckResponse]` |
| `GET` | `/webhooks/recent` | List recent deliveries | Query limit | `ApiResponse[list[WebhookEventItem]]` |
| `GET` | `/webhooks/health` | Report gateway delivery health | None | `ApiResponse[WebhookHealth]` |
| `POST` | `/qa/ask` | Ask the settlement Q&A agent | `QaAskRequest` | `ApiResponse[QaAskResponse]` |
| `GET` | `/qa/history` | List prior Q&A interactions | Query limit | `ApiResponse[list[QaHistoryItem]]` |
| `POST` | `/demo/seed` | Seed synthetic demo transactions (demo mode required) | Query `count`, `batch_id` | `ApiResponse[dict]` |
| `POST` | `/demo/reset` | Clear demo transactions (demo mode required) | Query `batch_id` | `ApiResponse[dict]` |
| `GET` | `/demo/sample-statement` | Download sample bank statement | `bank: HDFC \| ICICI \| SBI` | CSV File Download |

---

## 5. Data Flow & Event Lifecycle

```mermaid
sequenceDiagram
    autonumber
    actor CA as Chartered Accountant / Operator
    participant UI as Next.js Dashboard
    participant API as FastAPI Backend (/api/v1)
    participant Engine as Deterministic Matching Engine
    participant DB as Postgres Ledger DB

    CA->>UI: Upload Bank CSV / PDF or Trigger Sync
    UI->>API: POST /bank/upload or POST /razorpay/sync
    API->>Engine: Parse rows, match against settlements
    Engine->>DB: Bulk append ReconciliationLogs (superseding prior)
    API-->>UI: Return match counts & status
    UI->>API: GET /reconciliation/{batch_id}/status & GET /reconciliation/{batch_id}/records
    API-->>UI: Return fresh records & metrics
    UI-->>CA: Render updated ledger, KPIs & Trial Balance
    
    opt Suggested Match Approval
        CA->>UI: Click Approve (single or batch)
        UI->>API: POST /reconciliation/records/{record_id}/approve or /reconciliation/{batch_id}/batch-approve
        API->>DB: Append successor row with MATCHED status (human_action='APPROVED'); preserve prior row
        API-->>UI: Updated record
        UI-->>CA: Reflect updated match rate %
    end

    opt Settlement Q&A Explanation
        CA->>UI: Ask: "Why was order #4521 deducted ₹47.20?"
        UI->>API: POST /qa/ask
        API->>DB: Retrieve deterministic audit log
        API->>API: LLM narrates record + Guardrail checks numeric tokens
        API-->>UI: Verified answer + source_record_id
        CA->>UI: Click "View source record"
        UI-->>CA: Smooth scroll & highlight table row (#record-id)
    end
```

---

## 6. Frontend Architectural Assessment

### Strengths
1. **Zero Math Drift**: All financial figures are string-formatted directly from backend Decimal representations, preventing IEEE-754 floating-point inaccuracies on the client.
2. **Tabular Numerals**: The CSS layer correctly enforces `font-variant-numeric: tabular-nums` (`.font-tabular`), ensuring financial figures align cleanly across vertical columns.
3. **Deep Domain Alignment**: The interface natively accommodates Indian banking terminology (UTR, IMPS/NEFT/RTGS, GST 18%, Section 194-O TDS, CR/DR conventions).

### Bottlenecks & Code Smells
1. **Single-File Monolithic Page**: `page.tsx` holds 11 distinct state variables, manages keyboard listeners, coordinates 5 separate modals/drawers, and performs imperative data fetching inside a single `useEffect`.
2. **Prop Drilling & Inconsistent Modal Patterns**: Conflict and Exception inspectors are called "Drawers" in filename but rendered as centered modal popups (`fixed inset-0 flex items-center justify-center`). Meanwhile, `SettlementQaPanel` is rendered as a right-hand slide-out drawer.
3. **No Optimistic UI Updates**: Approving or denying a suggestion triggers a full refetch (`fetchData()`), creating unnecessary network roundtrips and jarring table flickers.
4. **Missing Empty & Error Boundaries**: When API requests fail (e.g. backend offline), the page fails silently or shows an alert with no structured error recovery card or offline state.
5. **Absence of Dedicated Tab Views**: Period close, GST ITC reconciliation, and high-volume exception queues are cram-packed into a single table view without purpose-built workflows for month-end close.
