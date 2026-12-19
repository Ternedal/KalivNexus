"""Read-only capability snapshot: export from the persistent registry and verify (X-A05a).

A snapshot lists the capabilities that are approved in Nexus and not revoked,
so that ModelRig can show them as a catalog. It is data, never a tool list:
``execution`` is always ``"none"``, and nothing here calls a provider, touches
credentials or uses the network.

Trust model (docs/PROPOSAL_CAPABILITY_SNAPSHOT.md): the hashes prove internal
consistency, not who made the file. In v0 the operator's import is the trust
boundary. ``verify_snapshot`` checks invariants 1-5 of the proposal; rollback
and atomic state (invariants 6-7) belong to the importer in ModelRig.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Any, Callable

from scripts.validate_manifest import validate_manifest

FORMAT = "kaliv-nexus-capability-snapshot/v0"
REGISTRY = "persistent_registry"
MAX_BUSY_TIMEOUT = 60.0

_TOP_KEYS = {
    "format", "source_id", "generation", "generated_at", "execution",
    "source", "capabilities", "snapshot_sha256",
}
_SOURCE_KEYS = {"registry", "nexus_commit"}
_ENTRY_KEYS = {"capability_id", "lifecycle_status", "manifest_sha256", "manifest", "review"}
_REVIEW_KEYS = {"review_id", "decision", "reviewer", "manifest_sha256", "occurred_at"}
_SHA256 = re.compile(r"[0-9a-f]{64}")
_COMMIT = re.compile(r"[0-9a-f]{40}")
_GENERATED_AT = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")


class SnapshotError(ValueError):
    """The snapshot (or the registry state behind an export) is refused."""


class SnapshotBusyError(SnapshotError):
    """The registry database stayed locked past the busy timeout; nothing was exported."""


def canonical(value: Any) -> bytes:
    """The registry's own serializer, with non-finite numbers refused."""
    try:
        text = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    except ValueError as exc:
        raise SnapshotError("Non-finite number cannot be serialized") from exc
    return text.encode("utf-8")


def _sha256(value: Any) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


def serialize(snapshot: dict[str, Any]) -> bytes:
    """Bytes to write to disk: canonical JSON, no trailing newline."""
    return canonical(snapshot)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _ensure_source_table(db: sqlite3.Connection) -> None:
    db.execute("""CREATE TABLE IF NOT EXISTS snapshot_source (
        singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
        source_id TEXT NOT NULL,
        generation INTEGER NOT NULL CHECK(generation >= 0)
    )""")


def _latest_review(db: sqlite3.Connection, capability_id: str, manifest_sha256: str):
    """Highest review_id among reviews of exactly this manifest, or None."""
    return db.execute(
        "SELECT review_id, reviewer, decision, manifest_sha256, occurred_at FROM review_events "
        "WHERE capability_id=? AND manifest_sha256=? ORDER BY review_id DESC LIMIT 1",
        (capability_id, manifest_sha256),
    ).fetchone()


def _select_entries(db: sqlite3.Connection) -> list[dict[str, Any]]:
    entries = []
    rows = db.execute(
        "SELECT capability_id, manifest_json, manifest_sha256 FROM capabilities "
        "WHERE status='disabled' ORDER BY capability_id"
    ).fetchall()
    for capability_id, manifest_json, stored_sha256 in rows:
        review = _latest_review(db, capability_id, stored_sha256)
        if review is None or review[2] != "approved":
            continue
        # Fail closed on inconsistent registry state rather than export it.
        # The same strict parser as verify: a duplicate key must not be
        # silently normalised to its last value.
        try:
            manifest = _strict_loads(manifest_json)
        except (SnapshotError, json.JSONDecodeError) as exc:
            raise SnapshotError(f"Stored manifest is not strict JSON: {capability_id}") from exc
        if not isinstance(manifest, dict):
            raise SnapshotError(f"Stored manifest is not an object: {capability_id}")
        if _sha256(manifest) != stored_sha256:
            raise SnapshotError(f"Stored manifest hash mismatch: {capability_id}")
        if manifest.get("capability_id") != capability_id:
            raise SnapshotError(f"Stored manifest ID mismatch: {capability_id}")
        try:
            validate_manifest(manifest)
        except Exception as exc:
            raise SnapshotError(f"Stored manifest fails v0.1: {capability_id}") from exc
        review_id, reviewer, decision, review_sha256, occurred_at = review
        entries.append({
            "capability_id": capability_id,
            "lifecycle_status": "disabled",
            "manifest_sha256": stored_sha256,
            "manifest": manifest,
            "review": {
                "review_id": review_id,
                "decision": decision,
                "reviewer": reviewer,
                "manifest_sha256": review_sha256,
                "occurred_at": occurred_at,
            },
        })
    return entries


