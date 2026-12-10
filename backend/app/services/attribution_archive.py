"""Signed attribution-checkpoint export to an independently operated archive."""

import hashlib
import hmac
import json
import re
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

import httpx
from sqlalchemy import select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.attribution import load_actor_attribution_states
from app.core.config import is_strong_signing_key, settings
from app.models.reconciliation_actor_attribution import (
    ReconciliationActorAttribution,
)
from app.models.reconciliation_log import ReconciliationLog
from app.repositories.reconciliation_repo import ReconciliationRepository
from app.services.reconciliation import verify_batch_audit_chain

ARCHIVE_SCHEMA = "recongrid.actor-attribution-checkpoints.v1"
ARCHIVE_TIMEOUT = httpx.Timeout(connect=3.0, read=5.0, write=5.0, pool=2.0)
MAX_ARCHIVE_CHECKPOINTS = 100_000
MAX_ARCHIVE_PAYLOAD_BYTES = 8 * 1024 * 1024
ARCHIVE_COMPARE_QUERY_CHUNK_SIZE = 400
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class AttributionArchiveError(RuntimeError):
    """Base error for safe archive operation failures."""


class ArchiveNotConfiguredError(AttributionArchiveError):
    pass


class ArchiveUnavailableError(AttributionArchiveError):
    pass


class ArchiveUnverifiableError(AttributionArchiveError):
    pass


class LocalAttributionIntegrityError(AttributionArchiveError):
    pass


@dataclass(frozen=True)
class AttributionArchiveStatus:
    status: str
    export_id: str | None
    checkpoint_count: int
    verified_at: str | None
    deletion_protection_verified: bool
    reason: str | None = None


def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def _archive_configuration() -> tuple[str, str, str, str, dict[str, str]]:
    """Revalidate runtime settings; API inputs never influence the archive destination."""
    url = settings.ATTRIBUTION_ARCHIVE_URL.strip()
    if not url:
        raise ArchiveNotConfiguredError("External attribution archive destination is not configured.")
    try:
        authority = settings._archive_authority(url, is_url=True)
        allowed = {
            settings._archive_authority(host, is_url=False)
            for host in settings.ATTRIBUTION_ARCHIVE_ALLOWED_HOSTS
        }
    except ValueError as exc:
        raise ArchiveNotConfiguredError("External attribution archive destination is invalid.") from exc
    if authority not in allowed:
        raise ArchiveNotConfiguredError("External attribution archive host is not allowlisted.")

    token = settings.ATTRIBUTION_ARCHIVE_AUTH_TOKEN
    if (
        len(token.encode("utf-8")) < 32
        or not token.isascii()
        or not token.isprintable()
        or any(char.isspace() for char in token)
    ):
        raise ArchiveNotConfiguredError("External attribution archive authentication is not configured.")
    key_id = settings.ATTRIBUTION_ARCHIVE_SIGNING_KEY_ID
    ring = dict(settings.ATTRIBUTION_ARCHIVE_SIGNING_KEYRING_JSON)
    key = ring.get(key_id)
    if not key or not is_strong_signing_key(key):
        raise ArchiveNotConfiguredError("Current external archive signing key is not configured.")
    if any(
        not is_strong_signing_key(candidate)
        for candidate in (*ring.values(), *settings.ATTRIBUTION_SIGNING_KEYRING_JSON.values())
    ):
        raise ArchiveNotConfiguredError("External attribution and archive signing keyrings contain a weak key.")
    all_signing_keys = set(ring.values()) | set(settings.ATTRIBUTION_SIGNING_KEYRING_JSON.values())
    if settings.AUDIT_SIGNING_KEY:
        all_signing_keys.add(settings.AUDIT_SIGNING_KEY)
    if set(ring.values()).intersection(settings.ATTRIBUTION_SIGNING_KEYRING_JSON.values()):
        raise ArchiveNotConfiguredError("External archive and attribution signing keys must be independent.")
    if settings.AUDIT_SIGNING_KEY and settings.AUDIT_SIGNING_KEY in ring.values():
        raise ArchiveNotConfiguredError("External archive and audit certificate signing keys must be independent.")
    if token in all_signing_keys:
        raise ArchiveNotConfiguredError("Archive authentication secret must be independent from signing keys.")
    return url.rstrip("/"), token, key_id, key, ring


def _make_envelope(payload: dict[str, Any], key_id: str, key: str) -> dict[str, Any]:
    export_identity = {"schema": ARCHIVE_SCHEMA, "payload": payload}
    export_id = hashlib.sha256(_canonical(export_identity)).hexdigest()
    unsigned = {
        "schema": ARCHIVE_SCHEMA,
        "export_id": export_id,
        "key_id": key_id,
        "payload": payload,
    }
    signature = hmac.new(key.encode("utf-8"), _canonical(unsigned), hashlib.sha256).hexdigest()
    return {**unsigned, "signature": signature}


