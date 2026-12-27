"""Surplus partial-index entries that predate a migration do not fail it; nothing else gets through.

SQLite reports these entries from 3.55.0 on. Before that it answered ``ok``, so
updates went on over them. Every damaged index here is a real one: its entries
are written under one definition and its stored text is then changed, so the
messages are SQLite's own.
"""

from __future__ import annotations

import logging
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from infra import database_migrations as migrations
from infra.database_migrations import MIGRATIONS, MigrationError, migrate_to_current

reports_surplus = pytest.mark.skipif(
    sqlite3.sqlite_version_info < (3, 55, 0),
    reason=f"SQLite {sqlite3.sqlite_version} does not report surplus partial-index entries; 3.55.0 and later do",
)

LIVE_ONLY = "CREATE INDEX item_name ON item(name) WHERE live = 1"
EVERY_ROW = "CREATE INDEX item_name ON item(name) WHERE live >= 0"
ORDINARY = "CREATE INDEX item_name ON item(name)"
SURPLUS = "wrong # of entries in index item_name"
OTHER_LIVE_ONLY = "CREATE INDEX item_other ON item(live) WHERE live = 1"
OTHER_EVERY_ROW = "CREATE INDEX item_other ON item(live) WHERE live >= 0"
OTHER_SURPLUS = "wrong # of entries in index item_other"


@pytest.fixture
def ladder():
    """Register migration steps for one test and restore the real ladder."""
    original = dict(MIGRATIONS)
    MIGRATIONS.clear()
    yield MIGRATIONS
    MIGRATIONS.clear()
    MIGRATIONS.update(original)


def _set_index_text(conn: sqlite3.Connection, sql: str, name: str = "item_name") -> None:
    """Change only an index's stored definition; its entries stay as they were written."""
    conn.execute("PRAGMA writable_schema=ON")
    conn.execute("UPDATE sqlite_schema SET sql=? WHERE name=?", (sql, name))
    conn.execute("PRAGMA writable_schema=RESET")


def _database(tmp_path: Path, written_as: str, stored_as: str | None = None) -> Path:
    path = tmp_path / "test.db"
    with closing(sqlite3.connect(path, isolation_level=None)) as conn:
        conn.execute("CREATE TABLE item (id INTEGER PRIMARY KEY, name TEXT, live INTEGER)")
        conn.execute(written_as)
        conn.executemany("INSERT INTO item VALUES (?, ?, ?)", [(n, f"n{n}", n % 2) for n in range(1, 7)])
        if stored_as is not None:
            _set_index_text(conn, stored_as)
        conn.execute("PRAGMA user_version=1")
    return path


def _messages(path: Path) -> list[str]:
    with closing(sqlite3.connect(path)) as conn:
        return [row[0] for row in conn.execute('PRAGMA integrity_check("item")')]


def _orphan_an_ordinary_entry(path: Path) -> None:
    """Delete a row while its index is out of SQLite's sight, then put the index back."""
    with closing(sqlite3.connect(path, isolation_level=None)) as conn:
        index = conn.execute(
            "SELECT type, name, tbl_name, rootpage, sql FROM sqlite_schema WHERE name='item_name'"
        ).fetchone()
        conn.execute("PRAGMA writable_schema=ON")
        conn.execute("DELETE FROM sqlite_schema WHERE name='item_name'")
        conn.execute("PRAGMA writable_schema=RESET")
        conn.execute("DELETE FROM item WHERE id=1")
        conn.execute("PRAGMA writable_schema=ON")
        conn.execute("INSERT INTO sqlite_schema VALUES (?, ?, ?, ?, ?)", index)
        conn.execute("PRAGMA writable_schema=RESET")


def _add_column(conn: sqlite3.Connection) -> None:
    conn.execute("ALTER TABLE item ADD COLUMN note TEXT")


def _fails(path: Path, *messages: str) -> None:
    """The migration is refused, naming ``messages``, and the database is left as it was."""
    before = path.read_bytes()
    with closing(sqlite3.connect(path)) as conn, pytest.raises(MigrationError) as raised:
        migrate_to_current(conn, 2)
    assert str(raised.value.__cause__) == f"integrity_check(item) failed after migration: {'; '.join(messages)}"
    assert path.read_bytes() == before


@reports_surplus
def test_old_surplus_in_a_partial_index_does_not_stop_a_migration(tmp_path, ladder, caplog):
    path = _database(tmp_path, EVERY_ROW, LIVE_ONLY)
    assert _messages(path) == [SURPLUS]
    ladder[1] = _add_column

    with caplog.at_level(logging.WARNING), closing(sqlite3.connect(path)) as conn:
        assert migrate_to_current(conn, 2).migrated

    kept = [record.getMessage() for record in caplog.records if "surplus" in record.getMessage()]
    assert len(kept) == 1
    assert "in 1 partial index(es) of item" in kept[0] and "how many entries is not known" in kept[0]
    # Kept, not repaired: the migration changes nothing about it.
    assert _messages(path) == [SURPLUS]


@reports_surplus
def test_surplus_the_migration_made_still_fails(tmp_path, ladder):
    def widens_then_narrows(conn: sqlite3.Connection) -> None:
        _add_column(conn)
        conn.execute("DROP INDEX item_name")
        conn.execute(EVERY_ROW)
        _set_index_text(conn, LIVE_ONLY)

    path = _database(tmp_path, LIVE_ONLY)
    assert _messages(path) == ["ok"]
    ladder[1] = widens_then_narrows
    _fails(path, SURPLUS)


