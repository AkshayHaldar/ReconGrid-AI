# Bank accounts and consolidated scope

ReconGrid stores bank account metadata in `bank_accounts` and associates imported
transactions through `bank_transactions.bank_account_id`. Migration `0005` seeds a
safe default account and backfills existing transactions, so existing ledgers remain
conserved and monetary values remain Decimal/Numeric values.

`GET /api/v1/accounts` lists active accounts and `POST /api/v1/accounts` creates a
custom account. Statement uploads may pass `bank_account_id` as a multipart field.

The reserved read-only reconciliation scope `batch_id=all` aggregates active rows
across batches for status, records, scorecards, waterfall/tax views, and CSV/XLSX/
Tally exports. Individual batch IDs remain isolated for actions, locks, and audit
verification. SHA-256 chains are always constructed and verified within one concrete
batch; a consolidated view must not be treated as one chain.

Before matching, settlement ingestion excludes active settlement claims made by other
batches. This prevents a payout from being claimed twice when accounts or periods are
consolidated. Human decisions and superseded rows retain their existing semantics.