def _verify_envelope(value: Any, keyring: dict[str, str], expected_batch_id: str) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != {"schema", "export_id", "key_id", "payload", "signature"}:
        raise ArchiveUnverifiableError("Archive readback envelope has an invalid shape.")
    if value["schema"] != ARCHIVE_SCHEMA or not isinstance(value["payload"], dict):
        raise ArchiveUnverifiableError("Archive readback schema is unsupported.")
    payload = value["payload"]
    if payload.get("batch_id") != expected_batch_id or not isinstance(payload.get("checkpoints"), list):
        raise ArchiveUnverifiableError("Archive readback payload does not match the requested batch.")
    key_id = value["key_id"]
    key = keyring.get(key_id) if isinstance(key_id, str) else None
    if key is None or not is_strong_signing_key(key):
        raise ArchiveUnverifiableError("Archive readback signing key is unavailable.")
    unsigned = {key: value[key] for key in ("schema", "export_id", "key_id", "payload")}
    expected_id = hashlib.sha256(
        _canonical({"schema": ARCHIVE_SCHEMA, "payload": payload})
    ).hexdigest()
    if value["export_id"] != expected_id:
        raise ArchiveUnverifiableError("Archive readback export identifier does not match its payload.")
    expected_signature = hmac.new(key.encode("utf-8"), _canonical(unsigned), hashlib.sha256).hexdigest()
    if not isinstance(value["signature"], str) or not hmac.compare_digest(expected_signature, value["signature"]):
        raise ArchiveUnverifiableError("Archive readback signature is invalid.")
    return value


async def _local_snapshot(
    session: AsyncSession,
    batch_id: str,
    *,
    require_verified: bool = True,
) -> tuple[dict[str, Any], bool]:
    chain_result = await verify_batch_audit_chain(ReconciliationRepository(session), batch_id)
    local_integrity_valid = chain_result.status == "VERIFIED"
    if not local_integrity_valid and require_verified:
        raise LocalAttributionIntegrityError("Reconciliation audit chain must verify before archive export.")

    logs = (
        await session.scalars(
            select(ReconciliationLog)
            .where(ReconciliationLog.batch_id == batch_id)
            .order_by(ReconciliationLog.created_at, ReconciliationLog.id)
            .execution_options(populate_existing=True)
        )
    ).all()
    checkpoints: list[dict[str, Any]] = []
    attribution_states = await load_actor_attribution_states(session, logs)
    for log, state in zip(logs, attribution_states):
        verification = state.result
        if verification.status == "LEGACY_NO_ATTRIBUTION":
            continue
        if verification.status != "VALID":
            local_integrity_valid = False
            if require_verified:
                raise LocalAttributionIntegrityError(
                    f"Attribution chain for reconciliation log {log.id} is not locally verifiable."
                )
        checkpoint = state.checkpoint
        latest_event = state.latest_event
        if checkpoint is None or latest_event is None:
            local_integrity_valid = False
            if require_verified:
                raise LocalAttributionIntegrityError("Verified attribution checkpoint disappeared during snapshot.")
            if checkpoint is None:
                continue
        checkpoints.append(
            {
                "reconciliation_log_id": log.id,
                "event_count": checkpoint.event_count,
                "latest_entry_hash": checkpoint.latest_entry_hash,
                "reconciliation_entry_hash": checkpoint.reconciliation_entry_hash,
                "latest_acted_at": (
                    latest_event.acted_at.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")
                    if latest_event.acted_at.tzinfo is not None
                    else latest_event.acted_at.replace(tzinfo=UTC).isoformat(timespec="microseconds").replace(
                        "+00:00", "Z"
                    )
                )
                if latest_event is not None
                else None,
            }
        )
        if len(checkpoints) > MAX_ARCHIVE_CHECKPOINTS:
            raise LocalAttributionIntegrityError("Batch exceeds the external archive checkpoint limit.")

    checkpoints.sort(key=lambda item: item["reconciliation_log_id"])
    payload = {
        "batch_id": batch_id,
        "checkpoint_count": len(checkpoints),
        "checkpoints": checkpoints,
    }
    if len(_canonical(payload)) > MAX_ARCHIVE_PAYLOAD_BYTES:
        raise LocalAttributionIntegrityError("Batch exceeds the external archive payload size limit.")
    return payload, local_integrity_valid


def _new_client(
    base_url: str,
    token: str,
    transport: httpx.AsyncBaseTransport | None = None,
) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        base_url=base_url,
        headers={"Authorization": f"Bearer {token}"},
        timeout=ARCHIVE_TIMEOUT,
        verify=True,
        follow_redirects=False,
        transport=transport,
    )


