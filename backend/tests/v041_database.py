"""The database the v0.4.1 release writes: the oldest one an upgrade accepts.

``fixtures/canonical_v041.sql`` holds that release's own schema at data version 166
with made-up rows. A test of an upgrade step starts here rather than from a current
database with parts dropped, which can carry shapes no install ever had.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
from contextlib import closing
from pathlib import Path

from infra.database import initialize_schema
from infra.database_migrations import migrate_to_current
from infra.schema import SCHEMA_VERSION
from tests.plan_writer_authorizer import _original_connect

V041_VERSION = 166
_FIXTURE = Path(__file__).parent / "fixtures" / "canonical_v041.sql"
_DIGEST = "63f77feb5cd903455baaa27bd1875f9d69fe11b820d36de73d326524b21e3d7a"


class _StoredDatabase(sqlite3.Connection):
    """A plain connection the plans service can keep its per-connection notes on."""


def v041_database(path: Path | str = ":memory:", *, version: int = V041_VERSION) -> sqlite3.Connection:
    """The v0.4.1 database, taken on to ``version`` by the real steps."""
    source = _FIXTURE.read_bytes()
    assert hashlib.sha256(source).hexdigest() == _DIGEST
    # A plain connection: these rows stand for stored data, not a plan write under test.
    db = _original_connect(str(path), factory=_StoredDatabase)
    db.executescript(source.decode())
    assert db.execute("PRAGMA user_version").fetchone()[0] == V041_VERSION
    db.row_factory = sqlite3.Row
    if version != V041_VERSION:
        migrate_to_current(db, version)
    return db


def upgraded_v041(path: Path | str = ":memory:") -> sqlite3.Connection:
    """The v0.4.1 database after a full upgrade."""
    return v041_database(path, version=SCHEMA_VERSION)


def fresh_database() -> sqlite3.Connection:
    """What a new install starts with."""
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    initialize_schema(db)
    return db


def _checks(sql: str) -> list[str]:
    result = []
    for match in re.finditer(r"CHECK\s*\(", sql, re.I):
        start, depth, end = match.end(), 1, match.end()
        while depth:
            depth += (sql[end] == "(") - (sql[end] == ")")
            end += 1
        result.append(re.sub(r"\s+", "", sql[start:end - 1]).lower())
    return sorted(result)


def _object_sql(sql: str) -> str:
    """The text of a trigger, view or index, normalized for a fresh-vs-upgraded compare.

    Only whitespace and ``IF NOT EXISTS`` are normalized away: a fresh install and an
    upgrade step write the same object with and without it. Everything else is compared
    as written, so a stale body or a missing clause fails.
    """
    text = " ".join(sql.split())
    return " ".join(text.replace("IF NOT EXISTS", " ").split())


def database_shape(db: sqlite3.Connection, *tables: str) -> dict[object, object]:
    """Every table, index, trigger and view, or only those on ``tables``.

    A table compares by its columns, keys, index list and checks rather than its stored
    text, because a rebuilt table keeps the text of the step that rebuilt it.
    """
    result: dict[object, object] = {}
    for kind, name, table, sql in db.execute(
        "SELECT type,name,tbl_name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
    ).fetchall():
        if tables and table not in tables:
            continue
        if kind != "table":
            result[kind, name] = table, _object_sql(sql)
            continue
        columns = sorted(tuple(row)[1:] for row in db.execute(f'PRAGMA table_info("{name}")'))
        keys = sorted(tuple(row)[2:] for row in db.execute(f'PRAGMA foreign_key_list("{name}")'))
        indexes = sorted(tuple(row)[1:] for row in db.execute(f'PRAGMA index_list("{name}")'))
        result[name] = columns, keys, indexes, _checks(sql)
    assert not tables or set(tables) <= set(result), "a named table is missing"
    return result


def assert_upgrade_matches_fresh(*tables: str) -> None:
    """An upgraded v0.4.1 database has the shape a new install has, for ``tables`` or for all."""
    with closing(upgraded_v041()) as upgraded, closing(fresh_database()) as fresh:
        assert database_shape(upgraded, *tables) == database_shape(fresh, *tables)
