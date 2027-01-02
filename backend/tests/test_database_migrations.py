"""The migration runner's safety properties, proven rather than asserted.

Each test here corresponds to a way an unattended startup migration can
destroy a production database. The rollback tests in particular exist because
Python's ``sqlite3`` autocommits DDL: the naive ``with conn:`` shape silently
leaves a half-migrated database behind, which is only discovered later.
"""

from __future__ import annotations

import hashlib
import sqlite3
import threading
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from infra import database_migrations as migrations, sqlite_clone
from infra.database_migrations import (
    MIGRATIONS,
    MigrationError,
    migrate_to_current,
)


@pytest.fixture
def ladder():
    """Register migration steps for one test and restore the real ladder."""
    original = dict(MIGRATIONS)
    MIGRATIONS.clear()
    yield MIGRATIONS
    MIGRATIONS.clear()
    MIGRATIONS.update(original)


def _database(tmp_path: Path, version: int) -> Path:
    """A small populated database at ``version``, with a foreign key to break."""
    path = tmp_path / "test.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE parent (id INTEGER PRIMARY KEY, label TEXT);
        CREATE TABLE child (
            id INTEGER PRIMARY KEY,
            parent_id INTEGER NOT NULL REFERENCES parent(id)
        );
        INSERT INTO parent (id, label) VALUES (1, 'kept');
        INSERT INTO child (id, parent_id) VALUES (10, 1);
        """
    )
    conn.execute(f"PRAGMA user_version={version}")
    conn.commit()
    conn.close()
    return path


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _backups(tmp_path: Path) -> list[Path]:
    return sorted(tmp_path.glob("*.pre-migration-*.bak"))


def test_failed_migration_leaves_the_database_byte_identical(tmp_path, ladder):
    """The whole point: a step that fails mid-ladder must undo its own DDL.

    Under the naive ``with conn:`` shape this test fails — the table created
    before the raise survives, because sqlite3 autocommits DDL.
    """
    def creates_then_fails(conn: sqlite3.Connection) -> None:
        conn.execute("CREATE TABLE half_migrated (x)")
        conn.execute("INSERT INTO parent (id, label) VALUES (2, 'added')")
        raise RuntimeError("step exploded")

    ladder[1] = creates_then_fails
    path = _database(tmp_path, 1)
    before = _digest(path)

    conn = sqlite3.connect(path)
    try:
        with pytest.raises(MigrationError, match="rolled back, database unchanged"):
            migrate_to_current(conn, 2)
        tables = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert "half_migrated" not in tables
        assert conn.execute("SELECT count(*) FROM parent").fetchone()[0] == 1
        assert int(conn.execute("PRAGMA user_version").fetchone()[0]) == 1
    finally:
        conn.close()

    assert _digest(path) == before


def test_a_migration_that_breaks_referential_integrity_is_rolled_back(tmp_path, ladder):
    """Validation runs inside the transaction, so a bad step never commits."""
    def orphans_a_child(conn: sqlite3.Connection) -> None:
        conn.execute("DELETE FROM parent WHERE id=1")

    ladder[1] = orphans_a_child
    path = _database(tmp_path, 1)
    before = _digest(path)

    conn = sqlite3.connect(path)
    try:
        with pytest.raises(MigrationError, match="foreign_key_check failed"):
            migrate_to_current(conn, 2)
        assert conn.execute("SELECT count(*) FROM parent").fetchone()[0] == 1
    finally:
        conn.close()

    assert _digest(path) == before


class CountingConnection(sqlite3.Connection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.whole_fk_checks = 0

    def execute(self, sql, *args, **kwargs):
        if sql.strip().lower() == "pragma foreign_key_check":
            self.whole_fk_checks += 1
        return super().execute(sql, *args, **kwargs)


@pytest.mark.parametrize("statements,whole_scans", [
    (["CREATE TABLE added (id INTEGER)", "CREATE INDEX added_id ON added(id)"], 1),
    (["CREATE INDEX parent_label ON parent(label)"], 1),
    (["CREATE TABLE added (id INTEGER)", "INSERT INTO added VALUES (1)"], 1),
    (["ALTER TABLE parent ADD COLUMN added TEXT"], 1),
    (["CREATE TRIGGER extra AFTER INSERT ON parent BEGIN DELETE FROM child; END",
      "INSERT INTO parent VALUES (2, 'triggered')"], 1),
])
def test_unmarked_step_uses_whole_database_check(tmp_path, ladder, statements, whole_scans):
    def step(conn):
        for statement in statements:
            conn.execute(statement)

    ladder[1] = step
    path = _database(tmp_path, 1)
    with closing(sqlite3.connect(path, factory=CountingConnection)) as conn:
        assert migrate_to_current(conn, 2).migrated
        assert conn.whole_fk_checks == whole_scans


def test_marked_step_checks_no_whole_database(tmp_path, ladder, caplog):
    from infra.migration_208_to_209_saved_login_fill_audit import migrate_208_to_209

    ladder[208] = migrate_208_to_209
    path = _database(tmp_path, 208)
    _add_untouched_orphan(path)
    with closing(sqlite3.connect(path, factory=CountingConnection)) as conn:
        with caplog.at_level("WARNING", logger="infra.database_migrations"):
            assert migrate_to_current(conn, 209).migrated
        assert conn.whole_fk_checks == 0
    assert not [record for record in caplog.records if "predate it" in record.getMessage()]


def test_unmarked_step_in_ladder_forces_whole_check(tmp_path, ladder):
    from infra.migration_208_to_209_saved_login_fill_audit import migrate_208_to_209

    ladder[207] = lambda conn: conn.execute("CREATE INDEX parent_label ON parent(label)")
    ladder[208] = migrate_208_to_209
    path = _database(tmp_path, 207)
    with closing(sqlite3.connect(path, factory=CountingConnection)) as conn:
        assert migrate_to_current(conn, 209).migrated
        assert conn.whole_fk_checks == 1


def test_drop_and_recreate_same_table_still_rejects_orphans(tmp_path, ladder):
    """DROP may reuse the same root page and isn't counted by total_changes."""
    def step(conn):
        ddl = conn.execute("SELECT sql FROM sqlite_schema WHERE name='parent'").fetchone()[0]
        conn.execute("DROP TABLE parent")
        conn.execute(ddl)

    ladder[1] = step
    path = _database(tmp_path, 1)
    before = _digest(path)
    with closing(sqlite3.connect(path, factory=CountingConnection)) as conn:
        with pytest.raises(MigrationError, match="foreign_key_check failed"):
            migrate_to_current(conn, 2)
        assert conn.whole_fk_checks == 1
    assert _digest(path) == before