@reports_surplus
@pytest.mark.parametrize("old", ["item_name", "item_other"])
def test_surplus_the_migration_made_beside_old_surplus_still_fails(tmp_path, ladder, old):
    """SQLite names item_other first, so the new damage is once the first message and once the second."""
    texts = {"item_name": (EVERY_ROW, LIVE_ONLY), "item_other": (OTHER_EVERY_ROW, OTHER_LIVE_ONLY)}
    (new,) = set(texts) - {old}

    def gains_surplus(conn: sqlite3.Connection, name: str) -> None:
        every_row, live_only = texts[name]
        _set_index_text(conn, every_row, name)
        conn.execute(f"REINDEX {name}")
        _set_index_text(conn, live_only, name)

    def damages_the_other(conn: sqlite3.Connection) -> None:
        _add_column(conn)
        gains_surplus(conn, new)

    path = _database(tmp_path, LIVE_ONLY)
    with closing(sqlite3.connect(path, isolation_level=None)) as conn:
        conn.execute(OTHER_LIVE_ONLY)
        gains_surplus(conn, old)
    assert _messages(path) == [f"wrong # of entries in index {old}"]
    ladder[1] = damages_the_other
    _fails(path, OTHER_SURPLUS, SURPLUS)


def test_an_ordinary_index_with_the_same_message_in_the_backup_still_fails(tmp_path, ladder):
    path = _database(tmp_path, ORDINARY)
    _orphan_an_ordinary_entry(path)
    assert _messages(path) == [SURPLUS]
    ladder[1] = _add_column
    _fails(path, SURPLUS)


def test_missing_entries_in_the_backup_still_fail(tmp_path, ladder):
    path = _database(tmp_path, LIVE_ONLY, EVERY_ROW)
    old = _messages(path)
    assert old[0] == "row 2 missing from index item_name"
    ladder[1] = _add_column
    _fails(path, *old[:5])


@reports_surplus
def test_an_index_that_was_not_partial_before_still_fails(tmp_path, ladder):
    def becomes_partial(conn: sqlite3.Connection) -> None:
        _add_column(conn)
        _set_index_text(conn, LIVE_ONLY)

    path = _database(tmp_path, ORDINARY)
    ladder[1] = becomes_partial
    _fails(path, SURPLUS)


@reports_surplus
def test_a_renamed_table_still_fails(tmp_path, ladder):
    """The backup has no table of the new name, so nothing shows the damage is old."""
    path = _database(tmp_path, EVERY_ROW, LIVE_ONLY)
    ladder[1] = lambda conn: conn.execute("ALTER TABLE item RENAME TO thing")
    with closing(sqlite3.connect(path)) as conn, pytest.raises(MigrationError) as raised:
        migrate_to_current(conn, 2)
    assert str(raised.value.__cause__) == f"integrity_check(thing) failed after migration: {SURPLUS}"


@reports_surplus
def test_a_rebuilt_table_comes_out_sound(tmp_path, ladder, caplog):
    def rebuilds(conn: sqlite3.Connection) -> None:
        conn.execute("CREATE TABLE item_new (id INTEGER PRIMARY KEY, name TEXT, live INTEGER NOT NULL)")
        conn.execute("INSERT INTO item_new SELECT * FROM item")
        conn.execute("DROP TABLE item")
        conn.execute("ALTER TABLE item_new RENAME TO item")
        conn.execute(LIVE_ONLY)

    path = _database(tmp_path, EVERY_ROW, LIVE_ONLY)
    ladder[1] = rebuilds
    with caplog.at_level(logging.WARNING), closing(sqlite3.connect(path)) as conn:
        assert migrate_to_current(conn, 2).migrated
    assert _messages(path) == ["ok"]
    assert "surplus" not in caplog.text


@reports_surplus
def test_without_a_backup_it_still_fails(tmp_path):
    path = _database(tmp_path, EVERY_ROW, LIVE_ONLY)
    with closing(sqlite3.connect(path)) as conn, pytest.raises(MigrationError):
        migrations._validate(conn, ["item"], None, None, [])


@reports_surplus
def test_one_other_message_fails_the_whole_table(tmp_path, ladder):
    """Old surplus in one index does not excuse old missing entries in another."""
    path = _database(tmp_path, EVERY_ROW, LIVE_ONLY)
    with closing(sqlite3.connect(path, isolation_level=None)) as conn:
        conn.execute(OTHER_LIVE_ONLY)
        _set_index_text(conn, OTHER_EVERY_ROW, "item_other")
    messages = _messages(path)
    assert SURPLUS in messages and "row 2 missing from index item_other" in messages
    ladder[1] = _add_column
    _fails(path, *messages[:5])


@reports_surplus
def test_an_answer_at_the_message_cap_fails(tmp_path, ladder, monkeypatch):
    """A full answer may be cut short, so what it leaves out is unknown."""
    monkeypatch.setattr(migrations, "_INTEGRITY_MESSAGE_CAP", 1)
    path = _database(tmp_path, EVERY_ROW, LIVE_ONLY)
    ladder[1] = _add_column
    _fails(path, SURPLUS)


def test_a_sound_migration_never_opens_the_backup(tmp_path, ladder, monkeypatch):
    def refuse(_path: Path) -> sqlite3.Connection:
        raise AssertionError("the backup is read only after a failed check")

    monkeypatch.setattr(migrations, "_open_backup", refuse)
    path = _database(tmp_path, LIVE_ONLY)
    ladder[1] = _add_column
    with closing(sqlite3.connect(path)) as conn:
        assert migrate_to_current(conn, 2).migrated
