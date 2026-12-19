"""Export approved, non-revoked capabilities as a read-only snapshot (X-A05a).

No provider call, no credentials, no network. Writes a new file only (never
overwrites), with private permissions. A successful run uses one generation;
if writing fails afterwards, that generation stays unused.
"""
import argparse
import os
import sqlite3
from pathlib import Path

from scripts.capability_snapshot import SnapshotBusyError, SnapshotError, export_snapshot, serialize


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True, help="Existing persistent registry SQLite file")
    parser.add_argument("--nexus-commit", required=True, help="Full 40-hex KalivNexus commit the registry runs from")
    parser.add_argument("--output", type=Path, required=True, help="New snapshot file (must not exist)")
    parser.add_argument("--busy-timeout", type=float, default=5.0, help="Seconds to wait for a locked database")
    args = parser.parse_args(argv)
    if not args.database.is_file():
        parser.exit(1, "Registry database does not exist\n")
    try:
        snapshot = export_snapshot(str(args.database), nexus_commit=args.nexus_commit, busy_timeout=args.busy_timeout)
    except SnapshotBusyError as exc:
        parser.exit(2, f"Busy: {exc}\n")
    except (SnapshotError, sqlite3.Error) as exc:
        parser.exit(1, f"Export refused: {type(exc).__name__}: {exc}\n")
    try:
        fd = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as destination:
            destination.write(serialize(snapshot))
    except OSError as exc:
        parser.exit(1, f"Cannot write snapshot (generation {snapshot['generation']} unused): {type(exc).__name__}\n")
    print(f"generation={snapshot['generation']} capabilities={len(snapshot['capabilities'])} snapshot_sha256={snapshot['snapshot_sha256']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
