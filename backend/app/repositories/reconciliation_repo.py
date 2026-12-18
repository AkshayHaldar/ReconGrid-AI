"""Reconciliation repository layer for immutable logs and ledger queries."""

from collections.abc import AsyncIterator, Collection, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import BigInteger, Row, and_, cast, func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.bank_transaction import BankTransaction
from app.models.batch_run_metric import BatchRunMetric
from app.models.razorpay_settlement import RazorpaySettlement
from app.models.reconciliation_log import ReconciliationBatch, ReconciliationLog, audit_columns
from app.utils.ledger_cursor import decode_cursor, encode_cursor, query_scope
from app.utils.money import to_decimal

CHAIN_STREAM_CHUNK = 1000  # rows fetched per round trip when walking a whole batch


def _to_utc_naive(value: datetime) -> datetime:
    return value.astimezone(UTC).replace(tzinfo=None) if value.tzinfo is not None else value


class StaleDecisionError(Exception):
    """A parent decision changed before its replacement could be recorded."""


class ReconciliationRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def add_log(self, log_data: dict) -> ReconciliationLog:
        """Appends a new immutable decision log."""
        log = ReconciliationLog(**log_data)
        self.session.add(log)
        await self.session.flush()
        return log

    async def add_logs_bulk(self, logs_data: Sequence[dict]) -> list[ReconciliationLog]:
        """Bulk appends new immutable decision logs in a single flush."""
        if not logs_data:
            return []
        logs = [ReconciliationLog(**data) for data in logs_data]
        self.session.add_all(logs)
        await self.session.flush()
        return logs

    async def supersede_previous_logs(self, bank_tx_id: str) -> None:
        """Marks any existing un-superseded logs for this bank_tx_id as superseded."""
        stmt = (
            update(ReconciliationLog)
            .where(
                ReconciliationLog.bank_tx_id == bank_tx_id,
                ReconciliationLog.superseded == False,
            )
            .values(superseded=True)
        )
        await self.session.execute(stmt)
        await self.session.flush()

    async def supersede_batch_logs(self, bank_tx_ids: Sequence[str], *, batch_id: str) -> None:
        """Marks any existing un-superseded logs for multiple bank_tx_ids as superseded in a single query."""
        if not bank_tx_ids:
            return
        stmt = (
            update(ReconciliationLog)
            .where(
                ReconciliationLog.batch_id == batch_id,
                ReconciliationLog.bank_tx_id.in_(bank_tx_ids),
                ReconciliationLog.superseded == False,
            )
            .values(superseded=True)
        )
        await self.session.execute(stmt)
        await self.session.flush()

    async def get_batch(self, batch_id: str) -> ReconciliationBatch | None:
        """Period-close metadata for a batch, or None when it was never signed off."""
        result = await self.session.execute(select(ReconciliationBatch).where(ReconciliationBatch.batch_id == batch_id))
        return result.scalar_one_or_none()

    async def get_locked_batch(self, batch_id: str) -> ReconciliationBatch | None:
        """The batch row if (and only if) the batch is locked."""
        batch = await self.get_batch(batch_id)
        return batch if batch is not None and batch.is_locked else None

    async def get_batch_id_for_log(self, log_id: str) -> str | None:
        result = await self.session.execute(select(ReconciliationLog.batch_id).where(ReconciliationLog.id == log_id))
        return result.scalar_one_or_none()

    async def get_by_id(self, log_id: str) -> ReconciliationLog | None:
        stmt = (
            select(ReconciliationLog)
            .options(
                selectinload(ReconciliationLog.bank_transaction),
                selectinload(ReconciliationLog.rzp_settlement),
            )
            .where(ReconciliationLog.id == log_id)
            .execution_options(populate_existing=True)
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def lock_human_decisions(self, batch_id: str) -> None:
        if self.session.get_bind().dialect.name == "postgresql":
            await self.session.execute(
                text("SELECT pg_advisory_xact_lock(hashtext(:batch))"), {"batch": f"recon-audit:{batch_id}"}
            )

    async def append_decisions(
        self,
        transitions: Sequence[tuple[ReconciliationLog, dict[str, object]]],
    ) -> list[ReconciliationLog]:
        """Supersede parents, then append their successors in the same transaction."""
        replacements = {}
        for current, changes in sorted(transitions, key=lambda pair: pair[0].id):
            successor_id = str(uuid4())
            claimed = await self.session.scalar(
                update(ReconciliationLog)
                .where(
                    ReconciliationLog.id == current.id,
                    ReconciliationLog.superseded.is_(False),
                    ReconciliationLog.match_status == current.match_status,
                    ReconciliationLog.human_action == current.human_action,
                )
                .values(superseded=True, superseded_by_id=successor_id)
                .returning(ReconciliationLog.id)
            )
            if claimed is None:
                raise StaleDecisionError(current.id)
            replacements[current.id] = {
                "id": successor_id,
                "batch_id": current.batch_id,
                "bank_tx_id": current.bank_tx_id,
                "rzp_settlement_id": current.rzp_settlement_id,
                "match_status": current.match_status,
                "match_tier": current.match_tier,
                "confidence_score": current.confidence_score,
                "delta_amount": current.delta_amount,
                "diagnostic_type": current.diagnostic_type,
                "diagnostic_note": current.diagnostic_note,
                "human_action": current.human_action,
                **changes,
            }
        return await self.add_logs_bulk([replacements[current.id] for current, _ in transitions])

    async def has_other_settlement_claim(
        self, current: ReconciliationLog, settlement_id: str, *, include_suggestions: bool
    ) -> bool:
        statuses = ("MATCHED", "SUGGESTED") if include_suggestions else ("MATCHED",)
        return (
            await self.session.scalar(
                select(ReconciliationLog.id)
                .where(
                    ReconciliationLog.batch_id == current.batch_id,
                    ReconciliationLog.rzp_settlement_id == settlement_id,
                    ReconciliationLog.superseded.is_(False),
                    ReconciliationLog.match_status.in_(statuses),
                    ReconciliationLog.id != current.id,
                )
                .limit(1)
            )
            is not None
        )

    async def batch_approve_suggestions(self, batch_id: str, min_confidence: float) -> int:
        """Append approvals for suggestions with no competing settlement claim."""
        await self.lock_human_decisions(batch_id)
        suffix = f" [Batch Approved >= {min_confidence * 100:g}% by CA]"
        competing = (
            select(ReconciliationLog.rzp_settlement_id)
            .where(
                ReconciliationLog.batch_id == batch_id,
                ReconciliationLog.superseded.is_(False),
                ReconciliationLog.match_status.in_(("MATCHED", "SUGGESTED")),
                ReconciliationLog.rzp_settlement_id.is_not(None),
            )
            .group_by(ReconciliationLog.rzp_settlement_id)
            .having(func.count() > 1)
        )
        stmt = select(ReconciliationLog).where(
            ReconciliationLog.batch_id == batch_id,
            ReconciliationLog.match_status == "SUGGESTED",
            ReconciliationLog.confidence_score >= min_confidence,
            ReconciliationLog.superseded.is_(False),
            or_(ReconciliationLog.rzp_settlement_id.is_(None), ReconciliationLog.rzp_settlement_id.not_in(competing)),
        )
        candidates = (await self.session.scalars(stmt)).all()
        decisions = await self.append_decisions(
            [
                (
                    row,
                    {
                        "match_status": "MATCHED",
                        "human_action": "APPROVED",
                        "diagnostic_note": row.diagnostic_note + suffix,
                    },
                )
                for row in candidates
            ]
        )
        return len(decisions)

    async def stream_chain_rows(self, batch_id: str) -> AsyncIterator[Row[Any]]:
        """Audit columns of every log of the batch (superseded ones included) in chain order, read in chunks.

        Reads plain rows straight from the database instead of ORM objects, so a large batch is never held
        in memory at once and the session's identity map cannot hide an out-of-band edit.
        """
        stmt = (
            select(*audit_columns())
            .where(ReconciliationLog.batch_id == batch_id)
            .order_by(ReconciliationLog.created_at, ReconciliationLog.id)
            .execution_options(yield_per=CHAIN_STREAM_CHUNK)
        )
        result = await self.session.stream(stmt)
        try:
            async for row in result:
                yield row
        finally:
            await result.close()

    async def lock_batch_before_upload(self, batch_id: str) -> None:
        if self.session.get_bind().dialect.name == "postgresql":
            # Use the audit chain's transaction lock before taking the claim snapshot.
            await self.session.execute(
                text("SELECT pg_advisory_xact_lock(hashtext(:b))"), {"b": f"recon-audit:{batch_id}"}
            )

    async def get_active_claims(self, batch_id: str) -> Sequence[ReconciliationLog]:
        stmt = select(ReconciliationLog).where(
            ReconciliationLog.batch_id == batch_id,
            ReconciliationLog.superseded == False,
            ReconciliationLog.rzp_settlement_id.is_not(None),
            ReconciliationLog.match_status.in_(("MATCHED", "SUGGESTED", "CONFLICT")),
        )
        return (await self.session.execute(stmt)).scalars().all()

    async def get_undecided_rows_on(self, batch_id: str, settlement_db_ids: set[str]) -> set[str]:
        """Bank rows currently on these settlements, exceptions included, that no person has acted on."""
        stmt = select(ReconciliationLog.bank_tx_id).where(
            ReconciliationLog.batch_id == batch_id,
            ReconciliationLog.superseded.is_(False),
            ReconciliationLog.human_action.is_(None),
            ReconciliationLog.rzp_settlement_id.in_(settlement_db_ids),
        )
        return set((await self.session.scalars(stmt)).all())

    async def get_active_status_map(self, batch_id: str) -> dict[str, str]:
        """Lightweight query returning bank_tx_id -> match_status without loading full ORM entity graphs."""
        stmt = select(ReconciliationLog.bank_tx_id, ReconciliationLog.match_status).where(
            ReconciliationLog.batch_id == batch_id,
            ReconciliationLog.superseded == False,
        )
        result = await self.session.execute(stmt)
        return {row[0]: row[1] for row in result.all()}

    async def get_competing_conflict_logs(
        self,
        batch_id: str,
        settlement_db_id: str,
        exclude_log_id: str | None = None,
    ) -> Sequence[ReconciliationLog]:
        """Finds all active conflict logs in the batch that were competing for the same settlement."""
        stmt = (
            select(ReconciliationLog)
            .options(
                selectinload(ReconciliationLog.bank_transaction),
                selectinload(ReconciliationLog.rzp_settlement),
            )
            .where(
                ReconciliationLog.batch_id == batch_id,
                ReconciliationLog.rzp_settlement_id == settlement_db_id,
                ReconciliationLog.match_status == "CONFLICT",
                ReconciliationLog.superseded == False,
            )
        )
        if exclude_log_id:
            stmt = stmt.where(ReconciliationLog.id != exclude_log_id)
        result = await self.session.execute(stmt)
        return result.scalars().all()

    async def get_active_logs(
        self,
        batch_id: str = "default",
        status_filter: str | None = None,
        search: str | None = None,
        page: int = 1,
        page_size: int = 100,
        from_date: str | None = None,
        to_date: str | None = None,
        settlement_ids: Collection[str] | None = None,
    ) -> tuple[Sequence[ReconciliationLog], int]:
        """Queries active (non-superseded) logs with filters, search, and pagination."""
        base_query = self._filtered_logs(
            batch_id, status_filter, search, from_date=from_date, to_date=to_date, settlement_ids=settlement_ids
        )

        # Count query
        count_stmt = select(func.count()).select_from(base_query.subquery())
        total_count = (await self.session.execute(count_stmt)).scalar_one() or 0

        # Ordered pagination
        query = (
            base_query.order_by(BankTransaction.date.desc(), ReconciliationLog.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        result = await self.session.execute(query)
        return result.scalars().all(), total_count

    async def get_active_logs_cursor(
        self,
        batch_id: str = "default",
        page_size: int = 1000,
        cursor: tuple[datetime, str] | None = None,
    ) -> tuple[Sequence[ReconciliationLog], tuple[datetime, str] | None]:
        """Keyset-paginates active logs without OFFSET or repeated COUNT(*) queries."""
        if page_size < 1:
            raise ValueError("page_size must be positive")
        base_query = self._filtered_logs(batch_id, status_filter=None, search=None)
        if cursor is not None:
            last_date, last_id = cursor
            base_query = base_query.where(
                or_(
                    BankTransaction.date < last_date,
                    and_(BankTransaction.date == last_date, ReconciliationLog.id < last_id),
                )
            )
        query = base_query.order_by(BankTransaction.date.desc(), ReconciliationLog.id.desc()).limit(page_size + 1)
        result = await self.session.execute(query)
        rows = list(result.scalars().all())
        if len(rows) > page_size:
            page_rows = rows[:page_size]
            tail = page_rows[-1]
            return page_rows, (tail.bank_transaction.date, tail.id)
        return rows, None

    def _filtered_logs(
        self,
        batch_id,
        status_filter,
        search,
        diagnostic="ALL",
        settlement_id="",
        from_date=None,
        to_date=None,
        settlement_ids: Collection[str] | None = None,
    ):
        base_query = (
            select(ReconciliationLog)
            .join(ReconciliationLog.bank_transaction)
            .outerjoin(ReconciliationLog.rzp_settlement)
            .options(
                selectinload(ReconciliationLog.bank_transaction),
                selectinload(ReconciliationLog.rzp_settlement),
            )
            .where(
                ReconciliationLog.batch_id == batch_id,
                ReconciliationLog.superseded == False,
            )
        )

        if status_filter and status_filter.upper() != "ALL":
            base_query = base_query.where(ReconciliationLog.match_status == status_filter.upper())

        if search and search.strip():
            s = f"%{search.strip()}%"
            base_query = base_query.where(
                (BankTransaction.description.ilike(s))
                | (BankTransaction.utr.ilike(s))
                | (RazorpaySettlement.settlement_id.ilike(s))
                | (RazorpaySettlement.utr.ilike(s))
                | (ReconciliationLog.diagnostic_note.ilike(s))
            )

        if diagnostic and diagnostic != "ALL":
            base_query = base_query.where(ReconciliationLog.diagnostic_type == diagnostic)
        if settlement_id:
            base_query = base_query.where(ReconciliationLog.rzp_settlement_id == settlement_id)
        if settlement_ids is not None:
            # Rows linked to any of these settlements (a waterfall card); an empty set matches nothing.
            base_query = base_query.where(ReconciliationLog.rzp_settlement_id.in_(sorted(settlement_ids)))
        if from_date and from_date.strip():
            try:
                ist = ZoneInfo("Asia/Kolkata")
                start_dt = datetime.strptime(from_date.strip(), "%Y-%m-%d").replace(tzinfo=ist).astimezone(UTC)
                base_query = base_query.where(BankTransaction.date >= start_dt)
            except (ValueError, TypeError):
                pass
        if to_date and to_date.strip():
            try:
                ist = ZoneInfo("Asia/Kolkata")
                end_dt = (
                    datetime.strptime(to_date.strip(), "%Y-%m-%d")
                    .replace(hour=23, minute=59, second=59, microsecond=999999, tzinfo=ist)
                    .astimezone(UTC)
                )
                base_query = base_query.where(BankTransaction.date <= end_dt)
            except (ValueError, TypeError):
                pass
        return base_query

    async def get_log_window(
        self,
        batch_id,
        status_filter="ALL",
        search="",
        diagnostic="ALL",
        sort="date",
        direction="desc",
        limit=100,
        cursor=None,
        anchor_id=None,
        settlement_id="",
        from_date=None,
        to_date=None,
        waterfall_stage="",
        stage_settlement_ids: Collection[str] | None = None,
    ):
        columns = {
            "date": BankTransaction.date,
            "bank_amount": BankTransaction.amount,
            "rzp_amount": RazorpaySettlement.amount,
            "delta_amount": ReconciliationLog.delta_amount,
            "bank_utr": func.lower(BankTransaction.utr),
        }
        if sort not in columns or direction not in ("asc", "desc") or not 1 <= limit <= 200:
            raise ValueError("Invalid pagination sort, direction or limit")
        if cursor and anchor_id:
            raise ValueError("Use either cursor or anchor_id, not both")
        base = self._filtered_logs(
            batch_id, status_filter, search, diagnostic, settlement_id, from_date, to_date, stage_settlement_ids
        )
        scope = query_scope(
            batch_id,
            status_filter.upper(),
            search.strip(),
            diagnostic,
            sort,
            direction,
            settlement_id,
            from_date or "",
            to_date or "",
            waterfall_stage,
        )
        column = columns[sort]
        position = decode_cursor(cursor, scope, sort) if cursor else None
        if anchor_id:
            anchor = (await self.session.execute(base.where(ReconciliationLog.id == anchor_id))).scalar_one_or_none()
            if anchor is None:
                raise LookupError("Record is not present in this batch/filter")
            position = (self._sort_value(anchor, sort), anchor.id)
        # Count only at the start, never on continuation requests.
        total = (
            None
            if cursor
            else (await self.session.execute(select(func.count()).select_from(base.subquery()))).scalar_one()
        )
        query = base
        if position:
            value, record_id = position
            id_after = ReconciliationLog.id > record_id if direction == "asc" else ReconciliationLog.id < record_id
            if anchor_id:
                id_after = or_(id_after, ReconciliationLog.id == record_id)
            if value is None:
                seek = and_(column.is_(None), id_after)
            else:
                after = column > value if direction == "asc" else column < value
                seek = or_(after, and_(column == value, id_after), column.is_(None))
            query = query.where(seek)
        ordered = column.asc() if direction == "asc" else column.desc()
        tie = ReconciliationLog.id.asc() if direction == "asc" else ReconciliationLog.id.desc()
        result = await self.session.execute(query.order_by(ordered.nulls_last(), tie).limit(limit + 1))
        rows = list(result.scalars().all())
        has_more = len(rows) > limit
        rows = rows[:limit]
        next_cursor = encode_cursor(scope, self._sort_value(rows[-1], sort), rows[-1].id) if has_more else None
        return rows, total, next_cursor, has_more

    @staticmethod
    def _sort_value(log, sort):
        if sort == "date":
            return log.bank_transaction.date
        if sort == "bank_amount":
            return log.bank_transaction.amount
        if sort == "bank_utr":
            return log.bank_transaction.utr.lower() if log.bank_transaction.utr is not None else None
        if sort == "rzp_amount":
            return log.rzp_settlement.amount if log.rzp_settlement else None
        return log.delta_amount

    async def record_run_metric(self, batch_id: str, processing_time_seconds: Decimal, rows_processed: int) -> None:
        """Stores the measured wall-clock time of the latest reconcile run of a batch (one row per batch)."""
        elapsed = processing_time_seconds.quantize(Decimal("0.0001"), rounding="ROUND_HALF_UP")
        metric = await self.session.get(BatchRunMetric, batch_id)
        if metric is None:
            self.session.add(
                BatchRunMetric(batch_id=batch_id, processing_time_seconds=elapsed, rows_processed=rows_processed)
            )
        else:
            metric.processing_time_seconds = elapsed
            metric.rows_processed = rows_processed
        await self.session.flush()

    async def get_run_metric(self, batch_id: str) -> BatchRunMetric | None:
        """The latest measured run of a batch, or None when it was never reconciled by the engine."""
        return await self.session.get(BatchRunMetric, batch_id)

    async def _aggregate_active_logs(self, batch_id: str) -> list[Row]:
        """Counts and exact amount totals of the batch's active logs, grouped in SQL.

        Only the group keys, a count, an integer paise sum and the newest ``matched_at`` come back, so no
        ``raw_csv_row`` / ``raw_payload`` JSON and no per-row object is loaded. Amounts are summed as integer
        paise (``Numeric(18,2)`` * 100) because a SQLite ``SUM`` over ``NUMERIC`` returns a binary float.
        """
        direction = func.upper(func.coalesce(BankTransaction.direction, "CREDIT"))
        paise = func.coalesce(func.sum(cast(func.round(BankTransaction.amount * 100), BigInteger)), 0)
        stmt = (
            select(
                ReconciliationLog.match_status,
                ReconciliationLog.human_action,
                ReconciliationLog.match_tier,
                direction.label("direction"),
                func.count().label("row_count"),
                paise.label("paise"),
                func.max(ReconciliationLog.matched_at).label("last_matched_at"),
            )
            .select_from(ReconciliationLog)
            .outerjoin(BankTransaction, BankTransaction.id == ReconciliationLog.bank_tx_id)
            .where(ReconciliationLog.batch_id == batch_id, ReconciliationLog.superseded == False)
            .group_by(
                ReconciliationLog.match_status,
                ReconciliationLog.human_action,
                ReconciliationLog.match_tier,
                direction,
            )
        )
        return list((await self.session.execute(stmt)).all())

    @staticmethod
    def _status_totals(groups: Sequence[Row]) -> dict[str, Any]:
        """Folds the grouped rows into the status buckets shared by the summary and the scorecard."""
        count = {key: 0 for key in ("matched", "suggested", "conflict", "exception", "pending")}
        amount = {key: Decimal("0.00") for key in count}
        totals: dict[str, Any] = {
            "total_records": 0,
            "credit": Decimal("0.00"),
            "debit": Decimal("0.00"),
            "tier": {"TIER_0": 0, "TIER_1": 0, "TIER_2": 0, "TIER_3": 0},
            "last_matched_at": None,
        }
        for group in groups:
            rows = group.row_count
            money = Decimal(int(group.paise)) / Decimal(100)
            totals["total_records"] += rows
            totals["debit" if group.direction == "DEBIT" else "credit"] += money

            status = group.match_status
            if status == "MATCHED":
                bucket = "matched"
            elif status == "SUGGESTED":
                bucket = "matched" if group.human_action == "APPROVED" else "suggested"
            elif status == "CONFLICT":
                bucket = "matched" if group.human_action == "RESOLVED" else "conflict"
            elif status == "EXCEPTION":
                bucket = "exception"
            elif status == "PENDING_SETTLEMENT_DATA":
                bucket = "pending"
            else:
                bucket = None
            if bucket is not None:
                count[bucket] += rows
                amount[bucket] += money

            if group.match_tier in totals["tier"]:
                totals["tier"][group.match_tier] += rows

            newest = group.last_matched_at
            current = totals["last_matched_at"]
            if newest is not None and (current is None or _to_utc_naive(newest) > _to_utc_naive(current)):
                totals["last_matched_at"] = newest
        totals["count"] = count
        totals["amount"] = amount
        return totals

    async def get_summary_metrics(self, batch_id: str = "default") -> dict:
        """Computes live aggregated reconciliation metrics for the dashboard summary cards."""
        totals = self._status_totals(await self._aggregate_active_logs(batch_id))
        count, amount = totals["count"], totals["amount"]

        total_records = totals["total_records"]
        matched_count = count["matched"]
        total_credit_amount = totals["credit"]
        total_debit_amount = totals["debit"]
        total_ingested_amount = total_credit_amount + total_debit_amount

        match_rate = round((matched_count / total_records) * 100.0, 2) if total_records > 0 else 0.0

        net_ingested_amount = total_credit_amount - total_debit_amount
        total_unresolved_variance = amount["exception"] + amount["suggested"] + amount["conflict"] + amount["pending"]
        is_in_balance = (
            total_records > 0
            and count["exception"] == 0
            and count["suggested"] == 0
            and count["conflict"] == 0
            and count["pending"] == 0
        )

        return {
            "batch_id": batch_id,
            "total_records": total_records,
            "matched_count": matched_count,
            "suggested_count": count["suggested"],
            "conflict_count": count["conflict"],
            "exception_count": count["exception"],
            "pending_count": count["pending"],
            "match_rate_percentage": match_rate,
            "total_ingested_amount": total_ingested_amount,
            "total_reconciled_amount": amount["matched"],
            "total_exception_amount": amount["exception"],
            "total_pending_amount": amount["pending"],
            "total_credit_amount": total_credit_amount,
            "total_debit_amount": total_debit_amount,
            "net_ingested_amount": net_ingested_amount,
            "total_suggested_amount": amount["suggested"],
            "total_conflict_amount": amount["conflict"],
            "total_unresolved_variance": total_unresolved_variance,
            "is_in_balance": is_in_balance,
            "last_reconciled_at": totals["last_matched_at"],
        }

    async def _get_exception_rows(self, batch_id: str) -> list[dict]:
        """The unresolved EXCEPTION rows only, selected as plain columns (no ORM objects, no JSON payloads)."""
        stmt = (
            select(
                ReconciliationLog.bank_tx_id,
                ReconciliationLog.matched_at,
                ReconciliationLog.diagnostic_type,
                ReconciliationLog.diagnostic_note,
                BankTransaction.id.label("bank_id"),
                BankTransaction.date,
                BankTransaction.amount,
                BankTransaction.utr,
                BankTransaction.description,
            )
            .select_from(ReconciliationLog)
            .outerjoin(BankTransaction, BankTransaction.id == ReconciliationLog.bank_tx_id)
            .where(
                ReconciliationLog.batch_id == batch_id,
                ReconciliationLog.superseded == False,
                ReconciliationLog.match_status == "EXCEPTION",
            )
            .order_by(ReconciliationLog.created_at, ReconciliationLog.id)
        )
        exceptions = []
        for row in (await self.session.execute(stmt)).all():
            has_bank = row.bank_id is not None
            exceptions.append(
                {
                    "bank_transaction_id": row.bank_tx_id,
                    "date": row.date if has_bank else row.matched_at,
                    "amount": to_decimal(row.amount) if has_bank else Decimal("0.00"),
                    "reason_code": row.diagnostic_type,
                    "diagnostic_note": row.diagnostic_note,
                    "utr": row.utr if has_bank else None,
                    "description": row.description if has_bank else "",
                }
            )
        return exceptions

    async def get_scorecard_metrics(
        self,
        batch_id: str = "default",
        processing_time_seconds: Decimal | None = None,
    ) -> dict:
        """Computes audit-grade scorecard metrics with separate per-tier counts, throughput,

        zero-float Decimal percentages, and a complete unfiltered exception list.

        Without an explicit ``processing_time_seconds`` the measured time of the batch's latest
        ``reconcile_batch`` run is used; only a batch that has no run record falls back to an estimate.
        """
        totals = self._status_totals(await self._aggregate_active_logs(batch_id))
        count, amount = totals["count"], totals["amount"]

        total_rows = totals["total_records"]
        dec_total = Decimal(str(total_rows))
        tier_0_count = totals["tier"]["TIER_0"]
        tier_1_count = totals["tier"]["TIER_1"]
        tier_2_count = totals["tier"]["TIER_2"]
        tier_3_count = totals["tier"]["TIER_3"]

        total_matched_count = count["matched"]
        total_suggested_count = count["suggested"]
        total_conflict_count = count["conflict"]
        total_exception_count = count["exception"]
        total_pending_count = count["pending"]

        total_credit_amount = totals["credit"]
        total_debit_amount = totals["debit"]
        total_ingested_amount = total_credit_amount + total_debit_amount
        total_reconciled_amount = amount["matched"]
        total_exception_amount = amount["exception"]
        total_pending_amount = amount["pending"]
        total_suggested_amount = amount["suggested"]
        total_conflict_amount = amount["conflict"]

        exceptions_list = await self._get_exception_rows(batch_id) if total_exception_count else []

        def _calc_pct(count: int) -> Decimal:
            if dec_total <= Decimal(0):
                return Decimal("0.00")
            return ((Decimal(str(count)) / dec_total) * Decimal("100.00")).quantize(
                Decimal("0.01"), rounding="ROUND_HALF_UP"
            )

        # Throughput: prefer the caller's time, then the measured run of this batch, then the legacy estimate.
        throughput_rows = dec_total
        if processing_time_seconds is None or processing_time_seconds <= Decimal("0.0000"):
            run = await self.get_run_metric(batch_id)
            if run is not None and to_decimal(run.processing_time_seconds) > Decimal("0.00"):
                processing_time_seconds = Decimal(run.processing_time_seconds).quantize(Decimal("0.0001"))
                throughput_rows = Decimal(run.rows_processed) if run.rows_processed > 0 else dec_total
            else:
                processing_time_seconds = (Decimal(str(max(total_rows, 1))) * Decimal("0.00075")).quantize(
                    Decimal("0.0001"), rounding="ROUND_HALF_UP"
                )

        rows_per_second = (
            (throughput_rows / processing_time_seconds).quantize(Decimal("0.01"), rounding="ROUND_HALF_UP")
            if processing_time_seconds > Decimal("0.0000")
            else Decimal("0.00")
        )

        records_accounted_for = (
            total_matched_count
            + total_suggested_count
            + total_conflict_count
            + total_exception_count
            + total_pending_count
        )
        unaccounted = total_rows - records_accounted_for

        net_ingested_amount = total_credit_amount - total_debit_amount
        total_unresolved_variance = (
            total_exception_amount + total_suggested_amount + total_conflict_amount + total_pending_amount
        )
        is_in_balance = (
            unaccounted == 0
            and total_rows > 0
            and total_exception_count == 0
            and total_suggested_count == 0
            and total_conflict_count == 0
            and total_pending_count == 0
        )

        return {
            "batch_id": batch_id,
            "total_rows_processed": total_rows,
            "processing_time_seconds": processing_time_seconds,
            "rows_per_second": rows_per_second,
            "tier_0_count": tier_0_count,
            "tier_0_percentage": _calc_pct(tier_0_count),
            "tier_1_count": tier_1_count,
            "tier_1_percentage": _calc_pct(tier_1_count),
            "tier_2_count": tier_2_count,
            "tier_2_percentage": _calc_pct(tier_2_count),
            "tier_3_count": tier_3_count,
            "tier_3_percentage": _calc_pct(tier_3_count),
            "total_matched_count": total_matched_count,
            "total_matched_percentage": _calc_pct(total_matched_count),
            "total_suggested_count": total_suggested_count,
            "total_suggested_percentage": _calc_pct(total_suggested_count),
            "total_conflict_count": total_conflict_count,
            "total_conflict_percentage": _calc_pct(total_conflict_count),
            "total_exception_count": total_exception_count,
            "total_exception_percentage": _calc_pct(total_exception_count),
            "total_pending_count": total_pending_count,
            "total_pending_percentage": _calc_pct(total_pending_count),
            "total_reconciled_amount": total_reconciled_amount,
            "total_ingested_amount": total_ingested_amount,
            "total_exception_amount": total_exception_amount,
            "total_pending_amount": total_pending_amount,
            "total_credit_amount": total_credit_amount,
            "total_debit_amount": total_debit_amount,
            "net_ingested_amount": net_ingested_amount,
            "total_suggested_amount": total_suggested_amount,
            "total_conflict_amount": total_conflict_amount,
            "total_unresolved_variance": total_unresolved_variance,
            "is_in_balance": is_in_balance,
            "records_accounted_for": records_accounted_for,
            "unaccounted_records": unaccounted,
            "is_fully_accounted": (unaccounted == 0),
            "exceptions": exceptions_list,
        }
