"""Tamper-evident reconciliation actor-attribution HMAC and keyring helpers."""

import hashlib
import hmac
import json
from collections import defaultdict
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import is_strong_signing_key, settings
from app.models.reconciliation_actor_attribution import (
    ReconciliationActorAttribution,
    ReconciliationAttributionCheckpoint,
)
from app.models.reconciliation_log import ReconciliationLog

ATTRIBUTION_HASH_VERSION = 1
ATTRIBUTION_VERIFY_BATCH_SIZE = 400


@dataclass(frozen=True)
class AttributionVerificationResult:
    status: str
    reconciliation_log_id: str
    tampered: bool
    event_count: int
    reason: str | None = None


@dataclass(frozen=True)
class ActorAttributionVerificationState:
    result: AttributionVerificationResult
    checkpoint: ReconciliationAttributionCheckpoint | None
    latest_event: ReconciliationActorAttribution | None


class SigningKeyUnavailableError(RuntimeError):
    pass


def _canon_datetime(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    else:
        value = value.astimezone(UTC)
    return value.isoformat(timespec="microseconds").replace("+00:00", "Z")


def signing_keyring() -> dict[str, str]:
    """Resolve configured verification keys without exposing their values."""
    return dict(settings.ATTRIBUTION_SIGNING_KEYRING_JSON)


def require_current_signing_key() -> tuple[str, str]:
    key_id = settings.ATTRIBUTION_SIGNING_KEY_ID
    ring = signing_keyring()
    key = ring.get(key_id)
    if not key:
        raise SigningKeyUnavailableError("The current attribution signing key is unavailable.")
    if not is_strong_signing_key(key):
        raise SigningKeyUnavailableError("The current attribution signing key is too short.")
    return key_id, key


def key_for_id(key_id: str) -> str | None:
    key = signing_keyring().get(key_id)
    return key if key is not None and is_strong_signing_key(key) else None


def stable_idempotency_key(scope: str, fields: dict[str, Any]) -> str:
    canonical = json.dumps(
        {"scope": scope, "fields": fields},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("ascii")
    return hashlib.sha256(canonical).hexdigest()


def request_idempotency_key(
    scope: str,
    fields: dict[str, Any],
    supplied_key: str | None,
) -> str:
    if supplied_key:
        fields = {**fields, "supplied_idempotency_key": supplied_key}
        scope = f"header:{scope}"
    return stable_idempotency_key(scope, fields)


async def find_actor_attribution(
    session: AsyncSession,
    idempotency_key: str,
) -> ReconciliationActorAttribution | None:
    return await session.scalar(
        select(ReconciliationActorAttribution).where(
            ReconciliationActorAttribution.idempotency_key == idempotency_key
        )
    )


async def find_actor_attribution_by_action(
    session: AsyncSession,
    reconciliation_log_id: str,
    action: str,
) -> ReconciliationActorAttribution | None:
    return await session.scalar(
        select(ReconciliationActorAttribution)
        .where(
            ReconciliationActorAttribution.reconciliation_log_id == reconciliation_log_id,
            ReconciliationActorAttribution.action == action,
        )
        .order_by(ReconciliationActorAttribution.sequence.desc())
        .limit(1)
    )


def _canonical_payload(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def sign_attribution_payload(key: str, payload: dict[str, Any]) -> str:
    return hmac.new(key.encode("utf-8"), _canonical_payload(payload), hashlib.sha256).hexdigest()


def verify_attribution_payload(key: str, payload: dict[str, Any], stored_hash: str) -> bool:
    computed = sign_attribution_payload(key, payload)
    return hmac.compare_digest(computed, stored_hash)


async def append_actor_attribution(
    session: AsyncSession,
    *,
    log: ReconciliationLog,
    action: str,
    actor_id: str,
    acted_at: datetime,
    idempotency_key: str,
) -> ReconciliationActorAttribution | None:
    """Append exactly one attribution event unless this idempotency key already exists."""
    key_id, key = require_current_signing_key()

    existing = await session.scalar(
        select(ReconciliationActorAttribution).where(
            ReconciliationActorAttribution.idempotency_key == idempotency_key
        )
    )
    if existing is not None:
        return existing

    tail = await session.scalar(
        select(ReconciliationActorAttribution)
        .where(ReconciliationActorAttribution.reconciliation_log_id == log.id)
        .order_by(ReconciliationActorAttribution.sequence.desc())
        .limit(1)
    )
    sequence = 1 if tail is None else tail.sequence + 1
    previous_hash = None if tail is None else tail.entry_hash

    payload = {
        "kind": "reconciliation_actor_attribution",
        "version": ATTRIBUTION_HASH_VERSION,
        "reconciliation_log_id": log.id,
        "actor_id": actor_id,
        "acted_at": _canon_datetime(acted_at),
        "action": action,
        "sequence": sequence,
        "idempotency_key": idempotency_key,
        "key_id": key_id,
        "previous_hash": previous_hash,
    }
    entry_hash = sign_attribution_payload(key, payload)
    event = ReconciliationActorAttribution(
        reconciliation_log_id=log.id,
        actor_id=actor_id,
        acted_at=acted_at,
        action=action,
        sequence=sequence,
        idempotency_key=idempotency_key,
        key_id=key_id,
        previous_hash=previous_hash,
        entry_hash=entry_hash,
    )
    session.add(event)
    await session.flush()

    checkpoint = await session.scalar(
        select(ReconciliationAttributionCheckpoint).where(
            ReconciliationAttributionCheckpoint.reconciliation_log_id == log.id
        )
    )
    if checkpoint is None:
        checkpoint = ReconciliationAttributionCheckpoint(
            reconciliation_log_id=log.id,
            event_count=sequence,
            latest_entry_hash=entry_hash,
            key_id=key_id,
            reconciliation_entry_hash=log.entry_hash,
        )
        session.add(checkpoint)
    else:
        checkpoint.event_count = sequence
        checkpoint.latest_entry_hash = entry_hash
        checkpoint.key_id = key_id
        checkpoint.reconciliation_entry_hash = log.entry_hash

    checkpoint_payload = {
        "kind": "reconciliation_actor_attribution_checkpoint",
        "version": ATTRIBUTION_HASH_VERSION,
        "reconciliation_log_id": log.id,
        "event_count": sequence,
        "latest_entry_hash": entry_hash,
        "key_id": key_id,
        "reconciliation_entry_hash": checkpoint.reconciliation_entry_hash,
    }
    checkpoint.entry_hash = sign_attribution_payload(key, checkpoint_payload)
    await session.flush()

    log.actor_id = actor_id
    log.acted_at = acted_at
    return event


def _row_value(row: Any, name: str) -> Any:
    try:
        return getattr(row, name)
    except AttributeError:
        mapping = getattr(row, "_mapping", None)
        if mapping is None:
            return None
        try:
            return mapping[name]
        except KeyError:
            return None


def _verify_actor_attribution_state(
    log: Any,
    reconciliation_log_id: str,
    events: list[ReconciliationActorAttribution],
    checkpoint: ReconciliationAttributionCheckpoint | None,
    projection: tuple[str | None, datetime | None] | None,
) -> ActorAttributionVerificationState:
    def result(
        status: str,
        *,
        tampered: bool,
        reason: str | None = None,
    ) -> ActorAttributionVerificationState:
        return ActorAttributionVerificationState(
            result=AttributionVerificationResult(
                status=status,
                reconciliation_log_id=reconciliation_log_id,
                tampered=tampered,
                event_count=len(events),
                reason=reason,
            ),
            checkpoint=checkpoint,
            latest_event=events[-1] if events else None,
        )

    has_human_state = (
        _row_value(log, "human_action") is not None
        or _row_value(log, "actor_id") is not None
        or _row_value(log, "acted_at") is not None
    )
    if not events and checkpoint is None:
        if has_human_state:
            return result(
                "MISSING_CHECKPOINT",
                tampered=True,
                reason="human_attribution_state_exists_without_attribution_chain_or_checkpoint",
            )
        return result("LEGACY_NO_ATTRIBUTION", tampered=False)
    if checkpoint is None:
        return result("MISSING_CHECKPOINT", tampered=True, reason="attribution_events_exist_without_checkpoint")
    if checkpoint.event_count != len(events):
        return result("TAMPERED", tampered=True, reason="checkpoint_event_count_mismatch")
    if events and events[-1].entry_hash != checkpoint.latest_entry_hash:
        return result("TAMPERED", tampered=True, reason="checkpoint_chain_head_mismatch")

    checkpoint_key = key_for_id(checkpoint.key_id)
    if checkpoint_key is None:
        return result(
            "KEY_UNAVAILABLE",
            tampered=False,
            reason=f"missing_verification_key:{checkpoint.key_id}",
        )

    reconciliation_entry_hash = _row_value(log, "entry_hash")
    checkpoint_payload = {
        "kind": "reconciliation_actor_attribution_checkpoint",
        "version": ATTRIBUTION_HASH_VERSION,
        "reconciliation_log_id": reconciliation_log_id,
        "event_count": checkpoint.event_count,
        "latest_entry_hash": checkpoint.latest_entry_hash,
        "key_id": checkpoint.key_id,
        "reconciliation_entry_hash": reconciliation_entry_hash,
    }
    if not verify_attribution_payload(checkpoint_key, checkpoint_payload, checkpoint.entry_hash):
        return result("TAMPERED", tampered=True, reason="checkpoint_hmac_mismatch")
    if checkpoint.reconciliation_entry_hash != reconciliation_entry_hash:
        return result("TAMPERED", tampered=True, reason="reconciliation_entry_hash_mismatch")

    previous_hash = None
    for expected_sequence, event in enumerate(events, start=1):
        if event.sequence != expected_sequence:
            return result("TAMPERED", tampered=True, reason="attribution_sequence_gap_or_reorder")
        if event.previous_hash != previous_hash:
            return result("TAMPERED", tampered=True, reason="attribution_chain_link_mismatch")
        event_key = key_for_id(event.key_id)
        if event_key is None:
            return result(
                "KEY_UNAVAILABLE",
                tampered=False,
                reason=f"missing_verification_key:{event.key_id}",
            )
        payload = {
            "kind": "reconciliation_actor_attribution",
            "version": ATTRIBUTION_HASH_VERSION,
            "reconciliation_log_id": reconciliation_log_id,
            "actor_id": event.actor_id,
            "acted_at": _canon_datetime(event.acted_at),
            "action": event.action,
            "sequence": event.sequence,
            "idempotency_key": event.idempotency_key,
            "key_id": event.key_id,
            "previous_hash": event.previous_hash,
        }
        if not verify_attribution_payload(event_key, payload, event.entry_hash):
            return result("TAMPERED", tampered=True, reason="attribution_hmac_mismatch")
        previous_hash = event.entry_hash

    latest = events[-1] if events else None
    if latest is not None:
        if projection is None:
            return result("TAMPERED", tampered=True, reason="reconciliation_log_missing")
        projected_actor_id, projected_acted_at = projection
        if (
            projected_actor_id != latest.actor_id
            or not isinstance(projected_acted_at, datetime)
            or _canon_datetime(projected_acted_at) != _canon_datetime(latest.acted_at)
        ):
            return result("TAMPERED", tampered=True, reason="denormalized_actor_or_timestamp_mismatch")
    return result("VALID", tampered=False)


async def load_actor_attribution_states(
    session: AsyncSession,
    logs: Sequence[Any],
) -> list[ActorAttributionVerificationState]:
    """Verify attribution state with a fixed number of queries per bounded batch."""
    states: list[ActorAttributionVerificationState] = []
    for start in range(0, len(logs), ATTRIBUTION_VERIFY_BATCH_SIZE):
        batch = logs[start : start + ATTRIBUTION_VERIFY_BATCH_SIZE]
        log_ids = [str(_row_value(log, "id")) for log in batch]
        events = (
            await session.scalars(
                select(ReconciliationActorAttribution)
                .where(ReconciliationActorAttribution.reconciliation_log_id.in_(log_ids))
                .order_by(
                    ReconciliationActorAttribution.reconciliation_log_id,
                    ReconciliationActorAttribution.sequence,
                )
                .execution_options(populate_existing=True)
            )
        ).all()
        checkpoints = (
            await session.scalars(
                select(ReconciliationAttributionCheckpoint)
                .where(ReconciliationAttributionCheckpoint.reconciliation_log_id.in_(log_ids))
                .execution_options(populate_existing=True)
            )
        ).all()
        projections = (
            await session.execute(
                select(ReconciliationLog.id, ReconciliationLog.actor_id, ReconciliationLog.acted_at).where(
                    ReconciliationLog.id.in_(log_ids)
                )
            )
        ).all()

        events_by_log: dict[str, list[ReconciliationActorAttribution]] = defaultdict(list)
        for event in events:
            events_by_log[event.reconciliation_log_id].append(event)
        checkpoints_by_log = {checkpoint.reconciliation_log_id: checkpoint for checkpoint in checkpoints}
        projections_by_log = {row.id: (row.actor_id, row.acted_at) for row in projections}

        states.extend(
            _verify_actor_attribution_state(
                log,
                log_id,
                events_by_log[log_id],
                checkpoints_by_log.get(log_id),
                projections_by_log.get(log_id),
            )
            for log, log_id in zip(batch, log_ids)
        )
    return states


async def verify_actor_attribution_batch(
    session: AsyncSession,
    logs: Sequence[Any],
) -> list[AttributionVerificationResult]:
    return [state.result for state in await load_actor_attribution_states(session, logs)]


async def iter_actor_attribution_verifications(
    session: AsyncSession,
    logs: AsyncIterator[Any],
) -> AsyncIterator[AttributionVerificationResult]:
    batch: list[Any] = []
    async for log in logs:
        batch.append(log)
        if len(batch) == ATTRIBUTION_VERIFY_BATCH_SIZE:
            for result in await verify_actor_attribution_batch(session, batch):
                yield result
            batch.clear()

    if batch:
        for result in await verify_actor_attribution_batch(session, batch):
            yield result


async def verify_actor_attribution(
    session: AsyncSession,
    log: ReconciliationLog,
) -> AttributionVerificationResult:
    return (await verify_actor_attribution_batch(session, [log]))[0]
