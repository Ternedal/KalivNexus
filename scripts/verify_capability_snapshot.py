"""Verify a capability snapshot offline (invariants 1-5). Executes nothing.

A passing snapshot is internally consistent. It is not proof that Nexus made
it: in v0 the operator's import is the trust boundary.
"""
import argparse
from pathlib import Path

from scripts.capability_snapshot import SnapshotError, verify_snapshot


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    args = parser.parse_args(argv)
    try:
        snapshot = verify_snapshot(args.snapshot.read_bytes())
    except OSError as exc:
        parser.exit(1, f"Cannot read snapshot: {type(exc).__name__}\n")
    except SnapshotError as exc:
        parser.exit(1, f"REFUSED: {exc}\n")
    print(
        f"VALID source_id={snapshot['source_id']} generation={snapshot['generation']} "
        f"generated_at={snapshot['generated_at']} capabilities={len(snapshot['capabilities'])} "
        "(consistent; not proof of origin)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
