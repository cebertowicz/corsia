"""The step that creates ``checkpoint_sizes``: same shape as a fresh install, and clean on failure."""

import sqlite3
from contextlib import closing

import pytest

import infra.database_migrations as migrations
from infra.database import initialize_schema
from infra.schema import SCHEMA_VERSION


def _shape(db) -> list[tuple]:
    columns = [tuple(row) for row in db.execute("PRAGMA table_info(checkpoint_sizes)")]
    return columns + [tuple(row) for row in db.execute("PRAGMA index_info(checkpoint_sizes_installed)")]


def _previous(db) -> None:
    initialize_schema(db)
    db.execute("DROP TABLE checkpoint_sizes")
    db.execute("PRAGMA user_version=235")
    db.commit()


def test_an_upgraded_install_gets_the_fresh_shape_and_no_rows():
    with closing(sqlite3.connect(":memory:")) as fresh, closing(sqlite3.connect(":memory:")) as db:
        initialize_schema(fresh)
        _previous(db)
        assert _shape(db) == []
        migrations.migrate_to_current(db, SCHEMA_VERSION)
        assert _shape(db) == _shape(fresh) != []
        assert db.execute("SELECT count(*) FROM checkpoint_sizes").fetchone()[0] == 0


def test_a_failed_step_leaves_the_dump_and_version_unchanged(monkeypatch):
    with closing(sqlite3.connect(":memory:")) as db:
        _previous(db)
        before = list(db.iterdump())
        real = migrations.MIGRATIONS[235]

        def failing(conn):
            real(conn)
            raise sqlite3.OperationalError("injected failure after the step's writes")

        monkeypatch.setitem(migrations.MIGRATIONS, 235, failing)
        with pytest.raises(migrations.MigrationError, match="rolled back"):
            migrations.migrate_to_current(db, SCHEMA_VERSION)
        assert list(db.iterdump()) == before
        assert db.execute("PRAGMA user_version").fetchone()[0] == 235