def export_snapshot(
    database: str,
    *,
    nexus_commit: str,
    busy_timeout: float = 5.0,
    clock: Callable[[], datetime] = _utc_now,
) -> dict[str, Any]:
    """Reserve the next generation and read the registry in one write transaction.

    ``BEGIN IMMEDIATE`` makes concurrent exports take turns, so no generation is
    issued twice, and a concurrent revoke or review lands wholly before or after
    this snapshot. Any error rolls the transaction back, so a failed export uses
    no generation. If the caller cannot write the file after this returns, that
    generation stays unused (gaps are allowed).
    """
    if not isinstance(nexus_commit, str) or not _COMMIT.fullmatch(nexus_commit):
        raise SnapshotError("nexus_commit must be a full lowercase 40-hex commit SHA")
    # NaN fails every comparison and inf is above the bound, so the range check also refuses them.
    if type(busy_timeout) not in (int, float) or not 0 <= busy_timeout <= MAX_BUSY_TIMEOUT:
        raise SnapshotError(f"busy_timeout must be a finite number of seconds in [0, {MAX_BUSY_TIMEOUT}]")
    connection = sqlite3.connect(database, timeout=busy_timeout, isolation_level=None)
    try:
        try:
            connection.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            raise SnapshotBusyError("Registry database is busy; try again") from exc
        try:
            _ensure_source_table(connection)
            row = connection.execute("SELECT source_id, generation FROM snapshot_source").fetchone()
            if row is None:
                source_id, generation = str(uuid.uuid4()), 1
                connection.execute(
                    "INSERT INTO snapshot_source (singleton, source_id, generation) VALUES (1, ?, ?)",
                    (source_id, generation),
                )
            else:
                source_id, generation = row[0], row[1] + 1
                connection.execute("UPDATE snapshot_source SET generation=? WHERE singleton=1", (generation,))
            snapshot = {
                "format": FORMAT,
                "source_id": source_id,
                "generation": generation,
                "generated_at": clock().astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "execution": "none",
                "source": {"registry": REGISTRY, "nexus_commit": nexus_commit},
                "capabilities": _select_entries(connection),
            }
            snapshot["snapshot_sha256"] = _sha256(snapshot)
            verify_snapshot(serialize(snapshot))  # never hand out what the verifier refuses
            connection.execute("COMMIT")
        except BaseException:
            connection.execute("ROLLBACK")
            raise
    finally:
        connection.close()
    return snapshot


def _refuse_constant(name: str):
    raise SnapshotError(f"Non-finite number is not JSON: {name}")


