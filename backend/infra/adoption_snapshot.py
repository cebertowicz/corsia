"""Snapshot and restore an adopted state root around the app's first start."""

from __future__ import annotations

import json
import logging
import os
import shutil
import sqlite3
import stat
import sys
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from automation.restart_rule import parse, row_is_active
from infra.data_version import data_too_old, stored_data_version
from infra.database import write_transaction
from infra.database_migrations import backup_room, pre_migration_backups
from infra.fs_durability import fsync_directory, fsync_file
from infra.ignored_environment import IGNORED_VARIABLES
from infra.migration_plan import APP_TAKEOVER_NEXT_STEP, DATA_TOO_OLD, UPGRADING_RELEASE
from infra.sqlite_clone import CloneInconsistent, CloneUnsupported, clone_database

log = logging.getLogger(__name__)

#: Exit status of :func:`preflight_main` when adoption is refused with a message
#: that is safe to show; any other failure is not forwarded.
REFUSED = 3
#: Exit status when the source is partway through restarting itself: the app waits
#: for that to settle instead of showing a refusal.
RESTARTING = 4
#: Exit status when the source's data is from a newer schema than this backend opens: the app
#: says so in its own words, so nothing is printed for it to show.
DATA_NEWER = 5
#: Exit status when the source's data is too old for this backend to upgrade: the printed JSON holds
#: the message to show and the release that still upgrades it.
DATA_OLDER = 6


class AdoptionRefused(Exception):
    """Adoption cannot start. The text names keys and byte counts, never a value."""


class AdoptionDataNewer(AdoptionRefused):
    """The database's schema is newer than this backend's own ``SCHEMA_VERSION``."""


class AdoptionDataOlder(AdoptionRefused):
    """The database is older than the first upgrade step this backend has."""


class AdoptionRestarting(AdoptionRefused):
    """The source install is restarting itself; asking again once it settles may succeed."""


def _copy_entry(source: Path, destination: Path) -> None:
    """Copy one state entry as it is: a link stays a link, so a restore puts back the exact links."""
    if source.is_symlink():
        os.symlink(os.readlink(source), destination)
    elif source.is_dir():
        shutil.copytree(source, destination, symlinks=True, copy_function=shutil.copy2)
    else:
        shutil.copy2(source, destination)


def _flush_copy(copied: Path) -> None:
    """Flush one copied entry to disk: each regular file under it, then each folder after its contents.

    ``shutil`` copies never fsync. A link is an entry of its folder and is flushed with it.
    """
    if copied.is_symlink():
        return
    if copied.is_file():
        fsync_file(copied)
        return
    if not copied.is_dir():
        return  # a FIFO or socket: opening one to flush it could block
    for folder, _, names in os.walk(copied, topdown=False):
        for name in names:
            entry = Path(folder) / name
            if entry.is_file() and not entry.is_symlink():
                fsync_file(entry)
        fsync_directory(Path(folder))


