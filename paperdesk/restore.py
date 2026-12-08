"""Verify an exported snapshot and restore it to a new file."""

import argparse
import hashlib
import sqlite3
from contextlib import closing
from pathlib import Path


def restore(source, destination, expected_digest=None):
    source, destination = Path(source), Path(destination)
    if not source.is_file() or source.resolve() == destination.resolve():
        raise ValueError("Select an existing snapshot and a separate destination")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    if expected_digest and digest != expected_digest.lower():
        raise ValueError("Snapshot digest does not match")
    with destination.open("xb"):
        pass
    try:
        with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as snapshot:
            if snapshot.execute("pragma integrity_check").fetchone()[0] != "ok":
                raise ValueError("Snapshot integrity check failed")
            if snapshot.execute("select count(*) from account where id=1").fetchone()[0] != 1:
                raise ValueError("Snapshot has no paper account")
            with closing(sqlite3.connect(destination)) as output:
                snapshot.backup(output)
                if output.execute("pragma integrity_check").fetchone()[0] != "ok":
                    raise ValueError("Restored database integrity check failed")
    except BaseException:
        destination.unlink(missing_ok=True)
        raise
    return digest


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("snapshot", type=Path)
    cli.add_argument("destination", type=Path)
    cli.add_argument("--sha256")
    args = cli.parse_args()
    print(restore(args.snapshot, args.destination, args.sha256))


if __name__ == "__main__":
    main()