def test_new_table_with_a_broken_reference_rolls_back(tmp_path, ladder):
    """A violation in a table absent from the backup is new, not a read error."""
    def add_broken_child(conn):
        conn.execute("CREATE TABLE new_child (id INTEGER REFERENCES parent(id))")
        conn.execute("INSERT INTO new_child VALUES (99)")

    ladder[1] = add_broken_child
    path = _database(tmp_path, 1)
    with closing(sqlite3.connect(path)) as conn:
        with pytest.raises(MigrationError, match="foreign_key_check failed"):
            migrate_to_current(conn, 2)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
        assert conn.execute("SELECT name FROM sqlite_schema WHERE name='new_child'").fetchone() is None


def test_in_memory_database_keeps_old_orphan_but_rejects_new_one(ladder):
    """With no backup the existing pre/post comparison still protects memory DBs."""
    conn = sqlite3.connect(":memory:", factory=CountingConnection)
    try:
        conn.executescript("""
            CREATE TABLE parent (id INTEGER PRIMARY KEY);
            CREATE TABLE child (id INTEGER PRIMARY KEY, parent_id INTEGER REFERENCES parent(id));
            INSERT INTO child VALUES (1, 99);
            PRAGMA user_version=1;
        """)
        ladder[1] = lambda db: db.execute("INSERT INTO child VALUES (2, 98)")
        with pytest.raises(MigrationError, match="foreign_key_check failed"):
            migrate_to_current(conn, 2)
        assert conn.execute("SELECT id FROM child").fetchall() == [(1,)]
        assert conn.whole_fk_checks == 2
        ladder[1] = lambda db: db.execute("CREATE TABLE added (id INTEGER)")
        assert migrate_to_current(conn, 2).migrated
        assert conn.whole_fk_checks == 4  # no backup: both comparisons remain
    finally:
        conn.close()


def test_marked_in_memory_step_keeps_pre_and_post_checks(ladder):
    from infra.migration_208_to_209_saved_login_fill_audit import migrate_208_to_209

    ladder[208] = migrate_208_to_209
    with closing(sqlite3.connect(":memory:", factory=CountingConnection)) as conn:
        conn.executescript("""
            CREATE TABLE parent (id INTEGER PRIMARY KEY);
            CREATE TABLE child (id INTEGER REFERENCES parent(id));
            INSERT INTO child VALUES (99);
            PRAGMA user_version=208;
        """)
        assert migrate_to_current(conn, 209).migrated
        assert conn.whole_fk_checks == 2


def _add_untouched_orphan(path: Path) -> None:
    """An orphan the migration never touches: it was already in the database."""
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE other_parent (id INTEGER PRIMARY KEY);
        CREATE TABLE other_child (
            id INTEGER PRIMARY KEY,
            other_parent_id INTEGER REFERENCES other_parent(id)
        );
        INSERT INTO other_child (id, other_parent_id) VALUES (5, 99);
        """
    )
    conn.commit()
    conn.close()


def test_an_orphan_the_migration_did_not_create_does_not_block_it(
    tmp_path, ladder, caplog
):
    """A pre-existing orphan in an untouched table no longer rolls back updates."""
    from infra.migration_208_to_209_saved_login_fill_audit import migrate_208_to_209
    ladder[208] = migrate_208_to_209
    path = _database(tmp_path, 208)
    _add_untouched_orphan(path)

    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        with caplog.at_level("WARNING", logger="infra.database_migrations"):
            assert migrate_to_current(conn, 209).migrated
        assert int(conn.execute("PRAGMA user_version").fetchone()[0]) == 209
        # The old orphan is kept as it was; the migration does not repair data.
        assert [tuple(row) for row in conn.execute("PRAGMA foreign_key_check")] == [
            ("other_child", 5, "other_parent", 0)
        ]
        assert not [r for r in caplog.records if "predate it" in r.getMessage()]
    finally:
        conn.close()


def _add_209_schema(path):
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript("""
            CREATE TABLE plans (id TEXT);
            CREATE TABLE plan_nodes (plan_id TEXT, assignee TEXT, kind TEXT, state TEXT, archived_at TEXT);
            CREATE TABLE artifact_identities (metadata TEXT, state TEXT);
        """)
        conn.commit()


def _register_209_and_210(ladder):
    from infra.migration_209_to_210_later_reviewed_at import migrate_209_to_210
    from infra.migration_210_to_211_queue_read_indexes import migrate_210_to_211
    ladder.update({209: migrate_209_to_210, 210: migrate_210_to_211})


def test_209_to_211_preserves_old_orphan_without_whole_scan(tmp_path, ladder):
    _register_209_and_210(ladder)
    path = _database(tmp_path, 209)
    _add_209_schema(path)
    _add_untouched_orphan(path)
    with closing(sqlite3.connect(path, factory=CountingConnection)) as conn:
        assert migrate_to_current(conn, 211).migrated
        assert conn.whole_fk_checks == 0
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == [
            ("other_child", 5, "other_parent", 0)
        ]
        assert "later_reviewed_at" in {r[1] for r in conn.execute("PRAGMA table_info(plans)")}


@pytest.mark.parametrize("breaks_fk", [False, True])
def test_mixed_additive_and_nonadditive_steps_take_full_path(tmp_path, ladder, breaks_fk, monkeypatch):
    from infra import database_migrations
    from infra.migration_211_to_212_activity_draft_ack import migrate_211_to_212

    _register_209_and_210(ladder)
    # Model 215 as a future nonadditive step for this synthetic ladder.
    monkeypatch.setattr(database_migrations, 'ADDITIVE_STEPS', database_migrations.ADDITIVE_STEPS - {215})
    ladder[211] = migrate_211_to_212
    from infra.migration_212_to_213_saved_item_fill_audit import migrate_212_to_213
    ladder[212] = migrate_212_to_213
    from infra.migration_213_to_214_script_item_audit import migrate_213_to_214
    ladder[213] = migrate_213_to_214
    from infra.migration_214_to_215_host_command_items import migrate_214_to_215
    ladder[214] = migrate_214_to_215
    ladder[215] = lambda conn: conn.execute(
        "DELETE FROM parent WHERE id=1" if breaks_fk else "INSERT INTO parent VALUES (2, 'new')"
    )
    path = _database(tmp_path, 209)
    _add_209_schema(path)
    _add_untouched_orphan(path)
    with closing(sqlite3.connect(path, factory=CountingConnection)) as conn:
        if breaks_fk:
            with pytest.raises(MigrationError, match="foreign_key_check failed"):
                migrate_to_current(conn, 216)
            assert conn.execute("PRAGMA user_version").fetchone()[0] == 209
        else:
            assert migrate_to_current(conn, 216).migrated
        assert conn.whole_fk_checks == 1


def test_old_orphan_is_logged_during_data_migration(tmp_path, ladder, caplog):
    path = _database(tmp_path, 1)
    _add_untouched_orphan(path)
    ladder[1] = lambda conn: conn.execute("INSERT INTO parent VALUES (2, 'new')")
    with closing(sqlite3.connect(path, factory=CountingConnection)) as conn:
        conn.row_factory = sqlite3.Row
        with caplog.at_level("WARNING", logger="infra.database_migrations"):
            assert migrate_to_current(conn, 2).migrated
        assert conn.whole_fk_checks == 1
    kept = [r.getMessage() for r in caplog.records if "predate it" in r.getMessage()]
    assert len(kept) == 1
    assert "('other_child', 5, 'other_parent', 0)" in kept[0]
    assert "sqlite3.Row" not in kept[0]


def test_an_orphan_the_migration_creates_still_fails_beside_an_old_one(tmp_path, ladder):
    """A pre-existing orphan elsewhere does not hide one the migration makes."""
    def orphans_a_child(conn: sqlite3.Connection) -> None:
        conn.execute("DELETE FROM parent WHERE id=1")

    ladder[1] = orphans_a_child
    path = _database(tmp_path, 1)
    _add_untouched_orphan(path)
    before = _digest(path)

    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        with pytest.raises(MigrationError) as raised:
            migrate_to_current(conn, 2)
        message = str(raised.value.__cause__)
        assert "foreign_key_check failed" in message
        assert "('child', 10, 'parent', 0)" in message
        assert "sqlite3.Row" not in message
        assert "other_child" not in message
    finally:
        conn.close()

    assert _digest(path) == before


def test_a_new_orphan_in_a_without_rowid_table_is_not_hidden_by_an_old_one(
    tmp_path, ladder
):
    """WITHOUT ROWID orphans all report rowid NULL; the count still tells."""
    path = _database(tmp_path, 1)
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE tag (
            name TEXT PRIMARY KEY,
            parent_id INTEGER REFERENCES parent(id)
        ) WITHOUT ROWID;
        INSERT INTO tag (name, parent_id) VALUES ('old', 99);
        """
    )
    conn.commit()
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == [("tag", None, "parent", 0)]
    conn.close()

    ladder[1] = lambda conn: conn.execute(
        "INSERT INTO tag (name, parent_id) VALUES ('new', 98)"
    )
    before = _digest(path)

    conn = sqlite3.connect(path)
    try:
        with pytest.raises(MigrationError, match="foreign_key_check failed"):
            migrate_to_current(conn, 2)
    finally:
        conn.close()

    assert _digest(path) == before


