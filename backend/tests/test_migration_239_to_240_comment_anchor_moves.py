"""The step that adds ``doc_comments.anchor_moves``: same shape as a fresh install, and no stored comment counts as moved."""

import sqlite3
from contextlib import closing

from infra.database import initialize_schema
from infra.database_migrations import MIGRATIONS, migrate_to_current
from infra.migration_239_to_240_comment_anchor_moves import migrate_239_to_240
from infra.schema import SCHEMA_VERSION


def _columns(db) -> list[tuple]:
    return [tuple(row) for row in db.execute("PRAGMA table_info(doc_comments)")]


def _previous(db) -> None:
    """A database at 239 with one comment: SQLite can't drop the column, so the empty table is made again without it."""
    initialize_schema(db)
    ddl = db.execute("SELECT sql FROM sqlite_master WHERE name='doc_comments'").fetchone()[0]
    indexes = [row[0] for row in db.execute(
        "SELECT sql FROM sqlite_master WHERE tbl_name='doc_comments' AND type='index' AND sql IS NOT NULL")]
    db.execute("DROP TABLE doc_comments")
    db.execute(ddl.split("-- How many times someone moved", 1)[0].rstrip().removesuffix(",") + "\n)")
    for statement in indexes:
        db.execute(statement)
    db.execute("INSERT INTO doc_comments (id,artifact_id,author,author_kind,body,anchor_text,from_off,to_off,"
               "created_at,updated_at) VALUES ('c1','a1','me','user','b','target',7,13,'t','t')")
    db.execute("PRAGMA user_version=239")
    db.commit()


def test_an_upgraded_install_gets_the_fresh_shape_and_keeps_its_comments_unmoved():
    with closing(sqlite3.connect(":memory:")) as fresh, closing(sqlite3.connect(":memory:")) as db:
        initialize_schema(fresh)
        _previous(db)
        assert "anchor_moves" not in {row[1] for row in _columns(db)}
        assert migrate_to_current(db, SCHEMA_VERSION).migrated
        assert _columns(db) == _columns(fresh)
        assert db.execute("SELECT id,anchor_text,from_off,to_off,anchor_moves FROM doc_comments").fetchall() == [
            ("c1", "target", 7, 13, 0)]


def test_the_step_runs_twice_and_skips_a_database_without_comments():
    assert MIGRATIONS[239] is migrate_239_to_240
    with closing(sqlite3.connect(":memory:")) as db:
        migrate_239_to_240(db)
        assert _columns(db) == []
        _previous(db)
        migrate_239_to_240(db)
        once = _columns(db)
        migrate_239_to_240(db)
        assert _columns(db) == once