async def _request_json(
    client: httpx.AsyncClient,
    method: str,
    path: str,
    **kwargs: Any,
) -> Any:
    try:
        response = await client.request(method, path, **kwargs)
    except httpx.HTTPError as exc:
        raise ArchiveUnavailableError("External attribution archive request failed.") from exc
    if response.status_code == 404:
        return None
    if not response.is_success:
        raise ArchiveUnavailableError("External attribution archive returned an unsuccessful response.")
    if len(response.content) > MAX_ARCHIVE_PAYLOAD_BYTES:
        raise ArchiveUnverifiableError("External attribution archive response exceeded the size limit.")
    try:
        return response.json()
    except ValueError as exc:
        raise ArchiveUnverifiableError("External attribution archive returned invalid JSON.") from exc


async def export_attribution_archive(
    session: AsyncSession,
    batch_id: str,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> AttributionArchiveStatus:
    base_url, token, key_id, key, keyring = _archive_configuration()
    payload, _ = await _local_snapshot(session, batch_id)
    envelope = _make_envelope(payload, key_id, key)
    batch_path = quote(batch_id, safe="")
    collection_path = f"/v1/attribution-checkpoints/{batch_path}/exports"

    async with _new_client(base_url, token, transport) as client:
        acknowledgement = await _request_json(
            client,
            "POST",
            collection_path,
            json=envelope,
            headers={"Idempotency-Key": envelope["export_id"]},
        )
        if not isinstance(acknowledgement, dict) or acknowledgement.get("export_id") != envelope["export_id"]:
            raise ArchiveUnverifiableError("External archive did not acknowledge the expected export identifier.")
        readback = await _request_json(
            client,
            "GET",
            f"{collection_path}/{envelope['export_id']}",
        )
    verified_readback = _verify_envelope(readback, keyring, batch_id)
    if (
        verified_readback["export_id"] != envelope["export_id"]
        or _canonical(verified_readback["payload"]) != _canonical(payload)
    ):
        raise ArchiveUnverifiableError("External archive readback differs from the submitted signed snapshot.")

    coverage = await verify_external_archive_coverage(session, batch_id, transport=transport)
    if coverage.status != "CURRENT":
        raise ArchiveUnverifiableError("External archive readback does not provide current verified coverage.")
    return AttributionArchiveStatus(
        status=coverage.status,
        export_id=envelope["export_id"],
        checkpoint_count=payload["checkpoint_count"],
        verified_at=coverage.verified_at,
        deletion_protection_verified=coverage.deletion_protection_verified,
    )


async def verify_external_archive_coverage(
    session: AsyncSession,
    batch_id: str,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> AttributionArchiveStatus:
    try:
        base_url, token, _, _, keyring = _archive_configuration()
    except ArchiveNotConfiguredError as exc:
        return AttributionArchiveStatus("UNCONFIGURED", None, 0, None, False, str(exc))

    try:
        local_payload, local_integrity_valid = await _local_snapshot(
            session,
            batch_id,
            require_verified=False,
        )
    except LocalAttributionIntegrityError as exc:
        return AttributionArchiveStatus("UNVERIFIABLE", None, 0, None, False, str(exc))

    latest_path = f"/v1/attribution-checkpoints/{quote(batch_id, safe='')}/latest"
    async with _new_client(base_url, token, transport) as client:
        try:
            envelope = await _request_json(client, "GET", latest_path)
        except ArchiveUnavailableError as exc:
            return AttributionArchiveStatus("UNAVAILABLE", None, 0, None, False, str(exc))
        except ArchiveUnverifiableError as exc:
            return AttributionArchiveStatus("UNVERIFIABLE", None, 0, None, False, str(exc))
    if envelope is None:
        return AttributionArchiveStatus("NOT_FOUND", None, 0, _now(), False, "No archived checkpoint snapshot exists.")
    try:
        verified = _verify_envelope(envelope, keyring, batch_id)
        archived_payload = verified["payload"]
        _validate_archive_payload(archived_payload, batch_id)
    except ArchiveUnverifiableError as exc:
        return AttributionArchiveStatus("UNVERIFIABLE", None, 0, None, False, str(exc))

    comparison = await _compare_snapshots(session, local_payload, archived_payload)
    status_name = comparison if comparison == "TAMPERED" or local_integrity_valid else "UNVERIFIABLE"
    if status_name == "UNVERIFIABLE" and comparison != "TAMPERED":
        reason = "Local database chain is not verifiable against the signed archive."
    else:
        reason = None if status_name == "CURRENT" else "Archived checkpoints do not exactly cover current database state."
    count = archived_payload["checkpoint_count"]
    return AttributionArchiveStatus(
        status=status_name,
        export_id=verified["export_id"],
        checkpoint_count=count,
        verified_at=_now(),
        deletion_protection_verified=status_name == "CURRENT" and count > 0,
        reason=reason,
    )


def _validate_archive_payload(payload: dict[str, Any], batch_id: str) -> None:
    if (
        set(payload) != {"batch_id", "checkpoint_count", "checkpoints"}
        or payload.get("batch_id") != batch_id
        or type(payload.get("checkpoint_count")) is not int
        or not isinstance(payload.get("checkpoints"), list)
        or payload["checkpoint_count"] != len(payload["checkpoints"])
    ):
        raise ArchiveUnverifiableError("External archive checkpoint manifest is malformed.")
    seen: set[str] = set()
    previous_log_id = ""
    for item in payload["checkpoints"]:
        if (
            not isinstance(item, dict)
            or set(item)
            != {
                "reconciliation_log_id",
                "event_count",
                "latest_entry_hash",
                "reconciliation_entry_hash",
                "latest_acted_at",
            }
            or not isinstance(item.get("reconciliation_log_id"), str)
            or item["reconciliation_log_id"] in seen
            or type(item.get("event_count")) is not int
            or item["event_count"] < 1
            or not isinstance(item.get("latest_entry_hash"), str)
            or not _SHA256_RE.fullmatch(item["latest_entry_hash"])
            or not isinstance(item.get("reconciliation_entry_hash"), str)
            or not _SHA256_RE.fullmatch(item["reconciliation_entry_hash"])
            or not isinstance(item.get("latest_acted_at"), str)
        ):
            raise ArchiveUnverifiableError("External archive checkpoint entry is malformed.")
        if item["reconciliation_log_id"] <= previous_log_id:
            raise ArchiveUnverifiableError("External archive checkpoint entries are not in canonical order.")
        try:
            acted_at = datetime.fromisoformat(item["latest_acted_at"].replace("Z", "+00:00"))
        except ValueError as exc:
            raise ArchiveUnverifiableError("External archive checkpoint timestamp is malformed.") from exc
        if acted_at.tzinfo is None:
            raise ArchiveUnverifiableError("External archive checkpoint timestamp must include a timezone.")
        previous_log_id = item["reconciliation_log_id"]
        seen.add(item["reconciliation_log_id"])


async def _compare_snapshots(
    session: AsyncSession,
    current: dict[str, Any],
    archived: dict[str, Any],
) -> str:
    _validate_archive_payload(archived, current["batch_id"])
    current_entries = {item["reconciliation_log_id"]: item for item in current["checkpoints"]}
    archived_entries = {item["reconciliation_log_id"]: item for item in archived["checkpoints"]}

    stale = False
    archived_heads_to_verify: list[tuple[str, int, str]] = []
    for log_id, old_entry in archived_entries.items():
        current_entry = current_entries.get(log_id)
        if current_entry is None or old_entry["event_count"] > current_entry["event_count"]:
            return "TAMPERED"
        archived_heads_to_verify.append((log_id, old_entry["event_count"], old_entry["latest_entry_hash"]))
        if old_entry["event_count"] < current_entry["event_count"]:
            stale = True
        elif (
            old_entry["latest_entry_hash"] != current_entry["latest_entry_hash"]
            or old_entry["reconciliation_entry_hash"] != current_entry["reconciliation_entry_hash"]
        ):
            return "TAMPERED"

    archived_heads: dict[tuple[str, int], str] = {}
    for start in range(0, len(archived_heads_to_verify), ARCHIVE_COMPARE_QUERY_CHUNK_SIZE):
        batch = archived_heads_to_verify[start : start + ARCHIVE_COMPARE_QUERY_CHUNK_SIZE]
        pairs = [(log_id, sequence) for log_id, sequence, _ in batch]
        rows = await session.execute(
            select(
                ReconciliationActorAttribution.reconciliation_log_id,
                ReconciliationActorAttribution.sequence,
                ReconciliationActorAttribution.entry_hash,
            ).where(
                tuple_(
                    ReconciliationActorAttribution.reconciliation_log_id,
                    ReconciliationActorAttribution.sequence,
                ).in_(pairs)
            )
        )
        archived_heads.update(
            ((row.reconciliation_log_id, row.sequence), row.entry_hash)
            for row in rows
        )
    for log_id, sequence, expected_hash in archived_heads_to_verify:
        if archived_heads.get((log_id, sequence)) != expected_hash:
            return "TAMPERED"
    if set(current_entries) - set(archived_entries):
        stale = True
    return "STALE" if stale else "CURRENT"


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def archive_status_dict(status: AttributionArchiveStatus) -> dict[str, Any]:
    return asdict(status)