def _rebuild_parent(keep: str):
    """The ladder's rebuild shape: create X_new, copy, drop X, rename X_new to X."""
    def step(conn: sqlite3.Connection) -> None:
        conn.execute("CREATE TABLE parent_new (id INTEGER PRIMARY KEY, label TEXT)")
        conn.execute(f"INSERT INTO parent_new SELECT * FROM parent WHERE {keep}")
        conn.execute("DROP TABLE parent")
        conn.execute("ALTER TABLE parent_new RENAME TO parent")

    return step


def _add_old_child_orphan(path: Path) -> None:
    """An orphan already in the referencing table before the parent is rebuilt."""
    conn = sqlite3.connect(path)
    conn.execute("INSERT INTO child (id, parent_id) VALUES (11, 7)")
    conn.commit()
    conn.close()


def test_a_rebuilt_table_that_drops_parent_rows_still_fails(tmp_path, ladder):
    """A rebuild that loses a referenced parent row raises, beside an old orphan."""
    ladder[1] = _rebuild_parent(keep="id <> 1")
    path = _database(tmp_path, 1)
    _add_old_child_orphan(path)
    before = _digest(path)

    conn = sqlite3.connect(path)
    try:
        with pytest.raises(MigrationError) as raised:
            migrate_to_current(conn, 2)
        message = str(raised.value.__cause__)
        assert "foreign_key_check failed" in message
        assert "'child', 10, 'parent'" in message
        assert "'child', 11," not in message
    finally:
        conn.close()

    assert _digest(path) == before


def test_a_rebuilt_table_that_keeps_every_row_passes_beside_an_old_orphan(
    tmp_path, ladder
):
    """The same rebuild copying every row migrates; the old orphan stays as it was."""
    ladder[1] = _rebuild_parent(keep="1")
    path = _database(tmp_path, 1)
    _add_old_child_orphan(path)

    conn = sqlite3.connect(path)
    try:
        assert migrate_to_current(conn, 2).migrated
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == [
            ("child", 11, "parent", 0)
        ]
    finally:
        conn.close()


def test_a_migration_with_a_mismatched_rebuilt_table_index_is_rolled_back(
    tmp_path, ladder
):
    """A rebuilt table's indexes receive its table-scoped integrity check."""
    def rebuilds_child_with_mismatched_index(conn: sqlite3.Connection) -> None:
        conn.execute("ALTER TABLE child RENAME TO old_child")
        conn.execute(
            "CREATE TABLE child ("
            "id INTEGER PRIMARY KEY, "
            "parent_id INTEGER NOT NULL REFERENCES parent(id)"
            ")"
        )
        conn.execute("INSERT INTO child SELECT * FROM old_child")
        conn.execute("DROP TABLE old_child")
        conn.execute("CREATE INDEX child_parent_idx ON child(parent_id)")
        # Simulate an index definition that no longer matches its b-tree. This
        # is the corruption table-scoped integrity_check must catch; quick_check
        # deliberately does not compare table rows to index entries.
        conn.execute("PRAGMA writable_schema=ON")
        conn.execute(
            "UPDATE sqlite_schema SET sql=? WHERE name='child_parent_idx'",
            ("CREATE INDEX child_parent_idx ON child(id)",),
        )
        conn.execute("PRAGMA writable_schema=RESET")

    ladder[1] = rebuilds_child_with_mismatched_index
    path = _database(tmp_path, 1)
    before = _digest(path)

    conn = sqlite3.connect(path)
    try:
        with pytest.raises(MigrationError) as raised:
            migrate_to_current(conn, 2)
        assert str(raised.value.__cause__) == (
            "integrity_check(child) failed after migration: "
            "row 1 missing from index child_parent_idx"
        )
    finally:
        conn.close()

    assert _digest(path) == before


