"""The version of the data an install already has, read without changing it."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

from infra.migration_plan import (
    DATA_TOO_OLD, DATA_UNCHANGED, TERMINAL_NEXT_STEP, DataTooOldError, refuse_data_too_old,
)

#: Exit status of :func:`update_check_main` when the data is too old, with the message printed.
TOO_OLD = 3


def stored_data_version(database: Path) -> int | None:
    """The database's committed version, or ``None`` when there is no file or it holds nothing yet.

    Read through SQLite, never the file header: while a service has the database open, the
    committed version can still sit in the WAL. Raises ``sqlite3.Error`` or ``OSError`` when
    it can't be read.
    """
    if not database.exists():
        return None
    with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True, timeout=10)) as connection:
        version = int(connection.execute("PRAGMA user_version").fetchone()[0])
        if version == 0 and connection.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone() is None:
            return None
    return version


def data_too_old(version: int | None) -> bool:
    """Whether this build has no way to upgrade data at ``version`` because it is too old."""
    from infra.database_migrations import MIGRATIONS
    from infra.schema import SCHEMA_VERSION

    if version is None:
        return False
    try:
        refuse_data_too_old(version, SCHEMA_VERSION, MIGRATIONS)
    except DataTooOldError:
        return True
    return False


def update_check_main(state_root: str) -> int:
    """Entry for the terminal updater, before it stops anything. Exit 0 go on, 3 data too old."""
    from infra.platform_paths import runtime_db_paths

    if not data_too_old(stored_data_version(runtime_db_paths(Path(state_root).resolve())[0])):
        return 0
    print(
        f"{DATA_TOO_OLD} {DATA_UNCHANGED} Do this now, before CORSIA restarts: "
        f"{TERMINAL_NEXT_STEP[0].lower()}{TERMINAL_NEXT_STEP[1:]}"
    )
    return TOO_OLD