def _refuse_duplicates(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise SnapshotError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def _strict_loads(text: str) -> Any:
    """Parse JSON refusing duplicate keys and non-finite numbers (tokens and overflow)."""
    value = json.loads(text, object_pairs_hook=_refuse_duplicates, parse_constant=_refuse_constant)
    _check_finite(value)
    return value


def _check_finite(value: Any) -> None:
    # parse_constant does not see overflow: 1e400 parses as inf without it.
    if isinstance(value, float) and not math.isfinite(value):
        raise SnapshotError("Non-finite number (overflow) is not allowed")
    if isinstance(value, dict):
        for item in value.values():
            _check_finite(item)
    elif isinstance(value, list):
        for item in value:
            _check_finite(item)


def _exact_keys(obj: Any, keys: set[str], what: str) -> None:
    if not isinstance(obj, dict) or set(obj) != keys:
        raise SnapshotError(f"{what} must be an object with exactly the keys {sorted(keys)}")


def _positive_int(value: Any) -> bool:
    return type(value) is int and value >= 1  # bool is a subclass of int; refuse it


def _check_generated_at(value: Any) -> None:
    if not isinstance(value, str) or not _GENERATED_AT.fullmatch(value):
        raise SnapshotError("generated_at must be YYYY-MM-DDTHH:MM:SSZ")
    try:
        datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError as exc:
        raise SnapshotError("generated_at is not a valid UTC date and time") from exc


def _check_source_id(value: Any) -> None:
    try:
        canonical_form = str(uuid.UUID(value)) if isinstance(value, str) else None
    except ValueError:
        canonical_form = None
    if canonical_form is None or canonical_form != value:
        raise SnapshotError("source_id must be a canonical lowercase UUID")


def _check_entry(entry: Any) -> None:
    _exact_keys(entry, _ENTRY_KEYS, "capability entry")
    capability_id = entry["capability_id"]
    if not isinstance(capability_id, str) or not capability_id:
        raise SnapshotError("capability_id must be a non-empty string")
    manifest = entry["manifest"]
    if not isinstance(manifest, dict):
        raise SnapshotError(f"manifest must be an object: {capability_id}")
    try:
        validate_manifest(manifest)
    except Exception as exc:
        raise SnapshotError(f"manifest fails v0.1: {capability_id}") from exc
    if entry["manifest_sha256"] != _sha256(manifest):
        raise SnapshotError(f"manifest_sha256 does not match the manifest: {capability_id}")
    if manifest["capability_id"] != capability_id:
        raise SnapshotError(f"capability_id does not match manifest.capability_id: {capability_id}")
    if entry["lifecycle_status"] != "disabled":
        raise SnapshotError(f"lifecycle_status must be disabled: {capability_id}")
    review = entry["review"]
    _exact_keys(review, _REVIEW_KEYS, "review")
    if not _positive_int(review["review_id"]):
        raise SnapshotError(f"review_id must be a positive integer: {capability_id}")
    if review["decision"] != "approved":
        raise SnapshotError(f"review decision must be approved: {capability_id}")
    if not isinstance(review["reviewer"], str) or not review["reviewer"].strip():
        raise SnapshotError(f"reviewer must be a non-blank string: {capability_id}")
    if review["manifest_sha256"] != entry["manifest_sha256"]:
        raise SnapshotError(f"review is bound to another manifest: {capability_id}")
    if not isinstance(review["occurred_at"], str) or not review["occurred_at"]:
        raise SnapshotError(f"review occurred_at must be a non-empty string: {capability_id}")


def verify_snapshot(data: bytes) -> dict[str, Any]:
    """Check invariants 1-5 of the proposal. Returns the snapshot or raises SnapshotError.

    Stateless: rollback (invariant 6) and atomic state (invariant 7) need the
    importer's persisted state and are checked in ModelRig, not here.
    """
    if not isinstance(data, (bytes, bytearray)):
        raise SnapshotError("Snapshot must be bytes")
    try:
        text = bytes(data).decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SnapshotError("Snapshot is not UTF-8") from exc
    try:
        snapshot = _strict_loads(text)
    except json.JSONDecodeError as exc:
        raise SnapshotError("Snapshot is not valid JSON") from exc
    _exact_keys(snapshot, _TOP_KEYS, "snapshot")
    # Invariant 1: format and rollback fields.
    if snapshot["format"] != FORMAT:
        raise SnapshotError("Unknown snapshot format")
    _check_source_id(snapshot["source_id"])
    if not _positive_int(snapshot["generation"]):
        raise SnapshotError("generation must be an integer >= 1 (booleans refused)")
    _check_generated_at(snapshot["generated_at"])
    # Invariant 2: a contract. JSON yields plain str, so equality is exact.
    if snapshot["execution"] != "none":
        raise SnapshotError('execution must be exactly "none"')
    source = snapshot["source"]
    _exact_keys(source, _SOURCE_KEYS, "source")
    if source["registry"] != REGISTRY or not isinstance(source["nexus_commit"], str) or not _COMMIT.fullmatch(source["nexus_commit"]):
        raise SnapshotError("source must name persistent_registry and a full nexus_commit SHA")
    # Invariant 3: snapshot hash over the canonical JSON without this field.
    claimed = snapshot["snapshot_sha256"]
    if not isinstance(claimed, str) or not _SHA256.fullmatch(claimed):
        raise SnapshotError("snapshot_sha256 must be 64 lowercase hex")
    body = {key: value for key, value in snapshot.items() if key != "snapshot_sha256"}
    if _sha256(body) != claimed:
        raise SnapshotError("snapshot_sha256 does not match the snapshot")
    # Invariant 4: unique, sorted capability IDs.
    capabilities = snapshot["capabilities"]
    if not isinstance(capabilities, list):
        raise SnapshotError("capabilities must be a list")
    for entry in capabilities:
        _check_entry(entry)  # invariant 5
    identifiers = [entry["capability_id"] for entry in capabilities]
    if any(a >= b for a, b in zip(identifiers, identifiers[1:])):
        raise SnapshotError("capability IDs must be unique and sorted")
    return snapshot