def test_a_passing_migration_checks_only_changed_tables(tmp_path, ladder):
    """Unchanged tables do not pay a table-scoped integrity check."""
    ladder[1] = lambda conn: conn.execute("CREATE TABLE added (id INTEGER PRIMARY KEY)")
    path = _database(tmp_path, 1)
    statements: list[str] = []

    conn = sqlite3.connect(path)
    conn.set_trace_callback(statements.append)
    try:
        assert migrate_to_current(conn, 2).migrated
    finally:
        conn.close()

    integrity_checks = [
        statement
        for statement in statements
        if statement.startswith("PRAGMA integrity_check(")
    ]
    assert integrity_checks == ['PRAGMA integrity_check("added")']
    # A whole-database quick_check walks every b-tree in one VM operation and
    # starves startup progress on a large database.
    assert not [statement for statement in statements if "quick_check" in statement.lower()]


def test_a_rebuild_with_identical_ddl_still_checks_the_table(tmp_path, ladder):
    """A table rebuilt from the same definition text is still validated."""
    def rebuilds_child_identically(conn: sqlite3.Connection) -> None:
        ddl = conn.execute(
            "SELECT sql FROM sqlite_schema WHERE name='child'"
        ).fetchone()[0]
        conn.execute("ALTER TABLE child RENAME TO child_old")
        conn.execute(ddl)
        conn.execute("INSERT INTO child SELECT * FROM child_old")
        conn.execute("DROP TABLE child_old")

    ladder[1] = rebuilds_child_identically
    path = _database(tmp_path, 1)
    statements: list[str] = []

    conn = sqlite3.connect(path)
    conn.set_trace_callback(statements.append)
    try:
        assert migrate_to_current(conn, 2).migrated
    finally:
        conn.close()

    assert 'PRAGMA integrity_check("child")' in statements


def _integrity_checks(path: Path) -> list[str]:
    """Migrate ``path`` from 1 to 2 and return the integrity checks it ran."""
    statements: list[str] = []
    with closing(sqlite3.connect(path)) as conn:
        conn.set_trace_callback(statements.append)
        assert migrate_to_current(conn, 2).migrated
    return [
        statement
        for statement in statements
        if statement.startswith("PRAGMA integrity_check(")
    ]


@pytest.mark.parametrize(
    "statements",
    [
        ("CREATE INDEX child_parent_idx ON child(parent_id)",),
        ("DROP INDEX child_id_idx", "CREATE INDEX child_id_idx ON child(id) WHERE id > 5"),
    ],
    ids=["new", "redefined"],
)
def test_an_index_only_step_does_not_recheck_its_table(tmp_path, ladder, statements):
    """Re-reading every row against every index took minutes on a large table.

    SQLite builds the index from the table's own rows inside the migration
    transaction, so the check had nothing of the step's to verify.
    """
    def changes_only_indexes(conn: sqlite3.Connection) -> None:
        for statement in statements:
            conn.execute(statement)

    ladder[1] = changes_only_indexes
    path = _database(tmp_path, 1)
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("CREATE INDEX child_id_idx ON child(id)")
        conn.commit()

    assert _integrity_checks(path) == []
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]


def test_an_altered_table_is_still_checked(tmp_path, ladder):
    """A step that changes the table itself keeps its check, indexes or not."""
    def alters_and_indexes(conn: sqlite3.Connection) -> None:
        conn.execute("ALTER TABLE child ADD COLUMN note TEXT")
        conn.execute("CREATE INDEX parent_label_idx ON parent(label)")

    ladder[1] = alters_and_indexes

    assert _integrity_checks(_database(tmp_path, 1)) == ['PRAGMA integrity_check("child")']


def test_a_successful_migration_applies_every_step_in_order(tmp_path, ladder):
    """Multi-step ladders run in sequence and land on the target version."""
    applied: list[int] = []

    def step(version: int):
        def run(conn: sqlite3.Connection) -> None:
            applied.append(version)
            conn.execute(f"CREATE TABLE step_{version} (x)")
        return run

    ladder[1] = step(1)
    ladder[2] = step(2)
    path = _database(tmp_path, 1)

    conn = sqlite3.connect(path)
    try:
        result = migrate_to_current(conn, 3)
        assert applied == [1, 2]
        assert result.migrated is True
        assert (result.from_version, result.to_version) == (1, 3)
        assert int(conn.execute("PRAGMA user_version").fetchone()[0]) == 3
        tables = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert {"step_1", "step_2"} <= tables
    finally:
        conn.close()


def test_an_already_current_database_is_untouched(tmp_path, ladder):
    """Re-running against a current database is a no-op, and takes no backup."""
    ladder[1] = lambda conn: conn.execute("CREATE TABLE should_not_run (x)")
    path = _database(tmp_path, 2)
    before = _digest(path)

    conn = sqlite3.connect(path)
    try:
        result = migrate_to_current(conn, 2)
        assert result.migrated is False
        assert result.backup_path is None
    finally:
        conn.close()

    assert _digest(path) == before
    assert _backups(tmp_path) == []


def test_an_unreachable_version_refuses_before_writing_a_backup(tmp_path, ladder):
    """No registered step means refuse — and refuse before any side effect."""
    path = _database(tmp_path, 1)
    before = _digest(path)

    conn = sqlite3.connect(path)
    try:
        with pytest.raises(MigrationError, match="no migration registered"):
            migrate_to_current(conn, 2)
    finally:
        conn.close()

    assert _digest(path) == before
    assert _backups(tmp_path) == []


def test_a_newer_database_is_refused_rather_than_downgraded(tmp_path, ladder):
    """A database written by a newer build must not be rolled backwards."""
    path = _database(tmp_path, 9)
    before = _digest(path)

    conn = sqlite3.connect(path)
    try:
        with pytest.raises(MigrationError, match="newer than this build"):
            migrate_to_current(conn, 2)
    finally:
        conn.close()

    assert _digest(path) == before
    assert _backups(tmp_path) == []


