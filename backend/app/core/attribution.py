"""Tamper-evident reconciliation actor-attribution HMAC and keyring helpers."""

import hashlib
import hmac
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.reconciliation_actor_attribution import (
    ReconciliationActorAttribution,
    ReconciliationAttributionCheckpoint,
)
from app.models.reconciliation_log import ReconciliationLog

ATTRIBUTION_HASH_VERSION = 1


@dataclass(frozen=True)
class AttributionVerificationResult:
    status: str
    reconciliation_log_id: str
    tampered: bool
    event_count: int
    reason: str | None = None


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
    if len(key.encode("utf-8")) < 32 or not key.isascii() or not key.isprintable() or any(char.isspace() for char in key):
        raise SigningKeyUnavailableError("The current attribution signing key is too short.")
    return key_id, key


def key_for_id(key_id: str) -> str | None:
    return signing_keyring().get(key_id)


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


async def verify_actor_attribution(
    session: AsyncSession,
    log: ReconciliationLog,
) -> AttributionVerificationResult:
    def row_value(name: str) -> Any:
        try:
            return getattr(log, name)
        except AttributeError:
            mapping = getattr(log, "_mapping", None)
            if mapping is None:
                return None
            try:
                return mapping[name]
            except KeyError:
                return None

    reconciliation_log_id = str(row_value("id"))
    events = (
        await session.scalars(
            select(ReconciliationActorAttribution)
            .where(ReconciliationActorAttribution.reconciliation_log_id == reconciliation_log_id)
            .order_by(ReconciliationActorAttribution.sequence.asc())
            .execution_options(populate_existing=True)
        )
    ).all()
    checkpoint = await session.scalar(
        select(ReconciliationAttributionCheckpoint).where(
            ReconciliationAttributionCheckpoint.reconciliation_log_id == log.id
        ).execution_options(populate_existing=True)
    )

    has_human_state = (
        row_value("human_action") is not None
        or row_value("actor_id") is not None
        or row_value("acted_at") is not None
    )
    if not events and checkpoint is None:
        if has_human_state:
            return AttributionVerificationResult(
                status="MISSING_CHECKPOINT",
                reconciliation_log_id=reconciliation_log_id,
                tampered=True,
                event_count=0,
                reason="human_attribution_state_exists_without_attribution_chain_or_checkpoint",
            )
        return AttributionVerificationResult(
            status="LEGACY_NO_ATTRIBUTION",
            reconciliation_log_id=reconciliation_log_id,
            tampered=False,
            event_count=0,
        )
    if checkpoint is None:
        return AttributionVerificationResult(
            status="MISSING_CHECKPOINT",
            reconciliation_log_id=reconciliation_log_id,
            tampered=True,
            event_count=len(events),
            reason="attribution_events_exist_without_checkpoint",
        )

    if checkpoint.event_count != len(events):
        return AttributionVerificationResult(
            status="TAMPERED",
            reconciliation_log_id=reconciliation_log_id,
            tampered=True,
            event_count=len(events),
            reason="checkpoint_event_count_mismatch",
        )

    if len(events) > 0 and events[-1].entry_hash != checkpoint.latest_entry_hash:
        return AttributionVerificationResult(
            status="TAMPERED",
            reconciliation_log_id=reconciliation_log_id,
            tampered=True,
            event_count=len(events),
            reason="checkpoint_chain_head_mismatch",
        )

    checkpoint_key = key_for_id(checkpoint.key_id)
    if checkpoint_key is None:
        return AttributionVerificationResult(
            status="KEY_UNAVAILABLE",
            reconciliation_log_id=reconciliation_log_id,
            tampered=False,
            event_count=len(events),
            reason=f"missing_verification_key:{checkpoint.key_id}",
        )

    checkpoint_payload = {
        "kind": "reconciliation_actor_attribution_checkpoint",
        "version": ATTRIBUTION_HASH_VERSION,
        "reconciliation_log_id": reconciliation_log_id,
        "event_count": checkpoint.event_count,
        "latest_entry_hash": checkpoint.latest_entry_hash,
        "key_id": checkpoint.key_id,
        "reconciliation_entry_hash": row_value("entry_hash"),
    }
    if not verify_attribution_payload(checkpoint_key, checkpoint_payload, checkpoint.entry_hash):
        return AttributionVerificationResult(
            status="TAMPERED",
            reconciliation_log_id=reconciliation_log_id,
            tampered=True,
            event_count=len(events),
            reason="checkpoint_hmac_mismatch",
        )
    if checkpoint.reconciliation_entry_hash != row_value("entry_hash"):
        return AttributionVerificationResult(
            status="TAMPERED",
            reconciliation_log_id=reconciliation_log_id,
            tampered=True,
            event_count=len(events),
            reason="reconciliation_entry_hash_mismatch",
        )

    previous_hash = None
    for expected_sequence, event in enumerate(events, start=1):
        if event.sequence != expected_sequence:
            return AttributionVerificationResult(
                status="TAMPERED",
                reconciliation_log_id=reconciliation_log_id,
                tampered=True,
                event_count=len(events),
                reason="attribution_sequence_gap_or_reorder",
            )
        if event.previous_hash != previous_hash:
            return AttributionVerificationResult(
                status="TAMPERED",
                reconciliation_log_id=reconciliation_log_id,
                tampered=True,
                event_count=len(events),
                reason="attribution_chain_link_mismatch",
            )
        event_key = key_for_id(event.key_id)
        if event_key is None:
            return AttributionVerificationResult(
                status="KEY_UNAVAILABLE",
                reconciliation_log_id=reconciliation_log_id,
                tampered=False,
                event_count=len(events),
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
            return AttributionVerificationResult(
                status="TAMPERED",
                reconciliation_log_id=reconciliation_log_id,
                tampered=True,
                event_count=len(events),
                reason="attribution_hmac_mismatch",
            )
        previous_hash = event.entry_hash

    latest = events[-1] if events else None
    if latest is not None:
        projection = await session.execute(
            select(ReconciliationLog.actor_id, ReconciliationLog.acted_at).where(
                ReconciliationLog.id == reconciliation_log_id
            )
        )
        stored_projection = projection.first()
        if stored_projection is None:
            return AttributionVerificationResult(
                status="TAMPERED",
                reconciliation_log_id=reconciliation_log_id,
                tampered=True,
                event_count=len(events),
                reason="reconciliation_log_missing",
            )
        projected_actor_id, projected_acted_at = stored_projection
        if (
            projected_actor_id != latest.actor_id
            or not isinstance(projected_acted_at, datetime)
            or _canon_datetime(projected_acted_at) != _canon_datetime(latest.acted_at)
        ):
            return AttributionVerificationResult(
                status="TAMPERED",
                reconciliation_log_id=reconciliation_log_id,
                tampered=True,
                event_count=len(events),
                reason="denormalized_actor_or_timestamp_mismatch",
            )
    return AttributionVerificationResult(
        status="VALID",
        reconciliation_log_id=reconciliation_log_id,
        tampered=False,
        event_count=len(events),
    )
