"""Reconcile the two legacy schema-84 layouts on a stopped private source copy."""

from __future__ import annotations

import argparse
import os
from contextlib import closing
from importlib import resources
import re
import sqlite3
import stat
from pathlib import Path


def prepare(source: Path) -> bool:
    source = source.absolute()
    parent = source.parent
    if (
        source.name != "source.sqlite3"
        or source.resolve() != source
        or not stat.S_ISREG(source.stat().st_mode)
        or stat.S_IMODE(source.stat().st_mode) != 0o600
        or stat.S_IMODE(parent.stat().st_mode) != 0o700
        or source.stat().st_uid != os.getuid()
        or parent.stat().st_uid != os.getuid()
        or source.stat().st_nlink != 1
        or any((path / ".git").exists() for path in (parent, *parent.parents))
    ):
        raise ValueError("An owner-only stopped source.sqlite3 copy outside Git is required.")
    with closing(sqlite3.connect(source.as_uri() + "?mode=rw", uri=True, isolation_level=None)) as conn:
        current = conn.execute("PRAGMA user_version").fetchone()[0]
        if current != 84:
            return False
        has_storage = conn.execute(
            "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='wiki_storage'"
        ).fetchone()
        if has_storage:
            return False
        coordination = conn.execute(
            """SELECT type, "notnull", dflt_value
               FROM pragma_table_info('items') WHERE name='coordination_only'"""
        ).fetchone()
        if coordination != ("INTEGER", 1, "0"):
            raise ValueError("The schema-84 source layout is not recognized.")
        migration = resources.files("betonning.migrations").joinpath("084_local_wiki.sql").read_text(
            encoding="utf-8"
        )
        migration = re.sub(r"(?im)^\s*(?:BEGIN IMMEDIATE|COMMIT);[^\S\n]*$", "", migration)
        conn.create_function("legacy_wiki_configured", 0, lambda: True)
        conn.executescript(f"BEGIN IMMEDIATE;\n{migration}\nCOMMIT;")
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    try:
        changed = prepare(parser.parse_args().source)
    except (OSError, sqlite3.Error, ValueError):
        parser.exit(1, "Could not reconcile the private source copy. Keep the original unchanged.\n")
    print("Schema-84 source layout reconciled." if changed else "No schema-84 bridge was required.")


if __name__ == "__main__":
    main()