@pytest.mark.parametrize("copy_method", ["clone", "page-copy"])
def test_backup_fk_read_leaves_no_wal_sidecars(tmp_path, monkeypatch, copy_method):
    path = _database(tmp_path, 1)
    db = sqlite3.connect(path)
    try:
        assert db.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
        db.execute("INSERT INTO child (id, parent_id) VALUES (11, 999)")
        db.commit()
        assert Path(f"{path}-wal").stat().st_size > 32
        real_clone = migrations.clone_database

        def clone_or_skip(*args, **kwargs):
            if copy_method == "page-copy":
                raise sqlite_clone.CloneUnsupported("exercise page copy")
            try:
                return real_clone(*args, **kwargs)
            except sqlite_clone.CloneUnsupported:
                pytest.skip("filesystem does not support cloning")

        monkeypatch.setattr(migrations, "clone_database", clone_or_skip)
        db.execute("BEGIN IMMEDIATE")
        backup = migrations._write_backup(db, 1)
        assert backup is not None
        wal = Path(f"{backup}-wal")
        assert not wal.exists() or wal.stat().st_size <= 32
        assert migrations._backup_foreign_key_violations(backup, {"child"}) == {
            ("child", 11, "parent", 0): 1,
        }
        assert list(tmp_path.glob(f"{backup.name}*")) == [backup]
    finally:
        db.rollback()
        db.close()


def test_a_backup_is_written_beside_the_database_that_is_migrating(tmp_path, ladder):
    """The backup binds to the open connection, not a re-resolved path."""
    ladder[1] = lambda conn: conn.execute("CREATE TABLE migrated (x)")
    path = _database(tmp_path, 1)

    conn = sqlite3.connect(path)
    try:
        result = migrate_to_current(conn, 2)
    finally:
        conn.close()

    assert result.backup_path is not None
    assert result.backup_path.parent == path.parent
    backup = sqlite3.connect(result.backup_path)
    try:
        # The backup holds the pre-migration state: old version, no new table.
        assert int(backup.execute("PRAGMA user_version").fetchone()[0]) == 1
        assert backup.execute(
            "SELECT count(*) FROM sqlite_master WHERE name='migrated'"
        ).fetchone()[0] == 0
        assert backup.execute("SELECT label FROM parent WHERE id=1").fetchone()[0] == "kept"
    finally:
        backup.close()


def test_two_concurrent_starts_do_not_both_migrate(tmp_path, ladder):
    """The version is re-read under the write lock, so the loser stands down.

    Deciding to migrate outside the transaction is a check-then-act race: both
    starters would read the old version and both apply the ladder.
    """
    runs: list[str] = []
    both_connected = threading.Barrier(2, timeout=5)

    def counted(conn: sqlite3.Connection) -> None:
        runs.append("applied")
        conn.execute("CREATE TABLE migrated_once (x)")

    ladder[1] = counted
    path = _database(tmp_path, 1)
    results: dict[str, object] = {}

    def start(name: str) -> None:
        # Production's ordinary busy timeout, not a generous one: a large value
        # here would hide a runner that fails to widen the wait for itself.
        conn = sqlite3.connect(path)
        conn.execute("PRAGMA busy_timeout=5000")
        try:
            both_connected.wait()
            results[name] = migrate_to_current(conn, 2)
        except BaseException as error:  # surfaced by the assertions below
            results[name] = error
        finally:
            conn.close()

    threads = [threading.Thread(target=start, args=(n,)) for n in ("a", "b")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)

    assert runs == ["applied"], f"ladder ran {len(runs)} times, expected once"
    outcomes = [results["a"], results["b"]]
    for outcome in outcomes:
        assert not isinstance(outcome, BaseException), outcome
    assert sorted(bool(o.migrated) for o in outcomes) == [False, True]

    # Exactly one backup: the loser must not write a second copy, and must not
    # overwrite the winner's with a snapshot taken after the migration landed.
    # Taking the backup before the write lock produces both of those failures.
    assert len(_backups(tmp_path)) == 1, _backups(tmp_path)
    winner = next(o for o in outcomes if o.migrated)
    loser = next(o for o in outcomes if not o.migrated)
    assert winner.backup_path is not None
    assert loser.backup_path is None

    backup = sqlite3.connect(winner.backup_path)
    try:
        assert int(backup.execute("PRAGMA user_version").fetchone()[0]) == 1
        assert backup.execute(
            "SELECT count(*) FROM sqlite_master WHERE name='migrated_once'"
        ).fetchone()[0] == 0
    finally:
        backup.close()

    conn = sqlite3.connect(path)
    try:
        assert int(conn.execute("PRAGMA user_version").fetchone()[0]) == 2
    finally:
        conn.close()


def test_a_slow_migration_does_not_kill_a_concurrent_starter(tmp_path, ladder):
    """The loser waits for a long migration instead of dying on `database is locked`.

    Production sets `busy_timeout=5000`, sized for ordinary queries, while a
    migration holds its write lock for a backup plus every step — minutes, on a
    database the size of the real one. At the ordinary timeout the second
    backend to start raises `OperationalError: database is locked` rather than
    waiting and standing down, which reads like corruption at exactly the wrong
    moment. Here the timeout is tiny and the migration merely slow, so the same
    ratio is reproduced in a couple of seconds.
    """
    hold = threading.Event()
    entered = threading.Event()

    def slow(conn: sqlite3.Connection) -> None:
        conn.execute("CREATE TABLE slow_migrated (x)")
        entered.set()
        hold.wait(timeout=10)

    ladder[1] = slow
    path = _database(tmp_path, 1)
    results: dict[str, object] = {}

    def winner() -> None:
        conn = sqlite3.connect(path)
        conn.execute("PRAGMA busy_timeout=100")
        try:
            results["winner"] = migrate_to_current(conn, 2)
        except BaseException as error:
            results["winner"] = error
        finally:
            conn.close()

    def loser() -> None:
        conn = sqlite3.connect(path)
        # Deliberately far too small for the migration: this is the setting the
        # runner has to override, and the one that masked the defect when the
        # test picked a generous value instead.
        conn.execute("PRAGMA busy_timeout=100")
        try:
            entered.wait(timeout=10)
            results["loser"] = migrate_to_current(conn, 2)
        except BaseException as error:
            results["loser"] = error
        finally:
            conn.close()

    threads = [threading.Thread(target=winner), threading.Thread(target=loser)]
    threads[0].start()
    threads[1].start()
    entered.wait(timeout=10)
    time.sleep(1.5)  # keep the lock held well past the 100ms busy timeout
    hold.set()
    for thread in threads:
        thread.join(timeout=30)

    for name in ("winner", "loser"):
        assert not isinstance(results[name], BaseException), (
            f"{name} raised instead of completing: {results[name]!r}"
        )
    assert results["winner"].migrated is True
    assert results["loser"].migrated is False