def _entry_size(path: Path) -> int:
    """Bytes a regular file holds; 0 for a link, a folder, or a file that has just gone."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return 0  # the old service is still running and removes temp and log files
    return info.st_size if stat.S_ISREG(info.st_mode) else 0


def _snapshot_size(state_root: Path) -> int:
    """What the snapshot will copy, excluding migration backups the restore leaves in place."""
    protected = set(pre_migration_backups(state_root / "corsia.db"))
    total = 0
    for top in state_root.iterdir():
        if top.name == "backups" or top in protected:
            continue
        total += _entry_size(top)
        if top.is_dir() and not top.is_symlink():
            for directory, _, names in os.walk(top):
                total += sum(_entry_size(Path(directory) / name) for name in names)
    return total


def _prune_earlier_snapshots(backups: Path) -> None:
    """Keep only the newest earlier adoption snapshot.

    Migration retention never touches ``adopt-*``, so each attempt would add a
    full copy for good. The newest earlier one stays as a safety net, and the
    snapshot a finished adoption wrote is never removed by that adoption.
    """
    earlier = sorted(
        (path for path in backups.glob("adopt-*") if path.is_dir() and not path.is_symlink()),
        key=lambda path: (path.stat().st_mtime, path.name),
    )
    for path in earlier[:-1]:
        shutil.rmtree(path, ignore_errors=True)


def stored_key_names(state_root: Path) -> set[str]:
    """Names of the key store entries that hold a value. Names only: no value is returned or logged."""
    state_root = Path(state_root)
    database = state_root / "corsia.db"
    try:
        with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)) as connection:
            rows = connection.execute(
                "SELECT name, value_ref FROM key_store_entries WHERE value_ref IS NOT NULL"
            ).fetchall()
    except sqlite3.OperationalError as error:
        if "no such table" not in str(error):
            raise AdoptionRefused("The key store could not be read.") from None
        return set()  # no key store table yet: nothing is stored
    try:
        values = json.loads((state_root / "keys" / "values.json").read_bytes())
    except FileNotFoundError:
        return set()
    except ValueError:
        raise AdoptionRefused("The key store file could not be read.") from None
    if not isinstance(values, dict):
        raise AdoptionRefused("The key store file could not be read.")
    return {name for name, ref in rows if isinstance(values.get(ref), str) and values[ref]}


def restart_in_flight_age(state_root: Path) -> float | None:
    """Seconds since the youngest in-flight restart request began, or ``None`` when there is none.

    A read-only look. Which rows count as in flight is the backend's own rule
    (``automation.restart_rule``), so the app never reports a restart the source itself would
    not. The youngest such row decides, because any young row may be a live drain; a row whose
    time cannot be read counts as just begun, so it is waited for and never bounced.
    """
    database = Path(state_root) / "corsia.db"
    try:
        with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)) as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                "SELECT * FROM self_restart_requests WHERE status = 'in_flight'"
            ).fetchall()
    except sqlite3.OperationalError as error:
        if "no such table" not in str(error):
            raise AdoptionRefused("The restart state could not be read.") from None
        return None  # an install that never restarted itself has no such table
    now = datetime.now(UTC)
    ages = []
    for row in rows:
        if not row_is_active(row, now=now):
            continue
        began = parse(row["requested_at"])
        ages.append(0.0 if began is None else max(0.0, (now - began).total_seconds()))
    return min(ages) if ages else None


def restart_in_flight(state_root: Path) -> bool:
    """Whether the source install is partway through restarting itself (a read-only look)."""
    return restart_in_flight_age(state_root) is not None


def check_adoption_preflight(state_root: Path, variables: list[str]) -> None:
    """Refuse, before the old service drains, what would fail after it has stopped.

    Every key variable CORSIA ever imported from the environment must already be
    stored under its entry; the missing ones are named. The disk must hold the
    snapshot (the state root's size outside ``backups/``) and keep its reserve.
    """
    state_root = Path(state_root).resolve()
    from infra.schema import SCHEMA_VERSION

    try:
        found = stored_data_version(state_root / "corsia.db")
    except (OSError, sqlite3.Error):
        raise AdoptionRefused("CORSIA couldn’t read your existing data. Choose Retry.") from None
    if found is not None and found > SCHEMA_VERSION:
        raise AdoptionDataNewer("The existing data is newer than this app.")
    if data_too_old(found):
        raise AdoptionDataOlder(f"{DATA_TOO_OLD} {APP_TAKEOVER_NEXT_STEP}")
    present = set(variables)
    wanted = {variable: entry for entry, variable in IGNORED_VARIABLES.items() if variable in present}
    stored = stored_key_names(state_root)
    missing = sorted(variable for variable, entry in wanted.items() if entry not in stored)
    if missing:
        raise AdoptionRefused(
            "These provider keys aren’t stored in CORSIA yet: "
            f"{', '.join(missing)}. Add them in CORSIA › Settings › Credentials, then choose Retry."
        )
    if restart_in_flight(state_root):
        raise AdoptionRestarting(
            "Your existing CORSIA is restarting itself. Wait a minute, then choose Retry."
        )
    needed = _snapshot_size(state_root)
    # The snapshot takes ``needed``; the packaged backend's own pre-migration
    # backup then needs the shared room calculation on top, so both must fit
    # before the old service is stopped.
    required, available = backup_room(state_root / "corsia.db")
    free = shutil.disk_usage(state_root).free
    if free < needed:
        # ``required`` is less the old pre-migration backups the migration prunes later,
        # so the snapshot itself must also fit in what is free now.
        raise AdoptionRefused(
            f"The backup needs {needed / 1e9:.1f} GB and this disk has {free / 1e9:.1f} GB free now. "
            "Free up space, then choose Retry."
        )
    if available < needed + required:
        raise AdoptionRefused(
            f"The backup needs {(needed + required) / 1e9:.1f} GB free and this disk has "
            f"{available / 1e9:.1f} GB. Free up space, then choose Retry."
        )


def preflight_main(arguments: list[str]) -> int:
    """Entry for the app: ``[state_root, *key_variable_names]``. Exit 0 ready, 3 refused, 4 restarting, 5 data newer, 6 data too old."""
    try:
        check_adoption_preflight(Path(arguments[0]), arguments[1:])
    except AdoptionRestarting as restarting:
        print(restarting, file=sys.stderr)
        return RESTARTING
    except AdoptionDataNewer:
        return DATA_NEWER
    except AdoptionDataOlder as refusal:
        print(json.dumps({"message": str(refusal), "release": UPGRADING_RELEASE}), file=sys.stderr)
        return DATA_OLDER
    except AdoptionRefused as refusal:
        print(refusal, file=sys.stderr)
        return REFUSED
    return 0


def create_adoption_snapshot(state_root: Path) -> Path:
    """Snapshot an adopted state root before a newer app can migrate it.

    The snapshot deliberately lives under ``backups/adopt-*``: database
    migration retention only examines sibling pre-migration files and cannot
    prune this transaction's recovery point. SQLite owns the database copy;
    every other state entry except older backups is copied with its mode.
    Every copied file and folder, and the snapshot's own entry, is flushed to
    disk before this returns.
    """
    state_root = Path(state_root).resolve()
    database = state_root / "corsia.db"
    if not database.is_file():
        raise FileNotFoundError(f"missing CORSIA database at {database}")
    backups = state_root / "backups"
    if backups.is_dir():
        _prune_earlier_snapshots(backups)
    snapshot = backups / (
        f"adopt-{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}-{uuid4().hex}"
    )
    snapshot.mkdir(parents=True, mode=0o700)
    try:
        snapshot.chmod(0o700)
        database_copy = snapshot / "corsia.db"
        with closing(sqlite3.connect(database)) as live, closing(sqlite3.connect(database_copy)) as copy:
            live.backup(copy)
        database_copy.chmod(database.stat().st_mode & 0o777)
        fsync_file(database_copy)

        files = snapshot / "files"
        files.mkdir(mode=0o700)
        files.chmod(0o700)
        protected = set(pre_migration_backups(database))
        for entry in state_root.iterdir():
            if entry.name in {"backups", "corsia.db", "corsia.db-wal", "corsia.db-shm"} or entry in protected:
                continue
            _copy_entry(entry, files / entry.name)
        _flush_copy(files)
        fsync_directory(snapshot)
        fsync_directory(backups)
        fsync_directory(state_root)  # backups/ may have just been created
    except BaseException:
        # Retention skips backups/, so a partial copy would sit there for good
        # and hold the space the restarted old service needs.
        shutil.rmtree(snapshot, ignore_errors=True)
        raise
    return snapshot


def _put_back_database(saved: Path, target: Path) -> None:
    """Write the snapshot's database to the new file ``target``, as a clone where the disk can.

    A pre-migration backup the restore keeps can be a clone of the database just deleted. That
    deletion then freed almost nothing, so a page copy would need room for one more whole
    database, with the live one already gone. A clone needs almost none.

    The app runs this in a child process with no logging set up, where only a warning reaches
    stderr, which the app copies into its own log.
    """
    try:
        with closing(sqlite3.connect(saved, isolation_level=None)) as held:
            version = int(held.execute("PRAGMA user_version").fetchone()[0])
            with write_transaction(held, scope="adoption_restore"):  # the clone needs its source's write lock
                clone_database(saved, target, expected_user_version=version)
        return
    except (CloneUnsupported, CloneInconsistent, OSError, sqlite3.Error):
        log.warning("Adoption restore could not clone %s; copying pages", saved, exc_info=True)
    with closing(sqlite3.connect(saved)) as source, closing(sqlite3.connect(target)) as copy:
        source.backup(copy)


def restore_adoption_snapshot(state_root: Path, snapshot: Path) -> None:
    """Restore the full state-root snapshot after the app service is stopped.

    The restored database, every restored file and folder, and the state root's
    entries are flushed to disk once everything is back in place.
    """
    state_root = Path(state_root).resolve()
    snapshot = Path(snapshot).resolve()
    database_copy = snapshot / "corsia.db"
    files = snapshot / "files"
    if not database_copy.is_file() or not files.is_dir():
        raise ValueError("adoption snapshot is incomplete")
    for name in ("corsia.db-wal", "corsia.db-shm"):
        (state_root / name).unlink(missing_ok=True)
    protected = set(pre_migration_backups(state_root / "corsia.db"))
    for entry in state_root.iterdir():
        if entry.name == "backups" or entry in protected:
            continue
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry)
        else:
            entry.unlink()
    restoring = state_root / ".corsia.db.adoption-restore"
    restoring.unlink(missing_ok=True)
    try:
        _put_back_database(database_copy, restoring)
        restoring.chmod(database_copy.stat().st_mode & 0o777)
        fsync_file(restoring)
    except BaseException:
        # A failed restore must not leave its half-written temp database behind.
        restoring.unlink(missing_ok=True)
        raise
    os.replace(restoring, state_root / "corsia.db")
    for entry in files.iterdir():
        restored = state_root / entry.name
        _copy_entry(entry, restored)
        _flush_copy(restored)
    fsync_directory(state_root)