def test_the_connection_busy_timeout_is_restored_after_migrating(tmp_path, ladder):
    """The migration's long lock wait must not leak into ordinary queries."""
    ladder[1] = lambda conn: conn.execute("CREATE TABLE migrated (x)")
    path = _database(tmp_path, 1)

    conn = sqlite3.connect(path)
    try:
        conn.execute("PRAGMA busy_timeout=5000")
        migrate_to_current(conn, 2)
        assert int(conn.execute("PRAGMA busy_timeout").fetchone()[0]) == 5000
    finally:
        conn.close()


def test_an_in_memory_database_migrates_without_a_backup(ladder):
    """A memory database has no file to lose, so it is not a refusal case."""
    ladder[1] = lambda conn: conn.execute("CREATE TABLE migrated (x)")
    conn = sqlite3.connect(":memory:")
    try:
        conn.execute("CREATE TABLE parent (id INTEGER PRIMARY KEY)")
        conn.execute("PRAGMA user_version=1")
        result = migrate_to_current(conn, 2)
        assert result.migrated is True
        assert result.backup_path is None
    finally:
        conn.close()


# --- the backup must not become the outage -----------------------------------


def _fail_every_time(_conn):
    raise RuntimeError("migration step fails every time")


def _attempt(path: Path) -> None:
    conn = sqlite3.connect(path)
    try:
        migrate_to_current(conn, 2)
    finally:
        conn.close()


class _RestartClock:
    """Distinct backup stamps, the way separate crash-restarts produce them.

    The stamp has second resolution, so a tight in-process loop reuses one
    filename and trips the refuse-to-overwrite guard — which is not the bug.
    Production restarts were ~11 seconds apart, each with its own filename and
    nothing stopping it; that is what these tests have to reproduce.
    """

    def __init__(self) -> None:
        self._now = datetime(2026, 9, 9, 23, 0, 0, tzinfo=timezone.utc)

    def now(self, tz=None):
        self._now += timedelta(seconds=11)
        return self._now


@pytest.fixture
def restart_clock(monkeypatch):
    import infra.database_migrations as migrations

    monkeypatch.setattr(migrations, "datetime", _RestartClock())
    return None


def _refuse_clone(_source, _target):
    raise sqlite_clone.CloneUnsupported("test file system")


def _shrinking_disk(*sizes: int):
    """Report free space that falls as copies land, the way a real disk does."""
    remaining = list(sizes)

    def usage(_path):
        free = remaining.pop(0) if len(remaining) > 1 else remaining[0]
        return SimpleNamespace(total=free, used=0, free=free)

    return usage


def test_a_crash_restart_loop_halts_before_the_host_runs_out(
    tmp_path, ladder, restart_clock, monkeypatch,
):
    """The write lock cannot bound backups across boots, so the reserve must.

    Nine 4.27 GB copies in four minutes took a host from ~41 GiB free to 3.4
    GiB, which would have taken down the host, the second instance and the CI
    runners with it. The lock makes only one starter the winner within a single
    boot; under a supervisor that restarts on crash, every retry is a fresh
    uncontested winner, and because the filename carries a timestamp the
    refuse-to-overwrite guard never fires.

    The loop must stop while the host is still usable -- not at the last free
    byte, and not by counting files, which says nothing about whether an older
    backup still represents the state a new attempt would protect.
    """
    import infra.database_migrations as migrations

    path = _database(tmp_path, 1)
    ladder[1] = _fail_every_time
    before = _digest(path)
    required = (
        int(migrations._database_bytes(path) * migrations._BACKUP_MIN_FREE_RATIO)
        + migrations._BACKUP_FREE_FLOOR_BYTES
    )
    # A file system that cannot clone, so every backup is a full copy. Each
    # attempt reads free space once for the clone's reserve, then for the copy.
    monkeypatch.setattr(sqlite_clone, "_clone_file", _refuse_clone)
    # Room for two copies above the reserve, then not enough for a third.
    monkeypatch.setattr(
        migrations.shutil,
        "disk_usage",
        _shrinking_disk(required + 1, required + 1, required + 1, required + 1, required - 1),
    )

    for _ in range(5):
        with pytest.raises(MigrationError):
            _attempt(path)

    # The third attempt freed the oldest superseded backup and still lacked
    # room; the newest is never pruned, so later attempts refuse with it intact.
    assert [p.name for p in _backups(tmp_path)] == [
        "test.db.pre-migration-v1-20260909T230022Z.bak"
    ]
    assert _digest(path) == before


def test_accumulated_backups_alone_never_refuse_a_needed_one(
    tmp_path, ladder, restart_clock,
):
    """Counting backups would be cheaper and is unsound, so it is not done.

    A failed migration rolls back and the previous build resumes serving, so
    the database keeps changing: an older backup for the same source version
    stops representing the state a later attempt would protect. Refusing on
    that count can refuse a copy that is genuinely needed, and leave startup
    blocked until someone picks a file to delete. With room on disk, an attempt
    always takes its own backup however many already exist.
    """
    path = _database(tmp_path, 1)
    ladder[1] = _fail_every_time

    for _ in range(4):
        with pytest.raises(MigrationError):
            _attempt(path)
        # The previous build resumes serving between attempts, so the state a
        # backup must protect is not the state the last one captured.
        conn = sqlite3.connect(path)
        try:
            conn.execute("INSERT INTO parent (label) VALUES ('served')")
            conn.commit()
        finally:
            conn.close()

    assert len(_backups(tmp_path)) == 4


def test_a_backup_that_would_not_fit_refuses_before_copying(
    tmp_path, ladder, monkeypatch,
):
    """A backup that fills the filesystem takes down everything sharing it."""
    import infra.database_migrations as migrations

    path = _database(tmp_path, 1)
    ladder[1] = lambda conn: conn.execute("INSERT INTO parent (id) VALUES (2)")
    before = _digest(path)
    monkeypatch.setattr(
        migrations.shutil,
        "disk_usage",
        lambda _path: SimpleNamespace(total=1, used=1, free=1),
    )

    with pytest.raises(MigrationError) as refusal:
        _attempt(path)

    message = str(refusal.value)
    assert "not enough free space" in message
    # Both numbers and which disk, so the condition can be cleared without guesswork.
    assert "GB free" in message and "GB required" in message
    assert "GB database" in message
    assert f"Free space on the disk that holds {tmp_path}" in message
    assert _backups(tmp_path) == []
    assert _digest(path) == before
    conn = sqlite3.connect(path)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
    finally:
        conn.close()


def test_a_refusal_before_copying_never_claims_a_backup(
    tmp_path, ladder, restart_clock, monkeypatch,
):
    """False recovery state is worse than none, and lands during an incident.

    The refusal happens *before* any copy, so `backup_path` is still None and
    the handler used to report "A pre-migration backup is at None". An operator
    reading that mid-incident is being told a recovery artifact exists when it
    does not.
    """
    import infra.database_migrations as migrations

    path = _database(tmp_path, 1)
    ladder[1] = _fail_every_time
    monkeypatch.setattr(
        migrations.shutil,
        "disk_usage",
        lambda _path: SimpleNamespace(total=1, used=1, free=1),
    )

    with pytest.raises(MigrationError) as refused:
        _attempt(path)

    assert "backup is at None" not in str(refused.value)
    assert "No pre-migration backup was written." in str(refused.value)


def test_a_space_refusal_never_claims_a_backup(tmp_path, ladder, monkeypatch):
    """The same honesty on the other pre-copy refusal path."""
    import infra.database_migrations as migrations

    path = _database(tmp_path, 1)
    ladder[1] = lambda conn: conn.execute("INSERT INTO parent (id) VALUES (2)")
    monkeypatch.setattr(
        migrations.shutil,
        "disk_usage",
        lambda _path: SimpleNamespace(total=1, used=1, free=1),
    )

    with pytest.raises(MigrationError) as refusal:
        _attempt(path)

    assert "backup is at None" not in str(refusal.value)
    assert "No pre-migration backup was written." in str(refusal.value)
    assert _backups(tmp_path) == []


def test_a_real_failure_after_a_backup_still_names_it(tmp_path, ladder):
    """The honest branch must not cost the operator the path when it exists."""
    path = _database(tmp_path, 1)
    ladder[1] = _fail_every_time

    with pytest.raises(MigrationError) as failure:
        _attempt(path)

    written = _backups(tmp_path)
    assert len(written) == 1
    assert f"A pre-migration backup is at {written[0]}." in str(failure.value)


# --- pre-migration backups are bounded, not accumulated -----------------------


def _seed_backups(directory: Path, *names: str) -> None:
    for name in names:
        (directory / name).write_bytes(b"old backup")


def _names(directory: Path) -> list[str]:
    return sorted(p.name for p in directory.iterdir())


_LOOK_ALIKES = (
    "other.db.pre-migration-v3-20260101T000000Z.bak",
    "test.db.pre-migration-vX-20260101T000000Z.bak",
    "test.db.pre-migration-v3-20260101T000000Z.bak.keep",
    "test.db.archive-20260101T000000Z.json",
)


def _seed_look_alikes(directory: Path) -> None:
    _seed_backups(directory, *_LOOK_ALIKES)
    (directory / "backups").mkdir()
    (directory / "backups" / "daily.db").write_bytes(b"daily")


def test_a_successful_migration_keeps_only_the_newest_backups(
    tmp_path, ladder, restart_clock,
):
    ladder[1] = lambda conn: conn.execute("CREATE TABLE migrated (x)")
    path = _database(tmp_path, 1)
    _seed_look_alikes(tmp_path)
    _seed_backups(
        tmp_path,
        "test.db.pre-migration-v10-20260101T000000Z.bak",
        "test.db.pre-migration-v11-20260201T000000Z.bak",
        "test.db.pre-migration-v12-20260301T000000Z.bak",
        "test.db.pre-migration-v9-20260401T000000Z.bak",
    )

    _attempt(path)

    assert _names(tmp_path) == sorted(
        [
            "test.db",
            "backups",
            "test.db.pre-migration-v9-20260401T000000Z.bak",
            "test.db.pre-migration-v1-20260909T230011Z.bak",
            *_LOOK_ALIKES,
        ]
    )
    assert (tmp_path / "backups" / "daily.db").read_bytes() == b"daily"


def test_the_keep_count_is_overridable(tmp_path, ladder, restart_clock, monkeypatch):
    import infra.database_migrations as migrations

    monkeypatch.setattr(migrations, "_PRE_MIGRATION_BACKUPS_KEEP", 1)
    ladder[1] = lambda conn: conn.execute("CREATE TABLE migrated (x)")
    path = _database(tmp_path, 1)
    _seed_backups(tmp_path, "test.db.pre-migration-v10-20260101T000000Z.bak")

    _attempt(path)

    assert _names(tmp_path) == [
        "test.db",
        "test.db.pre-migration-v1-20260909T230011Z.bak",
    ]


def test_a_failed_migration_prunes_nothing(tmp_path, ladder, restart_clock):
    ladder[1] = _fail_every_time
    path = _database(tmp_path, 1)
    seeded = [
        "test.db.pre-migration-v10-20260101T000000Z.bak",
        "test.db.pre-migration-v11-20260201T000000Z.bak",
        "test.db.pre-migration-v12-20260301T000000Z.bak",
    ]
    _seed_backups(tmp_path, *seeded)

    with pytest.raises(MigrationError):
        _attempt(path)

    assert _names(tmp_path) == sorted(
        ["test.db", "test.db.pre-migration-v1-20260909T230011Z.bak", *seeded]
    )


def test_short_room_prunes_oldest_superseded_backups_then_migrates(
    tmp_path, ladder, restart_clock, monkeypatch,
):
    import infra.database_migrations as migrations

    ladder[1] = lambda conn: conn.execute("CREATE TABLE migrated (x)")
    path = _database(tmp_path, 1)
    _seed_look_alikes(tmp_path)
    _seed_backups(
        tmp_path,
        "test.db.pre-migration-v10-20260101T000000Z.bak",
        "test.db.pre-migration-v11-20260201T000000Z.bak",
        "test.db.pre-migration-v12-20260301T000000Z.bak",
        "test.db.pre-migration-v13-20260401T000000Z.bak",
    )
    required = (
        int(migrations._database_bytes(path) * migrations._BACKUP_MIN_FREE_RATIO)
        + migrations._BACKUP_FREE_FLOOR_BYTES
    )
    # Short on the first check and after the first deletion, enough after the second.
    monkeypatch.setattr(
        migrations.shutil,
        "disk_usage",
        _shrinking_disk(required - 1, required - 1, required + 1),
    )

    _attempt(path)

    assert _names(tmp_path) == sorted(
        [
            "test.db",
            "backups",
            "test.db.pre-migration-v13-20260401T000000Z.bak",
            "test.db.pre-migration-v1-20260909T230011Z.bak",
            *_LOOK_ALIKES,
        ]
    )


def test_short_room_with_only_the_newest_backup_refuses_as_before(
    tmp_path, ladder, restart_clock, monkeypatch,
):
    ladder[1] = lambda conn: conn.execute("CREATE TABLE migrated (x)")
    path = _database(tmp_path, 1)
    _seed_backups(tmp_path, "test.db.pre-migration-v10-20260101T000000Z.bak")
    import infra.database_migrations as migrations

    monkeypatch.setattr(
        migrations.shutil,
        "disk_usage",
        lambda _path: SimpleNamespace(total=1, used=1, free=1),
    )

    with pytest.raises(MigrationError, match="not enough free space"):
        _attempt(path)

    assert _names(tmp_path) == ["test.db", "test.db.pre-migration-v10-20260101T000000Z.bak"]


def test_pruning_logs_one_info_line_with_bytes_reclaimed(
    tmp_path, ladder, restart_clock, caplog, monkeypatch,
):
    ladder[1] = lambda conn: conn.execute("CREATE TABLE migrated (x)")
    path = _database(tmp_path, 1)
    _seed_backups(
        tmp_path,
        "test.db.pre-migration-v10-20260101T000000Z.bak",
        "test.db.pre-migration-v11-20260201T000000Z.bak",
        "test.db.pre-migration-v12-20260301T000000Z.bak",
    )

    _slow_backup_deletion(monkeypatch, seconds=0.0)

    with caplog.at_level("INFO", logger="infra.database_migrations"):
        _attempt(path)

    pruned = [(r.levelname, r.getMessage()) for r in caplog.records if "Pruned" in r.getMessage()]
    assert pruned == [(
        "INFO",
        "Pruned 2 pre-migration backup(s), reclaimed 20 bytes in 0.0s (retention after migration)",
    )]


def _slow_backup_deletion(monkeypatch, seconds: float) -> None:
    """Make each backup deletion take ``seconds`` on the migration module's own clock."""
    import infra.database_migrations as migrations

    clock = SimpleNamespace(now=0.0)
    unlink = Path.unlink

    def slow_unlink(self, *args, **kwargs):
        if self.suffix == ".bak":
            clock.now += seconds
        return unlink(self, *args, **kwargs)

    monkeypatch.setattr(migrations, "time", SimpleNamespace(monotonic=lambda: clock.now))
    monkeypatch.setattr(Path, "unlink", slow_unlink)


def test_a_slow_deletion_after_the_migration_is_a_warning_with_its_time(
    tmp_path, ladder, restart_clock, monkeypatch, caplog,
):
    ladder[1] = lambda conn: conn.execute("CREATE TABLE migrated (x)")
    path = _database(tmp_path, 1)
    _seed_backups(
        tmp_path,
        "test.db.pre-migration-v10-20260101T000000Z.bak",
        "test.db.pre-migration-v11-20260201T000000Z.bak",
        "test.db.pre-migration-v12-20260301T000000Z.bak",
    )
    _slow_backup_deletion(monkeypatch, 36.0)

    _attempt(path)

    assert [r.getMessage() for r in caplog.records if r.levelname == "WARNING"] == [
        "Pruned 2 pre-migration backup(s), reclaimed 20 bytes in 72.0s (retention after migration)"
    ]


def test_a_slow_deletion_that_makes_room_is_a_warning_with_its_time(tmp_path, monkeypatch, caplog):
    import infra.database_migrations as migrations

    name = "test.db.pre-migration-v10-20260101T000000Z.bak"
    _seed_backups(tmp_path, name)
    old = tmp_path / name
    monkeypatch.setattr(
        migrations, "_backup_room_state",
        lambda _source: (10, 0, [old]) if old.exists() else (10, 10, []),
    )
    monkeypatch.setattr(migrations, "bytes_freed_by_deleting", lambda _path: 10)
    _slow_backup_deletion(monkeypatch, 72.0)

    migrations._ensure_backup_room(tmp_path / "test.db", 1)

    assert [r.getMessage() for r in caplog.records if r.levelname == "WARNING"] == [
        f"Pruned pre-migration backup {name}, reclaimed 10 bytes in 72.0s (making room for the backup)"
    ]


def _record_deletion_beats(monkeypatch) -> list[None]:
    """Free backups four bytes at a time and record each startup progress report."""
    import infra.sqlite_clone as sqlite_clone

    beats: list[None] = []
    monkeypatch.setattr(sqlite_clone, "_DELETE_STEP_BYTES", 4)
    monkeypatch.setattr(sqlite_clone.startup_progress, "beat", lambda: beats.append(None))
    return beats


def test_deleting_old_backups_after_the_migration_reports_progress(tmp_path, monkeypatch):
    import infra.database_migrations as migrations

    names = [f"test.db.pre-migration-v1{n}-2026010{n}T000000Z.bak" for n in (1, 2, 3)]
    _seed_backups(tmp_path, *names)
    monkeypatch.setattr(migrations, "_PRE_MIGRATION_BACKUPS_KEEP", 2)
    beats = _record_deletion_beats(monkeypatch)

    migrations._prune_backups(tmp_path / "test.db", None)

    assert _names(tmp_path) == names[1:]
    assert len(beats) == 2  # 10 bytes: freed to 6, then to 2, then closed


def test_deleting_a_backup_to_make_room_reports_progress(tmp_path, monkeypatch):
    import infra.database_migrations as migrations

    name = "test.db.pre-migration-v10-20260101T000000Z.bak"
    _seed_backups(tmp_path, name)
    old = tmp_path / name
    monkeypatch.setattr(
        migrations, "_backup_room_state",
        lambda _source: (10, 0, [old]) if old.exists() else (10, 10, []),
    )
    monkeypatch.setattr(migrations, "bytes_freed_by_deleting", lambda _path: 10)
    beats = _record_deletion_beats(monkeypatch)

    migrations._ensure_backup_room(tmp_path / "test.db", 1)

    assert not old.exists()
    assert len(beats) == 2


def test_only_this_databases_backups_match(tmp_path):
    import infra.database_migrations as migrations

    _seed_look_alikes(tmp_path)
    _seed_backups(
        tmp_path,
        "test.db-wal",
        "test.db-shm",
        "test.db.pre-migration-v10-20260301T000000Z.bak",
        "test.db.pre-migration-v9-20260101T000000Z.bak",
    )
    (tmp_path / "test.db.pre-migration-v8-20250101T000000Z.bak").mkdir()

    assert [p.name for p in migrations.pre_migration_backups(tmp_path / "test.db")] == [
        "test.db.pre-migration-v9-20260101T000000Z.bak",
        "test.db.pre-migration-v10-20260301T000000Z.bak",
    ]
